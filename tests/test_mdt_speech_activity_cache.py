"""Pure/mock tests for the volatile, source-scoped activity cache boundary."""
from uuid import uuid4
import os
import time

import pytest
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

from app.services import mdt_speech_activity_cache as activity


class FakeRedis:
    def __init__(self, *, now_ms=1_000_000):
        self.now_ms = now_ms
        self.rows = {}
        self.expirations = {}
        self.settings = {
            "appendonly": "no", "save": "", "slowlog-log-slower-than": "-1",
            "latency-monitor-threshold": "0", "maxmemory": "33554432",
            "maxmemory-policy": "allkeys-lru",
        }
        self.persistence = {"aof_enabled": 0, "rdb_bgsave_in_progress": 0}
        self.eval_calls = 0
        self.config_calls = 0
        self.fail = False

    def config_get(self, key):
        self.config_calls += 1
        if self.fail:
            raise RedisError("synthetic unavailable")
        return {key: self.settings[key]} if key in self.settings else {}

    def info(self, section=None):
        return self.persistence.copy()

    def _key(self, key):
        row = self.rows.get(key)
        if row and self.expirations.get(key, 0) <= self.now_ms:
            self.rows.pop(key, None)
            self.expirations.pop(key, None)
            return None
        return row

    def eval(self, script, key_count, key, *args):
        self.eval_calls += 1
        row = self._key(key)
        if script == activity._BEGIN_SCRIPT:
            max_lifetime, root_expiry, nonce, epoch, generation, freshness = args
            if int(root_expiry) <= self.now_ms:
                return [0, 0]
            deadline = min(int(root_expiry), self.now_ms + int(max_lifetime))
            self.rows[key] = {
                "capture_epoch": str(epoch), "source_generation": str(generation),
                "publisher_nonce": nonce, "valid_until_ms": deadline, "sequence": 0,
            }
            self.expirations[key] = self.now_ms + min(int(freshness), deadline - self.now_ms)
            return [1, deadline]
        if script == activity._PUBLISH_SCRIPT:
            nonce, epoch, generation, sequence, active, freshness = args
            if row is None:
                return -1
            if (row["publisher_nonce"] != nonce or row["capture_epoch"] != str(epoch)
                    or row["source_generation"] != str(generation)):
                return -2
            if row["valid_until_ms"] <= self.now_ms:
                return -3
            if int(sequence) <= row["sequence"]:
                return 0
            row.update(sequence=int(sequence), active=active, observed_at_ms=self.now_ms)
            self.expirations[key] = self.now_ms + min(int(freshness), row["valid_until_ms"] - self.now_ms)
            return 1
        if script == activity._READ_SCRIPT:
            freshness, epoch, generation = args
            if row is None or row["capture_epoch"] != str(epoch) or row["source_generation"] != str(generation):
                return [0]
            if "active" not in row or row["valid_until_ms"] <= self.now_ms:
                return [0]
            if self.now_ms - row["observed_at_ms"] > int(freshness):
                return [2]
            age = self.now_ms - row["observed_at_ms"]
            ttl = self.expirations.get(key, 0) - self.now_ms
            return [1, row["sequence"], row["active"], row["observed_at_ms"], min(3000 - age, ttl)]
        if script == activity._END_SCRIPT:
            nonce, epoch, generation = args
            if row is None:
                return -1
            if (row["publisher_nonce"] != nonce or row["capture_epoch"] != str(epoch)
                    or row["source_generation"] != str(generation)):
                return 0
            self.rows.pop(key, None)
            self.expirations.pop(key, None)
            return 1
        raise AssertionError("Unexpected Redis script")

    def pipeline(self, transaction=False):
        return FakePipeline(self)

    def evict(self, key):
        self.rows.pop(key, None)
        self.expirations.pop(key, None)


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.commands = []

    def eval(self, script, key_count, key, *args):
        self.commands.append(("eval", script, key_count, key, args))
        return self

    def config_get(self, key):
        self.commands.append(("config", key))
        return self

    def execute(self):
        results = []
        for command in self.commands:
            if command[0] == "config":
                results.append(self.redis.config_get(command[1]))
            else:
                _kind, script, key_count, key, args = command
                results.append(self.redis.eval(script, key_count, key, *args))
        return results

    def reset(self):
        self.commands.clear()


def _scope():
    return {"meeting_id": uuid4(), "source_id": uuid4(), "capture_epoch": 2,
            "source_generation": uuid4()}


def _key(scope):
    return activity._scope_key(**scope)[0]


def test_disabled_and_missing_dedicated_url_never_fall_back(monkeypatch):
    monkeypatch.delenv("MDT_ACTIVITY_ENABLED", raising=False)
    monkeypatch.delenv("MDT_ACTIVITY_REDIS_URL", raising=False)
    monkeypatch.setenv("RATE_LIMIT_STORAGE_URL", "redis://durable-rate-limit/0")
    monkeypatch.setenv("WORKSPACE_REVISION_REDIS_URL", "redis://other-durable-store/0")
    cache = activity.create_activity_cache()
    scope = _scope()
    assert cache.enabled is False
    assert cache.read(**scope).status == "unavailable"
    enabled_without_url = activity.MdtSpeechActivityCache(enabled=True, redis_url="")
    assert enabled_without_url.begin_publisher(**scope, source_expires_at_ms=2_000_000) is None


def test_storage_persistence_or_logging_mismatch_refuses_reads_and_writes():
    invalid = [
        ("appendonly", "yes"), ("save", None), ("slowlog-log-slower-than", "128"),
        ("latency-monitor-threshold", "1"), ("maxmemory", "0"),
        ("maxmemory-policy", "noeviction"),
    ]
    for key, value in invalid:
        redis = FakeRedis()
        redis.settings[key] = value
        cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
        scope = _scope()
        assert cache.begin_publisher(**scope, source_expires_at_ms=2_000_000) is None
        assert cache.read(**scope).status == "unavailable"
        assert redis.eval_calls == 0
    for key, value in (("aof_enabled", 1), ("rdb_bgsave_in_progress", 1)):
        redis = FakeRedis()
        redis.persistence[key] = value
        assert activity.verify_volatile_redis(redis) is False


def test_nonce_replacement_and_latest_sequence_keep_only_quiet_or_active_boolean():
    redis = FakeRedis()
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
    scope = _scope()
    first = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
    assert first is not None and first.valid_until_ms <= redis.now_ms + activity.MAX_PUBLISHER_LIFETIME_MS
    assert cache.read(**scope).status == "unavailable", "beginning a publisher is not an active or quiet report"
    assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=1, active=True) == "stored"
    current = cache.read(**scope)
    assert (current.status, current.active, current.sequence) == ("fresh", True, 1)
    assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=1, active=False) == "stale"
    assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=2, active=False) == "stored"
    quiet = cache.read(**scope)
    assert (quiet.status, quiet.active, quiet.sequence) == ("fresh", False, 2)
    assert set(redis.rows[_key(scope)]) == {
        "capture_epoch", "source_generation", "publisher_nonce", "valid_until_ms",
        "sequence", "active", "observed_at_ms",
    }

    replacement = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
    assert replacement is not None and replacement.publisher_nonce != first.publisher_nonce
    assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=3, active=True) == "stale"
    assert cache.end_publisher(**scope, publisher_nonce=first.publisher_nonce) == "stale"
    assert cache.read(**scope).status == "unavailable"
    assert cache.publish(**scope, publisher_nonce=replacement.publisher_nonce, sequence=1, active=False) == "stored"
    assert cache.read(**scope).active is False
    assert cache.end_publisher(**scope, publisher_nonce=replacement.publisher_nonce) == "ended"
    assert cache.read(**scope).status == "unavailable"


def test_eviction_expiry_and_old_delayed_writes_never_recreate_a_record():
    redis = FakeRedis()
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
    scope = _scope()
    assert cache.publish(**scope, publisher_nonce=str(uuid4()), sequence=1, active=True) == "missing"
    lease = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
    assert lease is not None
    key = _key(scope)
    redis.evict(key)
    assert cache.publish(**scope, publisher_nonce=lease.publisher_nonce, sequence=1, active=True) == "missing"
    assert cache.read(**scope).status == "unavailable"

    lease = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
    assert lease is not None
    assert cache.publish(**scope, publisher_nonce=lease.publisher_nonce, sequence=3, active=True) == "stored"
    redis.now_ms += activity.ACTIVITY_FRESHNESS_MS + 1
    assert cache.read(**scope).status == "unavailable"
    assert cache.publish(**scope, publisher_nonce=lease.publisher_nonce, sequence=2, active=False) == "missing"
    assert cache.read(**scope).status == "unavailable"


def test_scope_replacement_fences_old_epoch_generation_and_publisher_nonce():
    redis = FakeRedis()
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
    old_scope = _scope()
    old = cache.begin_publisher(**old_scope, source_expires_at_ms=2_000_000)
    assert old is not None
    assert cache.publish(**old_scope, publisher_nonce=old.publisher_nonce, sequence=8, active=True) == "stored"
    new_scope = {**old_scope, "capture_epoch": old_scope["capture_epoch"] + 1, "source_generation": uuid4()}
    new = cache.begin_publisher(**new_scope, source_expires_at_ms=2_000_000)
    assert new is not None
    assert cache.read(**old_scope).status == "unavailable"
    assert cache.read(**new_scope).status == "unavailable"
    assert cache.publish(**old_scope, publisher_nonce=old.publisher_nonce, sequence=9, active=True) == "stale"
    assert cache.publish(**new_scope, publisher_nonce=new.publisher_nonce, sequence=1, active=False) == "stored"
    assert cache.read(**new_scope).active is False


def test_read_many_verifies_once_and_batches_at_most_sixteen_scripts():
    redis = FakeRedis()
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
    scopes = [_scope() for _ in range(16)]
    for scope in scopes:
        lease = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
        assert lease
        assert cache.publish(**scope, publisher_nonce=lease.publisher_nonce, sequence=1, active=False) == "stored"
    before = redis.config_calls
    results = cache.read_many(scopes=[{
        "meeting_id": scope["meeting_id"], "source_id": scope["source_id"],
        "capture_epoch": scope["capture_epoch"], "source_generation": scope["source_generation"],
    } for scope in scopes])
    assert len(results) == 16 and all(item.status == "fresh" and item.active is False for item in results)
    assert redis.config_calls - before == 6
    assert all(0 < item.valid_for_ms <= activity.ACTIVITY_FRESHNESS_MS for item in results)
    before = redis.eval_calls
    assert cache.read_many(scopes=[{"meeting_id": uuid4()}] * 17) == [activity.ActivityRead("unavailable")] * 17
    assert redis.eval_calls == before


def test_outage_cooldown_is_negative_only_and_recovers_after_fake_time():
    redis = FakeRedis()
    now = [20.0]
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis,
                                           monotonic=lambda: now[0])
    scope = _scope()
    redis.fail = True
    assert cache.read(**scope).status == "unavailable"
    checked = redis.config_calls
    assert cache.read(**scope).status == "unavailable"
    assert redis.config_calls == checked
    redis.fail = False
    assert cache.read(**scope).status == "unavailable"
    assert redis.config_calls == checked
    now[0] += activity.UNAVAILABLE_COOLDOWN_SECONDS + 0.01
    assert cache.read(**scope).status == "unavailable"
    assert redis.config_calls == checked + 6
    lease = cache.begin_publisher(**scope, source_expires_at_ms=2_000_000)
    assert lease
    assert cache.publish(**scope, publisher_nonce=lease.publisher_nonce, sequence=1, active=True) == "stored"
    assert cache.read(**scope).active is True


def test_real_redis_lua_scripts_fence_nonce_sequence_expiry_and_key_ttl():
    url = os.getenv("TEST_MDT_ACTIVITY_REDIS_URL")
    if not url:
        pytest.skip("dedicated volatile Redis is only configured in MDT CI")
    redis = Redis.from_url(url, decode_responses=True, retry=Retry(NoBackoff(), 0),
                           retry_on_timeout=False, retry_on_error=[])
    scope = _scope()
    cache = activity.MdtSpeechActivityCache(enabled=True, redis_client=redis)
    key = _key(scope)
    try:
        redis.delete(key)
        first = cache.begin_publisher(**scope, source_expires_at_ms=9_007_199_254_740_000)
        assert first is not None
        assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=4, active=True) == "stored"
        assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=3, active=False) == "stale"
        read = cache.read(**scope)
        assert read.status == "fresh" and read.active is True and read.sequence == 4
        ttl = redis.pttl(key)
        assert 0 < ttl <= activity.ACTIVITY_FRESHNESS_MS
        second = cache.begin_publisher(**scope, source_expires_at_ms=9_007_199_254_740_000)
        assert second and second.publisher_nonce != first.publisher_nonce
        assert cache.publish(**scope, publisher_nonce=first.publisher_nonce, sequence=5, active=False) == "stale"
        assert cache.read(**scope).status == "unavailable"
        assert cache.publish(**scope, publisher_nonce=second.publisher_nonce, sequence=1, active=False) == "stored"
        assert cache.end_publisher(**scope, publisher_nonce=first.publisher_nonce) == "stale"
        assert cache.read(**scope).active is False
        assert cache.end_publisher(**scope, publisher_nonce=second.publisher_nonce) == "ended"
        assert cache.read(**scope).status == "unavailable"

        seconds, micros = redis.time()
        short_scope = _scope()
        short_key = _key(short_scope)
        expiry_cap = seconds * 1000 + micros // 1000 + 250
        short_lease = cache.begin_publisher(**short_scope, source_expires_at_ms=expiry_cap)
        assert short_lease is not None and short_lease.valid_until_ms <= expiry_cap
        assert cache.publish(**short_scope, publisher_nonce=short_lease.publisher_nonce,
                             sequence=1, active=True) == "stored"
        assert 0 < redis.pttl(short_key) <= 250
        time.sleep(0.3)
        assert cache.publish(**short_scope, publisher_nonce=short_lease.publisher_nonce,
                             sequence=2, active=True) == "missing"
        assert cache.read(**short_scope).status == "unavailable"
    finally:
        redis.delete(key)
        if "short_key" in locals():
            redis.delete(short_key)
