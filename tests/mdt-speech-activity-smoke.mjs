import assert from "node:assert/strict";
import test from "node:test";
import { createMdtSpeechActivity } from "../app/static/js/mdt-speech-activity.js";
import { connectMdtCapture } from "../app/static/js/mdt-capture-client.js";

function fakeClock() {
  let now = 0;
  let nextId = 0;
  const tasks = new Map();
  return {
    now: () => now,
    timers: {
      setTimeout(callback, delay) { const id = ++nextId; tasks.set(id, { callback, due: now + delay }); return id; },
      clearTimeout(id) { tasks.delete(id); },
    },
    advance(milliseconds) {
      now += milliseconds;
      for (const [id, task] of [...tasks]) {
        if (task.due <= now) { tasks.delete(id); task.callback(); }
      }
    },
  };
}

test("activity uses bounded RMS samples, hangover, throttled refresh, and timer expiry", () => {
  const clock = fakeClock();
  const events = [];
  const activity = createMdtSpeechActivity({
    onActivity: (event) => events.push(event), now: clock.now, timers: clock.timers,
    threshold: 0.1, hangoverMs: 300, refreshMs: 100,
  });
  activity.observe(new Float32Array(10).fill(0.01));
  assert.deepEqual(events, []);
  activity.observe(new Float32Array(10).fill(0.2));
  assert.deepEqual(events, [{ active: true, refresh: false }]);
  clock.advance(99);
  activity.observe(new Float32Array(10).fill(0.2));
  assert.equal(events.length, 1);
  clock.advance(1);
  activity.observe(new Float32Array(10).fill(0.2));
  assert.deepEqual(events.at(-1), { active: true, refresh: true });
  clock.advance(150);
  activity.observe(new Float32Array(10));
  assert.deepEqual(events.at(-1), { active: true, refresh: true });
  clock.advance(151);
  assert.deepEqual(events.at(-1), { active: false, refresh: false });
  activity.stop();
  assert.equal(events.length, 4);
});

test("independent activity instances expire independently; malformed and nonfinite PCM is inactive", () => {
  const clock = fakeClock();
  const firstEvents = [];
  const secondEvents = [];
  const make = (events) => createMdtSpeechActivity({ onActivity: (event) => events.push(event),
    now: clock.now, timers: clock.timers, threshold: 0.1, hangoverMs: 50 });
  const first = make(firstEvents);
  const second = make(secondEvents);
  first.observe(new Float32Array(600));
  first.observe(new Float32Array([Number.NaN]));
  first.observe([0.5]);
  assert.deepEqual(firstEvents, []);
  const sampled = new Float32Array(2_000);
  sampled[1] = 1; // Outside the bounded evenly sampled inspection positions.
  first.observe(sampled);
  assert.deepEqual(firstEvents, []);
  first.observe(new Float32Array(2_000).fill(0.2));
  second.observe(new Float32Array(8).fill(0.2));
  assert.equal(firstEvents.at(-1).active, true);
  assert.equal(secondEvents.at(-1).active, true);
  clock.advance(50);
  assert.equal(firstEvents.at(-1).active, false);
  assert.equal(secondEvents.at(-1).active, false);
});

test("invalid or reversing clocks clear activity and prevent reactivation", () => {
  const clock = fakeClock();
  const events = [];
  const activity = createMdtSpeechActivity({ onActivity: (event) => events.push(event),
    now: clock.now, timers: clock.timers, threshold: 0.1 });
  activity.observe(new Float32Array(10).fill(0.2));
  clock.advance(10);
  activity.observe(new Float32Array(10).fill(0.2));
  clock.advance(-1);
  activity.observe(new Float32Array(10).fill(0.2));
  assert.deepEqual(events.at(-1), { active: false, refresh: false });
  clock.advance(1_000);
  activity.observe(new Float32Array(10).fill(0.2));
  assert.equal(events.length, 2);
});

async function connectMockCapture({ onActivity, microphoneOverrides = {}, signal, activityPath = null,
  completionResponse, completionRequest, audioResponse } = {}) {
  const sourceId = "11111111-1111-4111-8111-111111111111";
  const generationId = "22222222-2222-4222-8222-222222222222";
  const challengeId = "33333333-3333-4333-8333-333333333333";
  let onFrames = null;
  let onStopped = null;
  const uploaded = [];
  const completions = [];
  const sharedActivity = [];
  const request = async (path, options = {}) => {
    if (path.endsWith("/connection")) return { data: { source_id: sourceId, capture_epoch: 1,
      generation_id: generationId, first_timeline_frame: 0, next_sequence_no: 0, next_sample_offset: 0 } };
    if (path.endsWith("/clock")) return { data: { challenge_id: challengeId } };
    if (path.endsWith("/speech-activity/begin")) return { data: { status: "ready",
      publisher_nonce: "55555555-5555-4555-8555-555555555555", valid_until_ms: Date.now() + 30_000 } };
    if (path.endsWith("/speech-activity/publish")) {
      sharedActivity.push({ path, body: JSON.parse(options.body) });
      return { data: { status: "stored" } };
    }
    if (path.endsWith("/speech-activity/end")) { sharedActivity.push({ path }); return { data: { status: "ended" } }; }
    if (path.endsWith("/audio-parts")) {
      const metadata = JSON.parse(options.body.get("metadata"));
      uploaded.push(metadata);
      const spans = metadata.spans;
      const sampleCount = spans.reduce((count, span) => count + span.file_end_sample - span.file_start_sample, 0);
      if (audioResponse) return audioResponse({ path, options, metadata, sampleCount });
      return { data: { capture_epoch: 1, sequence_no: metadata.sequence_no,
        next_sample_offset: metadata.first_sample_offset + sampleCount,
        receipt_id: "44444444-4444-4444-8444-444444444444" } };
    }
    if (path.endsWith("/completion")) {
      const body = JSON.parse(options.body);
      completions.push({ path, body });
      if (completionRequest) return completionRequest({ path, options, body });
      if (completionResponse) return { data: completionResponse };
      return { data: { source_generation_id: generationId, finalization_outcome: "confirmed", duplicate: false } };
    }
    return { data: {} };
  };
  const client = await connectMdtCapture({
    request, sourcePath: "/source", sourceId, captureEpoch: 1,
    onActivity, signal, activityPath,
    openMicrophone: async ({ onFrames: receive, onStopped: stopped }) => {
      onFrames = receive;
      onStopped = stopped;
      return { referenceFrame: async () => 0, stop() {}, finish: async () => true, ...microphoneOverrides };
    },
  });
  let nextFrame = 0;
  return { client, frame: (samples) => {
    onFrames({ firstFrame: nextFrame, samples });
    nextFrame += samples.length;
  }, fail: (message) => onStopped(message), uploaded, completions, sharedActivity };
}

test("finish clears activity immediately while final PCM still reaches audio draining", async () => {
  const events = [];
  let resolveMicFinish;
  const pendingFinish = new Promise((resolve) => { resolveMicFinish = resolve; });
  const { client, frame, uploaded, completions } = await connectMockCapture({ onActivity: (event) => events.push(event),
    microphoneOverrides: { finish: () => pendingFinish } });
  frame(new Float32Array(128).fill(0.2));
  assert.equal(events.at(-1).active, true);
  const finish = client.finish();
  assert.deepEqual(events.at(-1), { active: false, refresh: false });
  const eventCount = events.length;
  frame(new Float32Array(128).fill(0.2));
  assert.equal(events.length, eventCount);
  resolveMicFinish(true);
  await finish;
  assert.equal(uploaded.length, 1, "final microphone PCM still drained to the receipt path");
  assert.deepEqual(completions[0].body, { capture_epoch: 1,
    source_generation_id: "22222222-2222-4222-8222-222222222222",
    last_receipt_id: "44444444-4444-4444-8444-444444444444", sequence_no: 0,
    source_sample_end: 256, final_frame: 256 });
  await client.finish();
  assert.equal(completions.length, 1, "idempotent finish confirms the tail once");
});

test("empty capture and invalid completion never report a confirmed tail", async () => {
  const empty = await connectMockCapture();
  await assert.rejects(empty.client.finish(), /final microphone audio could not be confirmed/);
  assert.equal(empty.completions.length, 0, "empty capture does not fabricate completion");

  const invalid = await connectMockCapture({ completionResponse: { source_generation_id: "99999999-9999-4999-8999-999999999999",
    finalization_outcome: "confirmed", duplicate: false } });
  invalid.frame(new Float32Array(64).fill(0.2));
  await assert.rejects(invalid.client.finish(), /final microphone audio could not be confirmed/);
  assert.equal(invalid.completions.length, 1);
});

test("failed audio acknowledgement prevents completion", async () => {
  const failed = await connectMockCapture({ audioResponse: () => ({ data: {
    capture_epoch: 1, sequence_no: 0, next_sample_offset: 1,
    receipt_id: "44444444-4444-4444-8444-444444444444",
  } }) });
  failed.frame(new Float32Array(64).fill(0.2));
  await assert.rejects(failed.client.finish(), /final microphone audio could not be confirmed/);
  assert.equal(failed.completions.length, 0);
});

test("completion shares the finish deadline and cancellation suppresses late completion results", async () => {
  let completeStarted;
  const started = new Promise((resolve) => { completeStarted = resolve; });
  const timed = await connectMockCapture({ completionRequest: ({ options }) => {
    completeStarted();
    return new Promise((resolve, reject) => {
      // The capture lifetime signal enforces the one shared finish deadline.
      options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), { once: true });
    });
  } });
  timed.frame(new Float32Array(64).fill(0.2));
  const startTime = Date.now();
  await assert.rejects(timed.client.finish(), /final microphone audio could not be confirmed/);
  await started;
  assert(Date.now() - startTime < 3_800, "completion remains within the shared three second stop deadline");

  const controller = new AbortController();
  let lateResolve;
  let completionSignal;
  const cancelledCapture = await connectMockCapture({ signal: controller.signal, completionRequest: ({ options }) => {
    completionSignal = options.signal;
    return new Promise((resolve, reject) => {
      lateResolve = resolve;
      options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), { once: true });
    });
  } });
  cancelledCapture.frame(new Float32Array(64).fill(0.2));
  const finishing = cancelledCapture.client.finish();
  while (!lateResolve) await new Promise((resolve) => setTimeout(resolve, 0));
  controller.abort();
  await assert.rejects(finishing);
  assert.equal(completionSignal.aborted, true);
  lateResolve({ data: { source_generation_id: "22222222-2222-4222-8222-222222222222",
    finalization_outcome: "confirmed", duplicate: false } });
  assert.equal(cancelledCapture.completions.length, 1, "late response cannot trigger another completion");
});

test("abort and microphone failure clear activity and stale frames cannot reactivate", async () => {
  const events = [];
  const controller = new AbortController();
  const { client, frame } = await connectMockCapture({ onActivity: (event) => events.push(event), signal: controller.signal });
  frame(new Float32Array(128).fill(0.2));
  assert.equal(events.at(-1).active, true);
  controller.abort();
  assert.deepEqual(events.at(-1), { active: false, refresh: false });
  const eventCount = events.length;
  frame(new Float32Array(128).fill(0.2));
  assert.equal(events.length, eventCount);
  client.stop();

  const failedEvents = [];
  let reportStopped;
  const failedCapture = await connectMockCapture({ onActivity: (event) => failedEvents.push(event) });
  reportStopped = failedCapture.fail;
  failedCapture.frame(new Float32Array(128).fill(0.2));
  reportStopped("synthetic failure");
  assert.deepEqual(failedEvents.at(-1), { active: false, refresh: false });
  const failureCount = failedEvents.length;
  failedCapture.frame(new Float32Array(128).fill(0.2));
  assert.equal(failedEvents.length, failureCount);
});

test("shared publisher sends booleans separately from audio and stays disabled by default", async () => {
  const disabled = await connectMockCapture();
  disabled.frame(new Float32Array(128).fill(0.2));
  assert.equal(disabled.sharedActivity.length, 0, "shared activity is opt-in for the capture client");
  disabled.client.stop();

  const shared = await connectMockCapture({ activityPath: "/source" });
  shared.frame(new Float32Array(128));
  await new Promise((resolve) => setTimeout(resolve, 80));
  shared.frame(new Float32Array(128).fill(0.2));
  for (let index = 0; index < 10; index += 1) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    shared.frame(new Float32Array(128).fill(0.2));
  }
  const sharedStates = shared.sharedActivity.filter((row) => row.body).map((row) => row.body.active);
  const uploadedCount = shared.uploaded.length;
  shared.client.stop();
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert.deepEqual(sharedStates, [false, true]);
  assert.equal(uploadedCount, 0, "activity traffic does not enter the audio chunk path");
  assert(shared.sharedActivity.some((row) => row.path.endsWith("/speech-activity/end")));
});
