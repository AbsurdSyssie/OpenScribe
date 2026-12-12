"""Volatile, content-free latest-state cache for MDT speech activity.

Callers must freshly authorize the meeting, source, capture epoch, source
generation, and host connection before every read or write. One key exists per
meeting/source, and its hash contains only the current epoch/generation,
publisher nonce, fixed validity deadline, and latest boolean/sequence/time. The
three-second key TTL means expiry or eviction is unavailable; publish never
recreates a missing key. The nonce is a concurrency token, never authorization.
Its validity deadline is immutable; renewal requires a fresh authorized
``begin_publisher`` call, which replaces the nonce and fences queued updates.
"""
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

MAX_PUBLISHER_LIFETIME_MS = 30 * 60 * 1000
ACTIVITY_FRESHNESS_MS = 3_000
UNAVAILABLE_COOLDOWN_SECONDS = 5.0
MAX_SAFE_INTEGER = 9_007_199_254_740_991
_KEY_PREFIX = "openscribe:mdt-speech-activity:v1:"

_BEGIN_SCRIPT = """
local t = redis.call('TIME')
local now_ms = (tonumber(t[1]) * 1000) + math.floor(tonumber(t[2]) / 1000)
local root_expiry = tonumber(ARGV[2])
if not root_expiry or root_expiry <= now_ms then return {0, 0} end
local valid_until = math.min(root_expiry, now_ms + tonumber(ARGV[1]))
if valid_until <= now_ms then return {0, 0} end
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'capture_epoch', ARGV[4], 'source_generation', ARGV[5],
    'publisher_nonce', ARGV[3], 'valid_until_ms', tostring(valid_until), 'sequence', '0')
redis.call('PEXPIRE', KEYS[1], math.min(tonumber(ARGV[6]), valid_until - now_ms))
return {1, valid_until}
"""

_PUBLISH_SCRIPT = """
local t = redis.call('TIME')
local now_ms = (tonumber(t[1]) * 1000) + math.floor(tonumber(t[2]) / 1000)
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
local nonce = redis.call('HGET', KEYS[1], 'publisher_nonce')
local valid_until = tonumber(redis.call('HGET', KEYS[1], 'valid_until_ms') or '0')
if nonce ~= ARGV[1] or redis.call('HGET', KEYS[1], 'capture_epoch') ~= ARGV[2]
    or redis.call('HGET', KEYS[1], 'source_generation') ~= ARGV[3] then return -2 end
if valid_until <= now_ms then return -3 end
local sequence = tonumber(ARGV[4])
local previous = tonumber(redis.call('HGET', KEYS[1], 'sequence') or '0')
if not sequence or sequence <= previous then return 0 end
redis.call('HSET', KEYS[1], 'sequence', ARGV[4], 'active', ARGV[5], 'observed_at_ms', tostring(now_ms))
redis.call('PEXPIRE', KEYS[1], math.min(tonumber(ARGV[6]), valid_until - now_ms))
return 1
"""

_READ_SCRIPT = """
local t = redis.call('TIME')
local now_ms = (tonumber(t[1]) * 1000) + math.floor(tonumber(t[2]) / 1000)
if redis.call('EXISTS', KEYS[1]) == 0 then return {0} end
if redis.call('HGET', KEYS[1], 'capture_epoch') ~= ARGV[2]
    or redis.call('HGET', KEYS[1], 'source_generation') ~= ARGV[3] then return {0} end
local valid_until = tonumber(redis.call('HGET', KEYS[1], 'valid_until_ms') or '0')
local sequence = tonumber(redis.call('HGET', KEYS[1], 'sequence') or '0')
local active = redis.call('HGET', KEYS[1], 'active')
local observed = tonumber(redis.call('HGET', KEYS[1], 'observed_at_ms') or '0')
if valid_until <= now_ms or not active or observed <= 0 then return {0} end
if observed > now_ms or now_ms - observed > tonumber(ARGV[1]) then return {2} end
local remaining_freshness = tonumber(ARGV[1]) - (now_ms - observed)
local key_ttl = redis.call('PTTL', KEYS[1])
if key_ttl <= 0 then return {0} end
return {1, sequence, active, observed, math.min(remaining_freshness, key_ttl)}
"""

_END_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 0 then return -1 end
if redis.call('HGET', KEYS[1], 'publisher_nonce') ~= ARGV[1]
    or redis.call('HGET', KEYS[1], 'capture_epoch') ~= ARGV[2]
    or redis.call('HGET', KEYS[1], 'source_generation') ~= ARGV[3] then return 0 end
redis.call('DEL', KEYS[1])
return 1
"""


@dataclass(frozen=True, slots=True)
class PublisherLease:
    publisher_nonce: str
    valid_until_ms: int


@dataclass(frozen=True, slots=True)
class ActivityRead:
    status: str
    active: bool | None = None
    sequence: int | None = None
    observed_at_ms: int | None = None
    valid_for_ms: int = 0


def _enabled_value(value: str | None) -> bool | None:
    if value is None:
        return False
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    return None


def _uuid_text(value: UUID | str) -> str | None:
    try:
        return str(value if isinstance(value, UUID) else UUID(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _scope_key(meeting_id, source_id, capture_epoch, source_generation) -> tuple[str, str, str, str, str] | None:
    meeting = _uuid_text(meeting_id)
    source = _uuid_text(source_id)
    generation = _uuid_text(source_generation)
    if (meeting is None or source is None or generation is None
            or type(capture_epoch) is not int or not 1 <= capture_epoch <= MAX_SAFE_INTEGER):
        return None
    digest = hashlib.sha256(f"{meeting}:{source}".encode()).hexdigest()
    return f"{_KEY_PREFIX}{digest}", meeting, source, str(capture_epoch), generation


def _config_snapshot(client) -> dict[str, str | None] | None:
    keys = ("appendonly", "save", "slowlog-log-slower-than", "latency-monitor-threshold",
            "maxmemory", "maxmemory-policy")
    pipe = None
    try:
        pipe = client.pipeline(transaction=False)
        for key in keys:
            pipe.config_get(key)
        raw = pipe.execute()
        if not isinstance(raw, (list, tuple)) or len(raw) != len(keys):
            return None
        snapshot = {}
        for key, values in zip(keys, raw):
            if not isinstance(values, dict):
                return None
            value = values.get(key)
            snapshot[key] = value.decode() if isinstance(value, bytes) else value if isinstance(value, str) else None
        return snapshot
    except (RedisError, OSError, TypeError, ValueError, AttributeError):
        return None
    finally:
        if pipe is not None:
            try:
                pipe.reset()
            except Exception:
                pass


def verify_volatile_redis(client) -> bool:
    """Check no persistence/logging and bounded eviction before any cache use."""
    try:
        config = _config_snapshot(client)
        if config is None or config["appendonly"] != "no":
            return False
        if config["save"] != "":
            return False
        if config["slowlog-log-slower-than"] != "-1":
            return False
        if config["latency-monitor-threshold"] != "0":
            return False
        maxmemory = config["maxmemory"]
        policy = config["maxmemory-policy"]
        if maxmemory is None or int(maxmemory) <= 0 or policy in {None, "noeviction"}:
            return False
        persistence = client.info("persistence")
        return (isinstance(persistence, dict)
                and int(persistence.get("aof_enabled", 1)) == 0
                and int(persistence.get("rdb_bgsave_in_progress", 1)) == 0)
    except (RedisError, OSError, TypeError, ValueError, AttributeError):
        return False


class MdtSpeechActivityCache:
    """Cache one volatile latest boolean per exact capture-source generation."""

    def __init__(self, *, enabled: bool | None = None, redis_url: str | None = None,
                 redis_client=None, monotonic=time.monotonic):
        configured_enabled = _enabled_value(os.getenv("MDT_ACTIVITY_ENABLED")) if enabled is None else enabled
        self.enabled = configured_enabled is True
        configured_url = os.getenv("MDT_ACTIVITY_REDIS_URL") if redis_url is None else redis_url
        self.redis_url = configured_url.strip() if isinstance(configured_url, str) else ""
        self._redis = redis_client
        self._monotonic = monotonic
        self._unavailable_until = 0.0

    def _client(self):
        if not self.enabled:
            return None
        if self._redis is not None:
            return self._redis
        if not self.redis_url:
            return None
        try:
            self._redis = Redis.from_url(
                self.redis_url, socket_timeout=0.15, socket_connect_timeout=0.15,
                max_connections=4, retry=Retry(NoBackoff(), 0), retry_on_timeout=False,
                retry_on_error=[],
                decode_responses=True,
            )
        except (RedisError, OSError, ValueError, TypeError):
            return None
        return self._redis

    def _verified_client(self):
        if not self.enabled:
            return None
        now = self._monotonic()
        if now < self._unavailable_until:
            return None
        client = self._client()
        if client is None or not verify_volatile_redis(client):
            self._unavailable_until = now + UNAVAILABLE_COOLDOWN_SECONDS
            return None
        return client

    def _mark_unavailable(self) -> None:
        self._unavailable_until = self._monotonic() + UNAVAILABLE_COOLDOWN_SECONDS

    def begin_publisher(
        self, *, meeting_id, source_id, capture_epoch, source_generation,
        source_expires_at_ms: int,
    ) -> PublisherLease | None:
        scope = _scope_key(meeting_id, source_id, capture_epoch, source_generation)
        if (scope is None or type(source_expires_at_ms) is not int
                or not 1 <= source_expires_at_ms <= MAX_SAFE_INTEGER):
            return None
        key, _meeting, _source, epoch_text, generation_text = scope
        client = self._verified_client()
        if client is None:
            return None
        nonce = str(uuid4())
        try:
            result = client.eval(_BEGIN_SCRIPT, 1, key, MAX_PUBLISHER_LIFETIME_MS,
                                 source_expires_at_ms, nonce, epoch_text, generation_text,
                                 ACTIVITY_FRESHNESS_MS)
            if not isinstance(result, (list, tuple)) or len(result) != 2 or int(result[0]) != 1:
                return None
            valid_until = int(result[1])
            if not 1 <= valid_until <= source_expires_at_ms:
                return None
            return PublisherLease(nonce, valid_until)
        except (RedisError, OSError, TypeError, ValueError):
            self._mark_unavailable()
            return None

    def publish(
        self, *, meeting_id, source_id, capture_epoch, source_generation,
        publisher_nonce: str, sequence: int, active: bool,
    ) -> str:
        scope = _scope_key(meeting_id, source_id, capture_epoch, source_generation)
        if (scope is None or _uuid_text(publisher_nonce) is None or type(sequence) is not int
                or not 1 <= sequence <= MAX_SAFE_INTEGER or type(active) is not bool):
            return "unavailable"
        key, _meeting, _source, epoch_text, generation_text = scope
        client = self._verified_client()
        if client is None:
            return "unavailable"
        try:
            result = int(client.eval(_PUBLISH_SCRIPT, 1, key, publisher_nonce, epoch_text,
                                     generation_text, sequence, "1" if active else "0",
                                     ACTIVITY_FRESHNESS_MS))
        except (RedisError, OSError, TypeError, ValueError):
            self._mark_unavailable()
            return "unavailable"
        return {1: "stored", 0: "stale", -1: "missing", -2: "stale", -3: "expired"}.get(result, "unavailable")

    def read_many(self, *, scopes: list[dict[str, object]]) -> list[ActivityRead]:
        """Read up to sixteen authorized source generations after one config check."""
        if not isinstance(scopes, list) or len(scopes) > 16:
            return [ActivityRead("unavailable") for _ in (scopes if isinstance(scopes, list) else [])]
        if not scopes:
            return []
        prepared = []
        for scope in scopes:
            if not isinstance(scope, dict):
                prepared.append(None)
                continue
            prepared.append(_scope_key(
                scope.get("meeting_id"), scope.get("source_id"), scope.get("capture_epoch"),
                scope.get("source_generation"),
            ))
        client = self._verified_client()
        if client is None:
            return [ActivityRead("unavailable") for _ in prepared]
        pipe = None
        try:
            pipe = client.pipeline(transaction=False)
            for item in prepared:
                if item is None:
                    continue
                key, _meeting, _source, epoch_text, generation_text = item
                pipe.eval(_READ_SCRIPT, 1, key, ACTIVITY_FRESHNESS_MS, epoch_text, generation_text)
            raw_results = iter(pipe.execute())
            output = []
            for item in prepared:
                if item is None:
                    output.append(ActivityRead("unavailable"))
                    continue
                result = next(raw_results, None)
                if not isinstance(result, (list, tuple)) or not result:
                    output.append(ActivityRead("unavailable"))
                    continue
                if int(result[0]) == 2:
                    output.append(ActivityRead("stale"))
                    continue
                if int(result[0]) != 1 or len(result) != 5:
                    output.append(ActivityRead("unavailable"))
                    continue
                active_value = result[2]
                if isinstance(active_value, bytes):
                    active_value = active_value.decode()
                if active_value not in {"0", "1"}:
                    output.append(ActivityRead("unavailable"))
                    continue
                output.append(ActivityRead("fresh", active_value == "1", int(result[1]),
                                           int(result[3]), max(0, min(ACTIVITY_FRESHNESS_MS, int(result[4])))))
            return output
        except (RedisError, OSError, TypeError, ValueError, AttributeError):
            self._mark_unavailable()
            return [ActivityRead("unavailable") for _ in prepared]
        finally:
            if pipe is not None:
                try:
                    pipe.reset()
                except Exception:
                    pass

    def read(self, *, meeting_id, source_id, capture_epoch, source_generation) -> ActivityRead:
        return self.read_many(scopes=[{"meeting_id": meeting_id, "source_id": source_id,
                                      "capture_epoch": capture_epoch,
                                      "source_generation": source_generation}])[0]

    def end_publisher(
        self, *, meeting_id, source_id, capture_epoch, source_generation,
        publisher_nonce: str,
    ) -> str:
        """Remove the current source state only when its lease token still matches."""
        scope = _scope_key(meeting_id, source_id, capture_epoch, source_generation)
        if scope is None or _uuid_text(publisher_nonce) is None:
            return "unavailable"
        key, _meeting, _source, epoch_text, generation_text = scope
        client = self._verified_client()
        if client is None:
            return "unavailable"
        try:
            result = int(client.eval(_END_SCRIPT, 1, key, publisher_nonce, epoch_text, generation_text))
        except (RedisError, OSError, TypeError, ValueError):
            self._mark_unavailable()
            return "unavailable"
        return {1: "ended", 0: "stale", -1: "missing"}.get(result, "unavailable")


def create_activity_cache() -> MdtSpeechActivityCache:
    """Create the configured cache; never borrow other Redis URLs."""
    return MdtSpeechActivityCache()
