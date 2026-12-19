import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the synthetic media-controller test")
def test_deepgram_startup_prepares_vad_in_parallel_and_waits_for_capture(tmp_path):
    root = tmp_path / "module-root"
    transcribe = root / "app/static/js/transcribe"
    transcribe.mkdir(parents=True)
    (root / "package.json").write_text('{"type":"module"}')
    source_root = Path(__file__).parents[1]
    (root / "app/static/js/csrf.js").write_text((source_root / "app/static/js/csrf.js").read_text())
    (transcribe / "media.js").write_text((source_root / "app/static/js/transcribe/media.js").read_text())
    (transcribe / "micVisualizer.js").write_text((source_root / "app/static/js/transcribe/micVisualizer.js").read_text())
    (transcribe / "deepgramLiveStream.js").write_text((source_root / "app/static/js/transcribe/deepgramLiveStream.js").read_text())
    (transcribe / "vadCapture.js").write_text((source_root / "app/static/js/transcribe/vadCapture.js").read_text())

    script = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};
let recordingTimerStarts = 0;
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
globalThis.window = {
  location: { protocol: 'https:', host: 'openscribe.test', href: 'https://openscribe.test/transcribe' },
  localStorage: { getItem: () => null, setItem: () => {} },
  crypto: { randomUUID: () => 'synthetic-random-id' },
  OpenScribeCSRF: { getToken: () => 'synthetic-csrf' },
  setTimeout, clearTimeout, setInterval: () => ++recordingTimerStarts, clearInterval: () => {}, confirm: () => true,
};
const dispatched = [];
globalThis.document = {
  hidden: false, cookie: '', addEventListener: () => {},
  dispatchEvent: (event) => { dispatched.push(event.type); }, querySelector: () => null,
};
globalThis.CustomEvent = class CustomEvent { constructor(type) { this.type = type; } };
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { mediaDevices: { getUserMedia: async () => {
    if (pendingMicRequest) return pendingMicRequest.promise;
    const track = { stopped: false, stop() { this.stopped = true; } };
    const stream = { track, getTracks: () => [track] };
    micStreams.push(stream);
    return stream;
  } } },
});

class FakeWebSocket {
  static OPEN = 1;
  static CLOSING = 2;
  constructor(url) { this.url = url; this.readyState = 0; this.bufferedAmount = 0; this.sent = []; this.listeners = {}; FakeWebSocket.last = this; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  emit(name, event = {}) { for (const callback of this.listeners[name] || []) callback(event); }
  send(value) {
    this.sent.push(value);
    if (typeof value === 'string' && JSON.parse(value).type === 'stop') {
      queueMicrotask(() => this.json({ type: 'finalized' }));
    }
  }
  close() { this.readyState = 3; this.emit('close'); }
  open() { this.readyState = FakeWebSocket.OPEN; this.emit('open'); }
  json(value) { this.emit('message', { data: JSON.stringify(value) }); }
}
globalThis.WebSocket = FakeWebSocket;

const vadDeferreds = [];
const startDeferreds = [];
const vadInstances = [];
const micStreams = [];
let pendingMicRequest = null;
class FakeMicVAD {
  static new(options) {
    const pending = deferred();
    const defaults = {
      getStream: async () => navigator.mediaDevices.getUserMedia({ audio: true }),
      pauseStream: async (stream) => stream.getTracks().forEach((track) => track.stop()),
    };
    vadDeferreds.push({ options: { ...defaults, ...options }, pending });
    return pending.promise;
  }
  constructor(options) { this.options = options; this.started = false; this.destroyed = false; this.frameProcessor = { audioBuffer: [] }; }
  async start() {
    this.startCalled = true;
    this.stream = await this.options.getStream();
    const pending = deferred();
    startDeferreds.push(pending);
    await pending.promise;
    this.started = true;
  }
  async pause() {
    if (this.started) await this.options.pauseStream(this.stream);
    this.started = false;
  }
  destroy() { this.destroyed = true; if (this.started) void this.pause(); }
}
window.vad = { MicVAD: FakeMicVAD };

const recordListeners = {};
const recordButton = {
  disabled: false,
  addEventListener(name, callback) { (recordListeners[name] ||= []).push(callback); },
  click() { for (const callback of recordListeners.click || []) callback(); },
};
const statuses = [];
const { createAudioCaptureController } = await import(pathToFileURL(process.argv[1]));
const controller = createAudioCaptureController({
  dom: { recordToggleButton: recordButton },
  config: {
    batchVadPreRollMs: 0, batchVadSilenceThresholdMs: 0, batchVadTrailingBufferMs: 0,
    liveChunkOverlapMs: 0, liveChunkUploadMinIntervalMs: 0, liveMaxChunkMs: 30000,
    liveMinChunkMs: 100, livePostRollTrimMs: 0, livePreRollMs: 0,
    liveRestartDelayMs: 0, liveSilenceThresholdMs: 2000,
    liveVadAssetBasePath: '/', liveVadModel: 'synthetic', liveVadOnnxBasePath: '/', liveVadSampleRate: 16000,
  },
  canUseLiveInput: () => true, canUseWholeFileInput: () => false,
  getState: () => ({ transcriptId: '11111111-1111-4111-8111-111111111111', activeIngestionMode: 'live_chunked', deepgramLiveStreamingAvailable: true, nextLiveChunkSequenceNo: 1 }),
  setNextLiveChunkSequenceNo: () => {}, getDefaultMicStatusState: () => ({ message: 'ready', kind: '' }),
  syncTranscriptTitleIfNeeded: async () => {}, finalizeLiveCapture: async () => null,
  fetchWorkspace: async () => null, pollWorkspace: () => {}, scheduleWorkspaceRefreshBurst: () => {},
  parseErrorResponse: async () => 'error', parseErrorMessage: async (_response, fallback) => fallback,
  setMicButtons: () => {}, setMicStatus: (message) => statuses.push(message),
  setVisibleStatus: (state) => statuses.push(state), setSessionProgress: () => {},
  setRetryAvailability: () => {}, showFlash: () => {}, reflectBackendStatus: () => {},
  reportMicIssue: () => {}, confirmBeforeStartRecording: async () => true,
});
controller.attachDomListeners();
const waitFor = async (predicate, label) => {
  for (let attempt = 0; attempt < 100; attempt += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  assert.fail(`Timed out waiting for ${label}`);
};

recordButton.click();
await waitFor(() => FakeWebSocket.last && vadDeferreds.length > 0, 'parallel socket and VAD initialization');
const socket = FakeWebSocket.last;
assert.equal(vadDeferreds[0].options.startOnLoad, false, 'VAD preparation must not open the microphone');
assert.equal(vadInstances.length, 0);
socket.open();
await waitFor(() => socket.sent.some((value) => typeof value === 'string' && JSON.parse(value).type === 'start'), 'stream start request');
assert.ok(!statuses.includes('listening'), 'socket callbacks must not claim capture is listening before VAD starts');

const vad = new FakeMicVAD(vadDeferreds[0].options);
vadInstances.push(vad);
vadDeferreds[0].pending.resolve(vad);
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(vad.startCalled, undefined, 'microphone must wait for server readiness');
socket.json({ type: 'ready', stream_id: '22222222-2222-4222-8222-222222222222', sample_rate: 16000, encoding: 'pcm_s16le' });
await waitFor(() => vad.startCalled, 'actual microphone startup');
await waitFor(() => startDeferreds.length === 1, 'microphone acquired');
assert.ok(!dispatched.includes('openscribe:recording-started'), 'recording event waits for microphone startup');
assert.ok(!statuses.includes('listening'), 'Listening waits for microphone startup');
assert.equal(recordingTimerStarts, 0, 'recording timer waits for microphone startup');

startDeferreds[0].resolve();
await waitFor(() => dispatched.includes('openscribe:recording-started'), 'recording started event');
assert.ok(statuses.includes('listening'));
assert.equal(recordingTimerStarts, 1, 'recording timer starts with microphone capture');
assert.equal(controller.isCaptureUiActive(), true);
recordButton.click();
await waitFor(() => !controller.isCaptureUiActive(), 'capture stop');
assert.equal(vad.stream.track.stopped, true, 'normal Stop releases the active microphone track');

const startAnotherAttempt = async ({ holdMic = false } = {}) => {
  const previousSocket = FakeWebSocket.last;
  const previousStartCount = startDeferreds.length;
  if (holdMic) pendingMicRequest = deferred();
  recordButton.click();
  await waitFor(() => FakeWebSocket.last !== previousSocket && vadDeferreds.length > vadInstances.length, 'retry socket and VAD initialization');
  const retrySocket = FakeWebSocket.last;
  const vadIndex = vadDeferreds.length - 1;
  retrySocket.open();
  await waitFor(() => retrySocket.sent.some((value) => typeof value === 'string' && JSON.parse(value).type === 'start'), 'retry stream start');
  const retryVad = new FakeMicVAD(vadDeferreds[vadIndex].options);
  vadInstances.push(retryVad);
  vadDeferreds[vadIndex].pending.resolve(retryVad);
  retrySocket.json({ type: 'ready', stream_id: `22222222-2222-4222-8222-22222222222${vadIndex}`, sample_rate: 16000, encoding: 'pcm_s16le' });
  await waitFor(() => retryVad.startCalled, 'retry microphone startup');
  if (holdMic) {
    await waitFor(() => pendingMicRequest !== null, 'deferred microphone request');
  } else {
    await waitFor(() => startDeferreds.length > previousStartCount, 'retry microphone acquired');
  }
  return { retrySocket, retryVad };
};

const cancelledAttempt = await startAnotherAttempt({ holdMic: true });
recordButton.click();
await waitFor(() => !controller.isCaptureUiActive(), 'pending microphone cancellation');
const cancelledMicRequest = pendingMicRequest;
pendingMicRequest = null;
const overlappingRetry = await startAnotherAttempt();
const retryMicStream = overlappingRetry.retryVad.stream;
const lateTrack = { stopped: false, stop() { this.stopped = true; } };
const lateMicStream = { track: lateTrack, getTracks: () => [lateTrack] };
cancelledMicRequest.resolve(lateMicStream);
await waitFor(() => lateTrack.stopped, 'late microphone track release');
await new Promise((resolve) => setTimeout(resolve, 0));
assert.equal(cancelledAttempt.retryVad.started, false, 'late permission resolution must not resume capture');
assert.equal(retryMicStream.track.stopped, false, 'a stale permission result must not stop the retry microphone');
startDeferreds.at(-1).resolve();
await waitFor(() => overlappingRetry.retryVad.started, 'retry while stale permission settles');
recordButton.click();
await waitFor(() => !controller.isCaptureUiActive(), 'overlapping retry stop');
assert.equal(retryMicStream.track.stopped, true, 'the retry releases its own microphone on Stop');

const failedAttempt = await startAnotherAttempt();
startDeferreds.at(-1).reject(new Error('synthetic microphone startup failure'));
await waitFor(() => !controller.isCaptureUiActive(), 'failed microphone startup teardown');
assert.equal(failedAttempt.retryVad.stream.track.stopped, true, 'failed startup releases its microphone track');
const startedEventsAfterFailure = dispatched.filter((event) => event === 'openscribe:recording-started').length;
assert.equal(failedAttempt.retryVad.started, false);
const successfulRetry = await startAnotherAttempt();
startDeferreds.at(-1).resolve();
await waitFor(() => successfulRetry.retryVad.started, 'retry after startup failure');
await waitFor(() => dispatched.filter((event) => event === 'openscribe:recording-started').length === startedEventsAfterFailure + 1, 'retry recording event');
recordButton.click();
await waitFor(() => !controller.isCaptureUiActive(), 'retry stop');
"""
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "-e", script, str(transcribe / "media.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the synthetic media-controller test")
def test_live_chunk_drain_blocks_restart_and_retries_before_queued_parts(tmp_path):
    root = tmp_path / "module-root"
    transcribe = root / "app/static/js/transcribe"
    transcribe.mkdir(parents=True)
    (root / "package.json").write_text('{"type":"module"}')
    source_root = Path(__file__).parents[1]
    (root / "app/static/js/csrf.js").write_text((source_root / "app/static/js/csrf.js").read_text())
    for name in ("media.js", "micVisualizer.js", "deepgramLiveStream.js", "vadCapture.js"):
        (transcribe / name).write_text((source_root / "app/static/js/transcribe" / name).read_text())

    script = r"""
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
};
const timers = new Map();
let timerId = 0;
const fastTimeout = (callback, delay = 0) => {
  const id = ++timerId;
  const timer = setTimeout(() => { timers.delete(id); callback(); }, Math.min(delay, 1));
  timers.set(id, timer);
  return id;
};
const clearFastTimeout = (id) => { clearTimeout(timers.get(id)); timers.delete(id); };
globalThis.window = {
  location: { protocol: 'https:', host: 'openscribe.test', href: 'https://openscribe.test/transcribe' },
  localStorage: { getItem: () => null, setItem: () => {} },
  crypto: { randomUUID: (() => { let n = 0; return () => `synthetic-id-${++n}`; })() },
  setTimeout: fastTimeout, clearTimeout: clearFastTimeout,
  setInterval: () => ++timerId, clearInterval: () => {}, confirm: () => true,
};
const documentListeners = new Map();
globalThis.document = {
  hidden: false, cookie: '',
  addEventListener(name, callback) { const list = documentListeners.get(name) || []; list.push(callback); documentListeners.set(name, list); },
  dispatchEvent(event) { for (const callback of documentListeners.get(event.type) || []) callback(event); },
  querySelector: () => null,
};
globalThis.CustomEvent = class CustomEvent { constructor(type, init = {}) { this.type = type; Object.assign(this, init); } };
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }) } },
});
const vadInstances = [];
class FakeMicVAD {
  static async new(options) { const vad = new FakeMicVAD(options); vadInstances.push(vad); return vad; }
  constructor(options) { this.options = options; this.frameProcessor = { audioBuffer: [] }; this.started = false; }
  async start() { await this.options.getStream(); this.started = true; }
  async pause() { this.started = false; if (this.fireMisfireOnPause) this.options.onVADMisfire(); }
  destroy() { this.started = false; }
}
window.vad = { MicVAD: FakeMicVAD };
const listeners = {};
const recordButton = { disabled: false, addEventListener(name, fn) { (listeners[name] ||= []).push(fn); }, click() { for (const fn of listeners.click || []) fn(); } };
const retryListeners = {};
const retryButton = { disabled: false, addEventListener(name, fn) { (retryListeners[name] ||= []).push(fn); }, click() { if (!this.disabled) for (const fn of retryListeners.click || []) fn(); } };
const discardListeners = {};
const discardButton = { disabled: false, addEventListener(name, fn) { (discardListeners[name] ||= []).push(fn); }, click() { if (!this.disabled) for (const fn of discardListeners.click || []) fn(); } };
const retryRegion = { hidden: true };
const retryMessage = { textContent: '' };
let transcriptId = 'tx-a';
let nextSequence = 1;
let uploadCalls = [];
let initialUpload = deferred();
let mode = 'hold-first';
let failRequestsRemaining = 0;
let holdRetryCallNumber = null;
let heldRetryUpload = null;
let finalized = [];
const statuses = [];
const response = (status = 202, body = {}) => ({ ok: status >= 200 && status < 300, status, json: async () => body, headers: { get: () => null } });
const csrfFetch = async (url, options = {}) => {
  if (url === '/api/v1/capture-activity' && options.method === 'POST') return response(201, { id: `lease-${transcriptId}` });
  if (url.includes('/capture-activity/') && options.method === 'DELETE') return response(204);
  if (url.endsWith('/audio-chunks')) {
    const call = { url, body: options.body, key: options.headers?.['Idempotency-Key'] };
    uploadCalls.push(call);
    if (mode === 'hold-first' && uploadCalls.length === 1) return initialUpload.promise;
    if (mode === 'fail-first' && failRequestsRemaining > 0) { failRequestsRemaining -= 1; return response(500); }
    if (mode === 'hold-retry' && uploadCalls.length === holdRetryCallNumber) return heldRetryUpload.promise;
    return response(202, {});
  }
  return response(200, {});
};
globalThis.fetch = csrfFetch;
window.OpenScribeCSRF = { getToken: () => 'synthetic-csrf' };
const { createAudioCaptureController } = await import(pathToFileURL(process.argv[1]));
const controller = createAudioCaptureController({
  dom: {
    recordToggleButton: recordButton,
    pendingAudioRetryButton: retryButton,
    pendingAudioDiscardButton: discardButton,
    pendingAudioRetryRegion: retryRegion,
    pendingAudioRetryMessage: retryMessage,
  },
  config: {
    batchVadPreRollMs: 0, batchVadSilenceThresholdMs: 0, batchVadTrailingBufferMs: 0,
    liveChunkOverlapMs: 0, liveChunkUploadMinIntervalMs: 0, liveMaxChunkMs: 30000,
    liveMinChunkMs: 100, livePostRollTrimMs: 0, livePreRollMs: 0,
    liveRestartDelayMs: 0, liveSilenceThresholdMs: 2000,
    liveVadAssetBasePath: '/', liveVadModel: 'synthetic', liveVadOnnxBasePath: '/', liveVadSampleRate: 16000,
  },
  canUseLiveInput: () => true, canUseWholeFileInput: () => false,
  getState: () => ({ transcriptId, activeIngestionMode: 'live_chunked', deepgramLiveStreamingAvailable: false, nextLiveChunkSequenceNo: nextSequence }),
  setNextLiveChunkSequenceNo: (value, uploadTranscriptId) => { if (uploadTranscriptId === transcriptId) nextSequence = Math.max(nextSequence, value); },
  getDefaultMicStatusState: () => ({ message: 'ready', kind: '' }),
  syncTranscriptTitleIfNeeded: async () => {}, finalizeLiveCapture: async ({ transcriptId: target }) => { finalized.push(target); },
  fetchWorkspace: async () => null, pollWorkspace: () => {}, scheduleWorkspaceRefreshBurst: () => {},
  parseErrorResponse: async () => ({ message: 'synthetic upload failure' }), parseErrorMessage: async (_response, fallback) => fallback,
  setMicButtons: () => {}, setMicStatus: (value) => statuses.push(value), setVisibleStatus: () => {}, setSessionProgress: () => {},
  setRetryAvailability: () => {}, showFlash: () => {}, reflectBackendStatus: () => {}, reportMicIssue: (error) => statuses.push(error?.message || ''),
  confirmBeforeStartRecording: async () => true,
});
controller.attachDomListeners();
const waitFor = async (predicate, label) => {
  for (let attempt = 0; attempt < 500; attempt += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  assert.fail(`Timed out waiting for ${label}; status events: ${statuses.join(' | ')}`);
};
const start = async (index) => {
  recordButton.click();
  await waitFor(() => vadInstances.length > index && vadInstances[index].started, `capture ${index + 1} start`);
};
const emitSpeech = (vad) => {
  vad.options.onSpeechStart();
  vad.options.onSpeechEnd(new Float32Array(16000));
};

// A Stop drain stays reserved until the accepted upload and finalization finish.
await start(0);
emitSpeech(vadInstances[0]);
await waitFor(() => uploadCalls.length === 1, 'first upload request');
vadInstances[0].fireMisfireOnPause = true;
recordButton.click();
await waitFor(() => !controller.isCaptureUiActive(), 'stop while upload is pending');
recordButton.click();
await new Promise((resolve) => setTimeout(resolve, 10));
assert.equal(vadInstances.length, 1, 'a second capture cannot start before the prior upload drain finishes');
assert.equal(uploadCalls.length, 1, 'stop/restart cannot send a duplicate chunk sequence');
initialUpload.resolve(response(202));
await waitFor(() => finalized.includes('tx-a'), 'old transcript finalization');
assert.equal(finalized.filter((id) => id === 'tx-a').length, 1, 'VAD misfire and Stop share one guarded finalization');
await start(1);

// A failed first utterance holds later queued audio. Retry keeps its sequence/key;
// the second utterance is sent only after that retry is accepted.
mode = 'fail-first';
failRequestsRemaining = 3;
const firstTryIndex = uploadCalls.length;
emitSpeech(vadInstances[1]);
emitSpeech(vadInstances[1]);
await waitFor(() => retryRegion.hidden === false, 'failed chunk retry prompt');
assert.equal(uploadCalls.length, firstTryIndex + 3, 'the queued successor stays behind the failed part');
const failedAttempts = uploadCalls.slice(firstTryIndex, firstTryIndex + 3);
assert.deepEqual(failedAttempts.map((call) => call.body.get('chunk_sequence_no')), ['2', '2', '2']);
assert.equal(new Set(failedAttempts.map((call) => call.key)).size, 1, 'automatic retries reuse the idempotency key');
assert.equal(nextSequence, 2, 'failed uploads do not advance the sequence');
transcriptId = 'tx-b';
for (const callback of documentListeners.get('transcribe:active-transcript-changed') || []) callback({ type: 'transcribe:active-transcript-changed' });
assert.equal(retryButton.disabled, true, 'retry is unavailable while another transcript is active');
recordButton.click();
await new Promise((resolve) => setTimeout(resolve, 10));
assert.equal(vadInstances.length, 2, 'a pending transcript drain blocks capture on a different transcript');
assert.ok(uploadCalls.every((call) => call.url.includes('/tx-a/')), 'no queued retry is posted to the newly selected transcript');
transcriptId = 'tx-a';
for (const callback of documentListeners.get('transcribe:active-transcript-changed') || []) callback({ type: 'transcribe:active-transcript-changed' });
mode = 'hold-retry';
holdRetryCallNumber = firstTryIndex + 4;
heldRetryUpload = deferred();
retryButton.click();
await waitFor(() => uploadCalls.length === firstTryIndex + 4, 'manual retry request');
discardButton.click();
assert.equal(discardButton.disabled, true, 'discard waits while the retry is in flight');
assert.equal(uploadCalls.length, firstTryIndex + 4, 'queued successor cannot pass an unresolved retry');
mode = 'accepted';
heldRetryUpload.resolve(response(202));
await waitFor(() => uploadCalls.length === firstTryIndex + 5, 'retry accepted and successor uploaded');
const retried = uploadCalls[firstTryIndex + 3];
const successor = uploadCalls[firstTryIndex + 4];
assert.equal(retried.body.get('chunk_sequence_no'), '2');
assert.equal(retried.key, failedAttempts[0].key, 'manual retry reuses the failed part key');
assert.equal(successor.body.get('chunk_sequence_no'), '3', 'queued successor follows accepted retry');
assert.notEqual(successor.key, retried.key);
await waitFor(() => finalized.filter((id) => id === 'tx-a').length >= 2, 'queued transcript drain finalized');
assert.equal(nextSequence, 4);

// Discard stays usable for later pending parts and resolves each one only once.
await start(2);
mode = 'fail-first';
failRequestsRemaining = 3;
emitSpeech(vadInstances[2]);
await waitFor(() => retryRegion.hidden === false, 'first explicit discard prompt');
assert.equal(discardButton.disabled, false);
discardButton.click();
await waitFor(() => retryRegion.hidden, 'first pending part discarded');
await waitFor(() => finalized.filter((id) => id === 'tx-a').length >= 3, 'first discarded drain finalized');
assert.equal(discardButton.disabled, false, 'discard control is reset after resolving a part');

await start(3);
failRequestsRemaining = 3;
emitSpeech(vadInstances[3]);
await waitFor(() => retryRegion.hidden === false, 'second explicit discard prompt');
assert.equal(discardButton.disabled, false, 'discard control is available for the next pending part');
discardButton.click();
await waitFor(() => retryRegion.hidden, 'second pending part discarded');
await waitFor(() => finalized.filter((id) => id === 'tx-a').length >= 4, 'second discarded drain finalized');
"""
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "-e", script, str(transcribe / "media.js")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
