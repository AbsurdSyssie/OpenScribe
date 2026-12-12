const SAMPLE_RATE = 16_000;

/** Capture one local meeting microphone. The caller owns admission and upload. */
export async function openMdtMicrophone({
  frameOffset = 0,
  signal,
  onFrames,
  onStopped,
  mediaDevices = navigator.mediaDevices,
  AudioContextCtor = window.AudioContext,
  AudioWorkletNodeCtor = window.AudioWorkletNode,
}) {
  if (!Number.isSafeInteger(frameOffset) || frameOffset < 0 || typeof onFrames !== "function"
      || !mediaDevices?.getUserMedia || !AudioContextCtor || !AudioWorkletNodeCtor) {
    throw new Error("This browser cannot capture the meeting microphone.");
  }
  if (signal?.aborted) throw new DOMException("Microphone capture was cancelled.", "AbortError");

  let context;
  let stream;
  let source;
  let worklet;
  let sink;
  let stopped = false;
  let nextClockRequest = 0;
  let clockRequest = null;
  let finishRequest = null;
  let finishPromise;

  function settleFinish(flushed) {
    if (!finishRequest) return;
    const { resolve, timeout } = finishRequest;
    finishRequest = null;
    clearTimeout(timeout);
    resolve(flushed);
  }

  function settleClockReference(frame) {
    if (!clockRequest) return;
    const request = clockRequest;
    clockRequest = null;
    clearTimeout(request.timeout);
    request.resolve(frame);
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    settleClockReference(null);
    settleFinish(false);
    signal?.removeEventListener("abort", stop);
    if (worklet) {
      worklet.port.onmessage = null;
      worklet.port.close();
      worklet.disconnect();
    }
    source?.disconnect();
    sink?.disconnect();
    for (const track of stream?.getTracks() || []) {
      track.removeEventListener("ended", onTrackEnded);
      track.stop();
    }
    if (context && context.state !== "closed") void context.close().catch(() => {});
  }

  function fail(message) {
    if (stopped) return;
    stop();
    onStopped?.(message);
  }

  function onTrackEnded() {
    fail("The microphone disconnected. Reconnect it to continue.");
  }

  signal?.addEventListener("abort", stop, { once: true });
  try {
    const newStream = await mediaDevices.getUserMedia({ audio: true, video: false });
    if (stopped) {
      for (const track of newStream.getTracks()) track.stop();
      throw new DOMException("Microphone capture was cancelled.", "AbortError");
    }
    stream = newStream;
    const tracks = stream.getAudioTracks();
    if (tracks.length !== 1 || tracks[0].readyState !== "live") {
      throw new Error("A single available microphone is required.");
    }
    tracks[0].addEventListener("ended", onTrackEnded, { once: true });
    context = new AudioContextCtor({ sampleRate: SAMPLE_RATE, latencyHint: "interactive" });
    if (context.sampleRate !== SAMPLE_RATE || !context.audioWorklet?.addModule) {
      throw new Error("This browser could not open a 16 kHz microphone.");
    }
    await context.audioWorklet.addModule("/static/js/transcribe/telehealthSourceWorklet.js");
    if (stopped) throw new DOMException("Microphone capture was cancelled.", "AbortError");

    source = context.createMediaStreamSource(stream);
    worklet = new AudioWorkletNodeCtor(context, "openscribe-telehealth-source", {
      processorOptions: { channel: "clinician" },
    });
    sink = context.createGain();
    // Process input locally without playing meeting audio back to the room.
    sink.gain.value = 0;
    source.connect(worklet).connect(sink).connect(context.destination);
    worklet.port.onmessage = ({ data }) => {
      if (stopped) return;
      if (data?.type === "flushed" && finishRequest && data.requestId === finishRequest.id) {
        settleFinish(true);
        stop();
        return;
      }
      if (data?.type === "clock-reference") {
        if (!clockRequest || data.requestId !== clockRequest.id) return;
        const frame = frameOffset + data.frame;
        settleClockReference(Number.isSafeInteger(frame) && frame >= frameOffset ? frame : null);
        return;
      }
      if (data?.type === "overflow") {
        fail("Microphone processing fell behind. Reconnect to continue.");
        return;
      }
      if (data?.type !== "frames") return;
      const firstFrame = frameOffset + data.startFrame;
      if (!(data.samples instanceof Float32Array) || !data.samples.length
          || !Number.isSafeInteger(firstFrame) || firstFrame < frameOffset) {
        fail("The microphone returned an invalid audio frame.");
        return;
      }
      try {
        onFrames({ firstFrame, samples: data.samples });
      } catch {
        fail("Microphone processing stopped. Reconnect to continue.");
      }
      if (!stopped) worklet.port.postMessage({ type: "ack" });
    };
    await context.resume();
    if (stopped) throw new DOMException("Microphone capture was cancelled.", "AbortError");
  } catch (error) {
    stop();
    if (signal?.aborted) throw new DOMException("Microphone capture was cancelled.", "AbortError");
    if (error.name === "AbortError") throw error;
    throw new Error("The meeting microphone could not be opened.");
  }

  return {
    stop,
    finish() {
      if (stopped) return Promise.resolve(false);
      if (!finishPromise) {
        finishPromise = new Promise((resolve) => {
          const id = ++nextClockRequest;
          finishRequest = { id, resolve, timeout: setTimeout(stop, 500) };
          for (const track of stream.getAudioTracks()) track.stop();
          worklet.port.postMessage({ type: "flush", requestId: id });
        });
      }
      return finishPromise;
    },
    async referenceFrame() {
      if (stopped || context.state !== "running" || clockRequest) return null;
      return new Promise((resolve) => {
        const id = ++nextClockRequest;
        clockRequest = { id, resolve, timeout: setTimeout(() => settleClockReference(null), 200) };
        worklet.port.postMessage({ type: "clock-reference", requestId: id });
      });
    },
  };
}
