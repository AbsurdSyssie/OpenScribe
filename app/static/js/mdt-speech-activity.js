const DEFAULT_THRESHOLD = 0.018;
const DEFAULT_HANGOVER_MS = 450;
const DEFAULT_REFRESH_MS = 1_000;
const MAX_SAMPLES_TO_INSPECT = 512;

/**
 * Transient per-connection speech activity derived from local PCM.
 *
 * This object retains only a boolean state and timestamps. It never stores,
 * sends, or logs samples or measured levels. `onActivity` receives
 * `{ active, refresh }`; refresh events let a future volatile transport renew
 * a short lease without treating every audio frame as a state change.
 */
export function createMdtSpeechActivity({
  onActivity,
  now = () => globalThis.performance?.now?.() ?? Date.now(),
  timers = globalThis,
  threshold = DEFAULT_THRESHOLD,
  hangoverMs = DEFAULT_HANGOVER_MS,
  refreshMs = DEFAULT_REFRESH_MS,
} = {}) {
  if (typeof onActivity !== "function" || typeof now !== "function"
      || typeof timers?.setTimeout !== "function" || typeof timers?.clearTimeout !== "function"
      || !Number.isFinite(threshold) || threshold <= 0 || threshold >= 1
      || !Number.isFinite(hangoverMs) || hangoverMs < 0
      || !Number.isFinite(refreshMs) || refreshMs <= 0) {
    throw new TypeError("Invalid MDT speech activity configuration.");
  }

  let active = false;
  let stopped = false;
  let invalidClock = false;
  let lastTimestamp = Number.NEGATIVE_INFINITY;
  let lastSentAt = Number.NEGATIVE_INFINITY;
  let lastSpeechAt = Number.NEGATIVE_INFINITY;
  let expiryTimer = null;

  function cancelExpiry() {
    if (expiryTimer !== null) timers.clearTimeout(expiryTimer);
    expiryTimer = null;
  }

  function readNow() {
    let timestamp;
    try { timestamp = now(); } catch { timestamp = Number.NaN; }
    if (!Number.isFinite(timestamp) || timestamp < lastTimestamp) {
      invalidClock = true;
      return null;
    }
    lastTimestamp = timestamp;
    return timestamp;
  }

  function emit(nextActive, timestamp, refresh = false) {
    try { onActivity({ active: nextActive, refresh }); } catch { /* Activity must not interrupt capture. */ }
    lastSentAt = timestamp;
  }

  function deactivate(timestamp) {
    cancelExpiry();
    if (active) {
      active = false;
      emit(false, Number.isFinite(timestamp) ? timestamp : lastTimestamp);
    }
    lastSpeechAt = Number.NEGATIVE_INFINITY;
  }

  function expire() {
    expiryTimer = null;
    if (stopped || invalidClock || !active) return;
    const timestamp = readNow();
    if (timestamp === null) {
      deactivate(lastTimestamp);
      return;
    }
    const remaining = hangoverMs - (timestamp - lastSpeechAt);
    if (remaining <= 0) deactivate(timestamp);
    else expiryTimer = timers.setTimeout(expire, remaining);
  }

  function clear() {
    if (stopped) return;
    deactivate(lastTimestamp);
  }

  return {
    observe(samples) {
      if (stopped || invalidClock || !(samples instanceof Float32Array) || samples.length === 0) return;
      const inspected = Math.min(samples.length, MAX_SAMPLES_TO_INSPECT);
      let squareSum = 0;
      let valid = true;
      for (let index = 0; index < inspected; index += 1) {
        const sample = samples.length <= inspected
          ? samples[index]
          : samples[Math.floor(index * samples.length / inspected)];
        if (!Number.isFinite(sample)) { valid = false; break; }
        squareSum += sample * sample;
      }
      const loud = valid && Math.sqrt(squareSum / inspected) >= threshold;
      const timestamp = readNow();
      if (timestamp === null) {
        deactivate(lastTimestamp);
        return;
      }
      if (loud) {
        lastSpeechAt = timestamp;
        cancelExpiry();
        if (active) expiryTimer = timers.setTimeout(expire, hangoverMs);
      }
      const nextActive = loud || (active && timestamp - lastSpeechAt <= hangoverMs);
      if (nextActive !== active) {
        active = nextActive;
        emit(active, timestamp);
        if (active) {
          cancelExpiry();
          expiryTimer = timers.setTimeout(expire, hangoverMs);
        } else cancelExpiry();
      } else if (active && timestamp - lastSentAt >= refreshMs) {
        emit(true, timestamp, true);
      }
    },
    clear,
    stop() {
      if (stopped) return;
      clear();
      stopped = true;
    },
  };
}
