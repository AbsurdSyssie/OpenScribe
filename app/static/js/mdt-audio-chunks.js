const SAMPLE_RATE = 16_000;
const PART_SAMPLES = SAMPLE_RATE * 5;
const MAX_SPANS = 32;
const MAX_SEQUENCE = 100_000;

/** Assemble bounded PCM16 uploads without bridging gaps or buffering a meeting. */
export function createMdtAudioChunks({
  sequence = 0,
  sampleOffset = 0,
  onChunk,
  onStopped,
}) {
  if (!Number.isSafeInteger(sequence) || sequence < 0 || sequence > MAX_SEQUENCE
      || !Number.isSafeInteger(sampleOffset) || sampleOffset < 0 || typeof onChunk !== "function") {
    throw new Error("Microphone upload position is invalid.");
  }

  const lifetime = new AbortController();
  const buffer = new Uint8Array(PART_SAMPLES * 2);
  const pcm = new DataView(buffer.buffer);
  let written = 0;
  let spans = [];
  let previousEnd = null;
  let uploading = false;
  let uploadAudio = null;
  let flushWaiting = false;
  let completeDrain;
  let drainPromise;

  function finishDrain(saved) {
    completeDrain?.(saved);
    completeDrain = null;
  }

  function stop() {
    if (lifetime.signal.aborted) return;
    lifetime.abort();
    finishDrain(false);
    uploadAudio?.fill(0);
    uploadAudio = null;
    buffer.fill(0);
    written = 0;
    spans = [];
  }

  function fail(message) {
    if (lifetime.signal.aborted) return;
    stop();
    onStopped?.(message);
  }

  function flush() {
    if (lifetime.signal.aborted || !written) return;
    if (uploading) {
      flushWaiting = true;
      return;
    }
    if (sequence > MAX_SEQUENCE || !Number.isSafeInteger(sampleOffset + written)) {
      fail("The microphone reached its recording limit.");
      return;
    }

    const part = {
      sequenceNo: sequence,
      firstSampleOffset: sampleOffset,
      sampleCount: written,
      timelineSampleRate: SAMPLE_RATE,
      spans,
      pcm16: buffer.slice(0, written * 2),
    };
    sequence += 1;
    sampleOffset += written;
    buffer.fill(0, 0, written * 2);
    written = 0;
    spans = [];
    uploading = true;
    uploadAudio = part.pcm16;
    flushWaiting = false;

    void Promise.resolve().then(() => {
      if (!lifetime.signal.aborted) return onChunk(part, { signal: lifetime.signal });
    }).then(() => {
      uploading = false;
      part.pcm16.fill(0);
      uploadAudio = null;
      if (flushWaiting) flush();
      if (!uploading && !written) finishDrain(true);
    }).catch(() => {
      fail("The microphone upload fell behind or could not be saved. Reconnect to continue.");
    });
  }

  function push({ firstFrame, samples }) {
    if (lifetime.signal.aborted || drainPromise) return;
    if (!(samples instanceof Float32Array) || !samples.length || samples.length > PART_SAMPLES
        || !Number.isSafeInteger(firstFrame) || firstFrame < 0
        || !Number.isSafeInteger(firstFrame + samples.length)
        || (previousEnd !== null && firstFrame < previousEnd)) {
      fail("The microphone returned an invalid frame sequence.");
      return;
    }

    let consumed = 0;
    while (consumed < samples.length) {
      if (written === PART_SAMPLES) {
        fail("The microphone upload fell behind. Reconnect to continue.");
        return;
      }
      const count = Math.min(PART_SAMPLES - written, samples.length - consumed);
      const start = firstFrame + consumed;
      const end = start + count;
      const previousSpan = spans.at(-1);
      if (previousSpan?.timeline_end_frame === start) {
        previousSpan.file_end_sample = written + count;
        previousSpan.timeline_end_frame = end;
      } else {
        if (spans.length === MAX_SPANS) {
          fail("The microphone audio was interrupted too often. Reconnect to continue.");
          return;
        }
        spans.push({ file_start_sample: written, file_end_sample: written + count,
          timeline_start_frame: start, timeline_end_frame: end });
      }
      for (let index = 0; index < count; index += 1) {
        const sample = samples[consumed + index];
        if (!Number.isFinite(sample)) {
          fail("The microphone returned an invalid audio sample.");
          return;
        }
        const clipped = Math.max(-1, Math.min(1, sample));
        pcm.setInt16((written + index) * 2, Math.round(clipped * (clipped < 0 ? 32768 : 32767)), true);
      }
      written += count;
      consumed += count;
      previousEnd = end;
      if (written === PART_SAMPLES) {
        flush();
        if (lifetime.signal.aborted) return;
      }
    }
  }

  function drain() {
    if (lifetime.signal.aborted) return Promise.resolve(false);
    if (!drainPromise) {
      drainPromise = new Promise((resolve) => { completeDrain = resolve; });
      flush();
      if (!uploading && !written) finishDrain(true);
    }
    return drainPromise;
  }

  return { push, flush, drain, stop };
}
