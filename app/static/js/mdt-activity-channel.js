const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const PUBLISH_INTERVAL_MS = 900;
const FRAME_STALE_MS = 400;
const REQUEST_TIMEOUT_MS = 2_500;
const PUBLISH_TIMEOUT_MS = 850;
const MAX_BACKOFF_MS = 15_000;

function requestSignal(timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  return { signal: controller.signal, clear: () => clearTimeout(timer), abort: () => controller.abort() };
}

/** Volatile, source-generation-scoped speech activity publisher. */
export function createMdtActivityPublisher({ request, sourcePath, captureEpoch, sourceGenerationId,
  onUnavailable = () => {}, now = () => Date.now(), timers = globalThis } = {}) {
  if (typeof request !== "function" || typeof sourcePath !== "string"
      || !Number.isSafeInteger(captureEpoch) || captureEpoch < 1 || !UUID.test(sourceGenerationId || "")) {
    throw new TypeError("Invalid MDT activity publisher configuration.");
  }
  const scope = { capture_epoch: captureEpoch, source_generation_id: sourceGenerationId };
  let active = false;
  let frameLive = false;
  let lastFrameAt = 0;
  let nonce = null;
  let sequence = 0;
  let lastPublishStartedAt = null;
  let inFlight = null;
  let timer = null;
  let generation = 0;
  let stopped = false;
  let retryAt = 0;
  let backoff = 1_000;
  let onUnavailableCallback = onUnavailable;

  function schedule(delay = PUBLISH_INTERVAL_MS) {
    if (stopped || timer !== null) return;
    timer = timers.setTimeout(() => { timer = null; void tick(); }, delay);
  }

  function heartbeatDelay() {
    const heartbeatRemaining = lastPublishStartedAt === null ? PUBLISH_INTERVAL_MS
      : Math.max(0, PUBLISH_INTERVAL_MS - Math.max(0, now() - lastPublishStartedAt));
    const retryRemaining = nonce ? 0 : Math.max(0, retryAt - now());
    return Math.max(heartbeatRemaining, retryRemaining);
  }

  function post(kind, body, operationGeneration = generation) {
    const timeout = requestSignal(PUBLISH_TIMEOUT_MS);
    const task = Promise.resolve().then(() => request(`${sourcePath}/speech-activity/${kind}`, {
      method: "POST", body: JSON.stringify(body), signal: timeout.signal,
    })).finally(timeout.clear);
    inFlight = task;
    return task.finally(() => { if (inFlight === task) inFlight = null; });
  }

  async function begin(operationGeneration) {
    if (now() < retryAt || stopped || !frameLive) return false;
    try {
      const { data } = await post("begin", scope, operationGeneration);
      if (stopped || generation !== operationGeneration || !frameLive) return false;
      if (data?.status !== "ready" || !UUID.test(data?.publisher_nonce || "")
          || !Number.isSafeInteger(data?.valid_until_ms) || data.valid_until_ms <= now()) {
        nonce = null;
        retryAt = now() + backoff;
        backoff = Math.min(MAX_BACKOFF_MS, backoff * 2);
        onUnavailableCallback?.();
        return false;
      }
      nonce = data.publisher_nonce;
      sequence = 0;
      backoff = 1_000;
      retryAt = 0;
      return true;
    } catch {
      if (!stopped && generation === operationGeneration) {
        nonce = null;
        retryAt = now() + backoff;
        backoff = Math.min(MAX_BACKOFF_MS, backoff * 2);
        onUnavailableCallback?.();
      }
      return false;
    }
  }

  async function tick() {
    if (stopped) return;
    const operationGeneration = generation;
    if (frameLive && now() - lastFrameAt > FRAME_STALE_MS) {
      frameLive = false;
      active = false;
      generation += 1;
      const oldNonce = nonce;
      nonce = null;
      if (oldNonce) queueEnd(oldNonce, scope);
      schedule();
      return;
    }
    if (!frameLive) return;
    if (inFlight) return;
    if (!nonce) {
      const ready = await begin(operationGeneration);
      if (ready && generation === operationGeneration && frameLive) await publish(operationGeneration);
    } else await publish(operationGeneration);
    if (!stopped) schedule(heartbeatDelay());
  }

  async function publish(operationGeneration) {
    const currentNonce = nonce;
    const sentActive = active;
    if (!currentNonce || stopped || !frameLive) return;
    lastPublishStartedAt = now();
    try {
      const { data } = await post("publish", { ...scope, publisher_nonce: currentNonce,
      sequence: ++sequence, active: sentActive }, operationGeneration);
      if (stopped || generation !== operationGeneration || nonce !== currentNonce) return;
      if (data?.status === "stored") {
        if (active !== sentActive && timer !== null) { timers.clearTimeout(timer); timer = null; schedule(0); }
        return;
      }
      if (["stale", "missing", "expired"].includes(data?.status)) {
        nonce = null;
        sequence = 0;
        retryAt = 0;
      } else {
        nonce = null;
        retryAt = now() + backoff;
        backoff = Math.min(MAX_BACKOFF_MS, backoff * 2);
        onUnavailableCallback?.();
      }
    } catch {
      if (!stopped && generation === operationGeneration && nonce === currentNonce) {
        nonce = null;
        retryAt = now() + backoff;
        backoff = Math.min(MAX_BACKOFF_MS, backoff * 2);
        onUnavailableCallback?.();
      }
    }
  }

  async function endNonce(currentNonce, currentScope) {
    const timeout = requestSignal(REQUEST_TIMEOUT_MS);
    try {
      await request(`${sourcePath}/speech-activity/end`, { method: "POST",
        body: JSON.stringify({ ...currentScope, publisher_nonce: currentNonce }), signal: timeout.signal });
    } catch { /* Server-side expiry is the fallback for best-effort teardown. */ }
    finally { timeout.clear(); }
  }

  function queueEnd(currentNonce, currentScope) {
    const previous = inFlight;
    const task = (previous ? previous.catch(() => {}) : Promise.resolve())
      .then(() => endNonce(currentNonce, currentScope));
    inFlight = task;
    void task.finally(() => {
      if (inFlight === task) inFlight = null;
      if (!stopped && frameLive) schedule(0);
    });
  }

  return {
    frame() { if (stopped) return; frameLive = true; lastFrameAt = now(); schedule(0); },
    setActive(value) { if (stopped) return; active = value === true; },
    stop() {
      if (stopped) return;
      stopped = true;
      generation += 1;
      frameLive = false;
      active = false;
      if (timer !== null) timers.clearTimeout(timer);
      timer = null;
      const currentNonce = nonce;
      nonce = null;
      const operation = inFlight;
      if (operation) void operation.catch(() => {}).finally(() => { if (currentNonce) void endNonce(currentNonce, scope); });
      else if (currentNonce) void endNonce(currentNonce, scope);
      onUnavailableCallback = null;
    },
  };
}

function validateActivityResponse(data) {
  if (!data || typeof data.enabled !== "boolean" || !Number.isSafeInteger(data.capture_epoch)
      || data.capture_epoch < 0 || !["idle", "recording", "paused", "stopped", "unknown"].includes(data.capture_state)
      || !Array.isArray(data.sources) || data.sources.length > 16) return null;
  const ids = new Set();
  const rows = [];
  for (const row of data.sources) {
    if (!UUID.test(row?.source_id || "") || ids.has(row.source_id)
        || (row.source_generation_id !== null && !UUID.test(row.source_generation_id || ""))
        || typeof row.source_label !== "string" || !row.source_label.trim() || [...row.source_label].length > 120
        || !Array.isArray(row.roster_names) || row.roster_names.length > 64
        || row.roster_names.some((name) => typeof name !== "string" || !name.trim() || [...name].length > 120)
        || typeof row.host_muted !== "boolean" || typeof row.participant_muted !== "boolean"
        || !["fresh", "unavailable"].includes(row.status)
        || (row.active !== null && typeof row.active !== "boolean")
        || !Number.isSafeInteger(row.valid_for_ms) || row.valid_for_ms < 0 || row.valid_for_ms > 3_000) return null;
    ids.add(row.source_id);
    rows.push(row);
  }
  return { ...data, sources: rows };
}

/** Independently polls a bounded room source list and locally expires each lease. */
export function createMdtActivityPoller({ request, path, onSources, isCurrent = () => true,
  expectedCaptureEpoch = null, intervalMs = 1_250, timeoutMs = REQUEST_TIMEOUT_MS,
  now = () => Date.now(), timers = globalThis } = {}) {
  if (typeof request !== "function" || typeof path !== "string" || typeof onSources !== "function") {
    throw new TypeError("Invalid MDT activity poller configuration.");
  }
  let stopped = true;
  let generation = 0;
  let pollTimer = null;
  let leaseTimers = [];
  let controller = null;
  let inFlight = false;
  let nextDelay = intervalMs;

  function clearTimers() {
    if (pollTimer !== null) timers.clearTimeout(pollTimer);
    pollTimer = null;
    for (const id of leaseTimers) timers.clearTimeout(id);
    leaseTimers = [];
  }

  function schedule(ticket, delay = intervalMs) {
    if (stopped || ticket !== generation) return;
    pollTimer = timers.setTimeout(() => { pollTimer = null; void poll(ticket); }, delay);
  }

  function expireRows(rows, ticket) {
    for (const id of leaseTimers) timers.clearTimeout(id);
    leaseTimers = [];
    const startedAt = now();
    const normalized = rows.sources.map((row) => ({ ...row, active: row.status === "fresh" ? row.active : null,
      remainingMs: row.status === "fresh" ? row.valid_for_ms : 0 }));
    onSources(rows.enabled ? normalized : [], { capture_epoch: rows.capture_epoch, capture_state: rows.capture_state, enabled: rows.enabled });
    normalized.forEach((row, index) => {
      if (row.status !== "fresh" || row.remainingMs <= 0) return;
      const timeout = timers.setTimeout(() => {
        if (stopped || ticket !== generation || !isCurrent()) return;
        normalized[index] = { ...normalized[index], active: null, status: "unavailable", remainingMs: 0 };
        onSources(normalized, { capture_epoch: rows.capture_epoch, capture_state: rows.capture_state, enabled: rows.enabled });
      }, Math.max(0, row.remainingMs - Math.max(0, now() - startedAt)));
      leaseTimers.push(timeout);
    });
  }

  async function poll(ticket) {
    if (stopped || ticket !== generation || inFlight || !isCurrent()) return;
    inFlight = true;
    const startedAt = now();
    controller = requestSignal(timeoutMs);
    const activeController = controller;
    try {
      const { data } = await request(path, { signal: activeController.signal });
      if (stopped || ticket !== generation || !isCurrent()) return;
      const valid = validateActivityResponse(data);
      if (!valid) throw new Error("Invalid room activity response");
      if (Number.isSafeInteger(expectedCaptureEpoch) && valid.capture_epoch !== expectedCaptureEpoch) return;
      nextDelay = valid.enabled ? intervalMs : 10_000;
      const elapsed = Math.max(0, now() - startedAt);
      valid.sources = valid.sources.map((row) => ({ ...row,
        valid_for_ms: Math.max(0, row.valid_for_ms - elapsed),
        ...(row.status === "fresh" && row.valid_for_ms <= elapsed ? { active: null, status: "unavailable" } : {}),
      }));
      expireRows(valid, ticket);
    } catch {
      nextDelay = 5_000;
      if (!stopped && ticket === generation && isCurrent()) {
        for (const id of leaseTimers) timers.clearTimeout(id);
        leaseTimers = [];
        onSources([], { enabled: false, capture_state: "unknown", capture_epoch: 0 });
      }
    } finally {
      activeController.clear();
      if (controller === activeController) controller = null;
      if (ticket === generation) {
        inFlight = false;
        schedule(ticket, nextDelay);
      }
    }
  }

  return {
    start() { if (stopped) { stopped = false; generation += 1; void poll(generation); } },
    refresh() { if (!stopped && !inFlight) { clearTimers(); void poll(generation); } },
    stop() {
      if (stopped) return;
      stopped = true;
      generation += 1;
      clearTimers();
      controller?.abort();
      controller?.clear();
      controller = null;
      inFlight = false;
      onSources([], { enabled: false, capture_state: "unknown", capture_epoch: 0 });
    },
  };
}
