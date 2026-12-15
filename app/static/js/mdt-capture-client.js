import { createMdtAudioChunks } from "./mdt-audio-chunks.js";
import { openMdtMicrophone } from "./mdt-microphone.js";
import { createMdtSpeechActivity } from "./mdt-speech-activity.js";
import { createMdtActivityPublisher } from "./mdt-activity-channel.js";

const CLOCK_REFRESH_MS = 8_000;
const STOP_DEADLINE_MS = 3_000;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function cancelled() {
  return new DOMException("Microphone capture was cancelled.", "AbortError");
}

function wait(milliseconds, signal) {
  if (signal.aborted) return Promise.reject(cancelled());
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", abort);
      resolve();
    }, milliseconds);
    function abort() {
      clearTimeout(timer);
      reject(cancelled());
    }
    signal.addEventListener("abort", abort, { once: true });
  });
}

/** Connect a single authorized local source and upload only calibrated audio. */
export async function connectMdtCapture({
  request, sourcePath, sourceId, captureEpoch, signal, onStopped, onReceipt, onActivity, activityPath = null,
  openMicrophone = openMdtMicrophone,
}) {
  if (!Number.isSafeInteger(captureEpoch) || captureEpoch < 1 || !UUID.test(sourceId)) {
    throw new Error("This microphone connection is unavailable.");
  }
  if (signal?.aborted) throw cancelled();
  const lifetime = new AbortController();
  let microphone;
  let chunks;
  let clockTimer;
  let finishPromise;
  const clockLifetime = new AbortController();
  let activity = null;
  let activityPublisher = null;
  let lastAcceptedAudio = null;
  let lastCapturedFrame = null;

  function stopActivity() {
    activity?.stop();
    activity = null;
    const publisher = activityPublisher;
    activityPublisher = null;
    publisher?.stop();
  }

  function stop() {
    if (lifetime.signal.aborted) return;
    signal?.removeEventListener("abort", stop);
    lifetime.abort();
    clockLifetime.abort();
    clearTimeout(clockTimer);
    stopActivity();
    chunks?.stop();
    microphone?.stop();
  }

  function fail(message) {
    if (lifetime.signal.aborted) return;
    stop();
    onStopped?.(message);
  }

  function post(path, data, requestSignal = lifetime.signal) {
    return request(path, { method: "POST", body: JSON.stringify(data), signal: requestSignal });
  }

  signal?.addEventListener("abort", stop, { once: true });
  try {
    const { data: source } = await post(`${sourcePath}/connection`, { capture_epoch: captureEpoch });
    if (lifetime.signal.aborted) throw cancelled();
    if (source?.source_id !== sourceId || source.capture_epoch !== captureEpoch || !UUID.test(source.generation_id)
        || ![source.first_timeline_frame, source.next_sequence_no, source.next_sample_offset]
          .every((value) => Number.isSafeInteger(value) && value >= 0)) {
      throw new Error("The server returned an invalid microphone position.");
    }
    const scope = { capture_epoch: captureEpoch, source_generation_id: source.generation_id };
    activityPublisher = activityPath ? createMdtActivityPublisher({ request, sourcePath: activityPath,
      captureEpoch, sourceGenerationId: source.generation_id }) : null;
    activity = typeof onActivity === "function" || activityPublisher
      ? createMdtSpeechActivity({ onActivity: (event) => {
        try { onActivity?.(event); } catch { /* Optional local observers cannot block shared publication. */ }
        activityPublisher?.setActive(event.active);
      } }) : null;
    microphone = await openMicrophone({
      frameOffset: source.first_timeline_frame, signal: lifetime.signal,
      onFrames: (packet) => {
        if (lifetime.signal.aborted) return;
        activity?.observe(packet?.samples);
        activityPublisher?.frame();
        if (packet?.samples instanceof Float32Array && Number.isSafeInteger(packet.firstFrame)
            && packet.samples.length > 0 && Number.isSafeInteger(packet.firstFrame + packet.samples.length)) {
          lastCapturedFrame = packet.firstFrame + packet.samples.length;
        }
        chunks?.push(packet);
      }, onStopped: fail,
    });
    if (lifetime.signal.aborted) { microphone.stop(); throw cancelled(); }

    async function calibrate() {
      const { data } = await post(`${sourcePath}/clock`, scope, clockLifetime.signal);
      if (clockLifetime.signal.aborted) throw cancelled();
      if (!UUID.test(data?.challenge_id || "")) throw new Error("The server returned an invalid clock challenge.");
      const frame = await microphone.referenceFrame();
      if (clockLifetime.signal.aborted) throw cancelled();
      if (!Number.isSafeInteger(frame) || frame < source.first_timeline_frame) {
        throw new Error("The microphone clock could not be read.");
      }
      await post(`${sourcePath}/clock/${encodeURIComponent(data.challenge_id)}/ack`, { ...scope, frame }, clockLifetime.signal);
    }

    async function maintainClock() {
      try {
        await calibrate();
        if (!clockLifetime.signal.aborted) clockTimer = setTimeout(maintainClock, CLOCK_REFRESH_MS);
      } catch {
        if (!clockLifetime.signal.aborted) fail("The microphone clock could not be refreshed. Reconnect to continue.");
      }
    }

    await calibrate();
    await wait(1_000, lifetime.signal);
    await calibrate();
    if (lifetime.signal.aborted) throw cancelled();

    chunks = createMdtAudioChunks({
      sequence: source.next_sequence_no,
      sampleOffset: source.next_sample_offset,
      async onChunk(part, { signal: uploadSignal }) {
        const form = new FormData();
        form.append("metadata", JSON.stringify({ ...scope, sequence_no: part.sequenceNo,
          first_sample_offset: part.firstSampleOffset, spans: part.spans }));
        form.append("pcm", new Blob([part.pcm16], { type: "application/octet-stream" }), "audio.pcm");
        const upload = () => request(`${sourcePath}/audio-parts`, { method: "POST", body: form, signal: uploadSignal });
        let data;
        try {
          ({ data } = await upload());
        } catch (error) {
          if (uploadSignal.aborted) throw error;
          if (error.captureSetup) {
            fail(error.message);
            return;
          }
          if (error.status && error.status < 500 && error.code !== "mdt_intake_retry") {
            throw error;
          }
          await wait(600, uploadSignal);
          ({ data } = await upload());
        }
        if (uploadSignal.aborted) return;
        if (data?.capture_epoch !== captureEpoch || data.sequence_no !== part.sequenceNo
            || data.next_sample_offset !== part.firstSampleOffset + part.sampleCount || !UUID.test(data.receipt_id)) {
          throw new Error("The server did not confirm this audio part.");
        }
        lastAcceptedAudio = { last_receipt_id: data.receipt_id, sequence_no: data.sequence_no,
          source_sample_end: data.next_sample_offset,
          final_frame: part.spans.at(-1)?.timeline_end_frame };
        onReceipt?.(data);
      },
      onStopped: fail,
    });
    clockTimer = setTimeout(maintainClock, CLOCK_REFRESH_MS);
    function finish() {
      if (!finishPromise) {
        // Final microphone frames still drain into audio chunks, but cannot
        // reactivate the transient activity indicator.
        stopActivity();
        finishPromise = (async () => {
          clearTimeout(clockTimer);
          clockLifetime.abort();
          let finishTimedOut = false;
          const deadline = setTimeout(() => { finishTimedOut = true; stop(); }, STOP_DEADLINE_MS);
          try {
            if (lifetime.signal.aborted || !await microphone.finish() || !await chunks.drain()) {
              throw new Error("The final microphone audio could not be confirmed as saved.");
            }
            if (!lastAcceptedAudio || !Number.isSafeInteger(lastCapturedFrame)
                || lastAcceptedAudio.final_frame !== lastCapturedFrame) {
              throw new Error("The final microphone audio could not be confirmed as saved.");
            }
            const completion = { ...scope, ...lastAcceptedAudio };
            const { data } = await post(`${sourcePath}/completion`, completion);
            if (lifetime.signal.aborted || data?.source_generation_id !== scope.source_generation_id
                || data.finalization_outcome !== "confirmed" || typeof data.duplicate !== "boolean") {
              throw new Error("The final microphone audio could not be confirmed as saved.");
            }
          } catch (error) {
            if (finishTimedOut) throw new Error("The final microphone audio could not be confirmed as saved.");
            throw error;
          } finally {
            clearTimeout(deadline);
            stop();
          }
        })();
      }
      return finishPromise;
    }
    return { stop, finish };
  } catch (error) {
    stop();
    throw error;
  }
}
