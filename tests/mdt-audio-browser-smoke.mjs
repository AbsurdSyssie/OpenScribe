import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate } from "node:timers/promises";
import { connectMdtCapture } from "../app/static/js/mdt-capture-client.js";
import { createMdtAudioChunks } from "../app/static/js/mdt-audio-chunks.js";

test("capture setup errors reach the host with safe guidance while other upload failures stay generic", async () => {
  const sourceId = "4cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  const generation = "0cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  const challengeId = "1cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  for (const [error, expected] of [
    [Object.assign(new Error("No speech-to-text provider is selected for this team. Configure one before recording."), { captureSetup: true }),
      "No speech-to-text provider is selected for this team. Configure one before recording."],
    [Object.assign(new Error("server detail must not be shown"), { status: 422 }),
      "The microphone upload fell behind or could not be saved. Reconnect to continue."],
  ]) {
    let stoppedMessage = null;
    const capture = await connectMdtCapture({
      sourceId, sourcePath: "/source", captureEpoch: 3,
      async request(path) {
        if (path.endsWith("/connection")) return { data: { source_id: sourceId, capture_epoch: 3,
          generation_id: generation, first_timeline_frame: 100, next_sequence_no: 12, next_sample_offset: 1600 } };
        if (path.endsWith("/clock")) return { data: { challenge_id: challengeId } };
        if (path.endsWith("/ack")) return { data: {} };
        if (path.endsWith("/audio-parts")) throw error;
        throw new Error("Unexpected synthetic request");
      },
      async openMicrophone({ onFrames }) {
        return {
          referenceFrame: async () => 200,
          async finish() { onFrames({ firstFrame: 300, samples: new Float32Array(80_000) }); return true; },
          stop() {},
        };
      },
      onStopped: (message) => { stoppedMessage = message; },
    });
    await assert.rejects(capture.finish(), /final microphone audio could not be confirmed as saved/i);
    assert.equal(stoppedMessage, expected);
  }
});

test("audio parts keep source offsets, preserve timestamp gaps and encode PCM16", async () => {
  const received = [];
  const audio = createMdtAudioChunks({ sequence: 3, sampleOffset: 42, onChunk: (part) => received.push({ ...part, pcm16: part.pcm16.slice() }) });
  audio.push({ firstFrame: 100, samples: new Float32Array([-1, 1]) });
  audio.push({ firstFrame: 105, samples: new Float32Array([0]) });
  audio.flush();
  await setImmediate();
  audio.push({ firstFrame: 106, samples: new Float32Array([0]) });
  audio.flush();
  await setImmediate();

  assert.deepEqual(received.map(({ sequenceNo, firstSampleOffset, sampleCount }) =>
    [sequenceNo, firstSampleOffset, sampleCount]), [[3, 42, 3], [4, 45, 1]]);
  assert.deepEqual(received[0].spans, [
    { file_start_sample: 0, file_end_sample: 2, timeline_start_frame: 100, timeline_end_frame: 102 },
    { file_start_sample: 2, file_end_sample: 3, timeline_start_frame: 105, timeline_end_frame: 106 },
  ]);
  assert.deepEqual([...received[0].pcm16], [0, 128, 255, 127, 0, 0]);
});

test("stopping before dispatch discards audio and forbids later frame uploads", async () => {
  const received = [];
  const audio = createMdtAudioChunks({ onChunk: (part) => received.push(part) });
  audio.push({ firstFrame: 100, samples: new Float32Array([0]) });
  audio.flush();
  audio.stop();
  audio.push({ firstFrame: 101, samples: new Float32Array([0]) });
  audio.flush();
  await setImmediate();
  assert.deepEqual(received, []);
});

test("one in-flight part and one bounded buffer are allowed", async () => {
  let runningUpload;
  let pendingBytes;
  let finish;
  let stopped = 0;
  const audio = createMdtAudioChunks({
    onChunk(part, { signal }) {
      runningUpload = signal;
      pendingBytes = part.pcm16;
      return new Promise((resolve) => { finish = resolve; });
    },
    onStopped() { stopped += 1; },
  });
  const samples = new Float32Array(80_000);
  samples[0] = 1;
  audio.push({ firstFrame: 0, samples });
  await setImmediate();
  audio.push({ firstFrame: 80_000, samples: new Float32Array(80_000) });
  assert.equal(stopped, 0);
  audio.push({ firstFrame: 160_000, samples: new Float32Array(1) });
  assert.equal(stopped, 1);
  assert.equal(runningUpload.aborted, true);
  assert.equal(pendingBytes[0], 0);
  assert.equal(pendingBytes[1], 0);
  finish();
  await setImmediate();
});

test("normal stop drains a buffered part behind the current upload", async () => {
  const files = [];
  let release;
  const audio = createMdtAudioChunks({
    async onChunk(part) {
      files.push(part.sampleCount);
      if (files.length === 1) await new Promise((resolve) => { release = resolve; });
    },
  });
  audio.push({ firstFrame: 0, samples: new Float32Array(80_000) });
  await setImmediate();
  audio.push({ firstFrame: 80_000, samples: new Float32Array(120) });
  const drained = audio.drain();
  audio.push({ firstFrame: 80_120, samples: new Float32Array(240) });
  release();
  assert.equal(await drained, true);
  assert.deepEqual(files, [80_000, 120]);
});

test("capture calibrates, sends the worklet tail, and waits for its durable acknowledgement", async () => {
  const sourceId = "4cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  const generation = "0cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  const challengeId = "1cb4af5f-f731-4de3-9708-7a28bdd2b61f";
  const paths = [];
  const receipts = [];
  let saved;
  let finishCapture;
  const capture = await connectMdtCapture({
    sourceId, sourcePath: "/source", captureEpoch: 3,
    async request(path, { body, signal }) {
      paths.push(path);
      if (path.endsWith("/connection")) {
        return { data: { source_id: sourceId, capture_epoch: 3, generation_id: generation,
          first_timeline_frame: 100, next_sequence_no: 12, next_sample_offset: 1600 } };
      }
      if (path.endsWith("/clock")) return { data: { challenge_id: challengeId } };
      if (path.endsWith("/ack")) {
        assert.deepEqual(JSON.parse(body), { capture_epoch: 3, source_generation_id: generation, frame: 200 });
        return { data: {} };
      }
      if (path.endsWith("/completion")) {
        assert.deepEqual(JSON.parse(body), { capture_epoch: 3, source_generation_id: generation,
          last_receipt_id: challengeId, sequence_no: 12, source_sample_end: 1602, final_frame: 302 });
        return { data: { source_generation_id: generation, finalization_outcome: "confirmed", duplicate: false } };
      }
      assert.equal(signal.aborted, false);
      assert.deepEqual(JSON.parse(body.get("metadata")), {
        capture_epoch: 3, source_generation_id: generation, sequence_no: 12, first_sample_offset: 1600,
        spans: [{ file_start_sample: 0, file_end_sample: 2, timeline_start_frame: 300, timeline_end_frame: 302 }],
      });
      assert.deepEqual(new Uint8Array(await body.get("pcm").arrayBuffer()), Uint8Array.of(0, 128, 255, 127));
      saved();
      return new Promise((resolve) => { finishCapture = resolve; });
    },
    async openMicrophone({ onFrames }) {
      onFrames({ firstFrame: 100, samples: new Float32Array(2) });
      return {
        referenceFrame: async () => 200,
        async finish() {
          onFrames({ firstFrame: 300, samples: new Float32Array([-1, 1]) });
          return true;
        },
        stop() {},
      };
    },
    onReceipt: (receipt) => receipts.push(receipt),
  });
  assert.deepEqual(paths, ["/source/connection", "/source/clock", `/source/clock/${challengeId}/ack`,
    "/source/clock", `/source/clock/${challengeId}/ack`]);
  const saving = new Promise((resolve) => { saved = resolve; });
  const finishing = capture.finish();
  await saving;
  assert.equal(receipts.length, 0);
  finishCapture({ data: { capture_epoch: 3, sequence_no: 12, next_sample_offset: 1602, receipt_id: challengeId } });
  await finishing;
  assert.equal(receipts.length, 1);
  assert.equal(paths.at(-1), "/source/completion", "completion follows the final durable audio acknowledgement");
});
