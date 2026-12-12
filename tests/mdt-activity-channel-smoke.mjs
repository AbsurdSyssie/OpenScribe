import assert from "node:assert/strict";
import test from "node:test";
import { createMdtActivityPoller, createMdtActivityPublisher } from "../app/static/js/mdt-activity-channel.js";

const sourceId = "11111111-1111-4111-8111-111111111111";
const generationA = "22222222-2222-4222-8222-222222222222";
const generationB = "33333333-3333-4333-8333-333333333333";
const nonceA = "44444444-4444-4444-8444-444444444444";
const nonceB = "55555555-5555-4555-8555-555555555555";

function fakeClock(start = Date.now()) {
  let now = start;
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
      let due;
      do {
        due = [...tasks.entries()].filter(([, task]) => task.due <= now);
        for (const [id, task] of due) { tasks.delete(id); task.callback(); }
      } while (due.length);
    },
    pendingDelays() { return [...tasks.values()].map((task) => task.due - now); },
  };
}

async function flush() {
  for (let index = 0; index < 3; index += 1) {
    await Promise.resolve();
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function ready(nonce, clock) {
  return { data: { status: "ready", publisher_nonce: nonce, valid_until_ms: clock.now() + 30_000 } };
}

test("publisher coalesces updates, renews quiet only with frames, and ends after frames stop", async () => {
  const published = [];
  const calls = [];
  const failures = [];
  let activeRequests = 0;
  let maxRequests = 0;
  let resolveFirst;
  const request = async (path, options) => {
    calls.push(path);
    activeRequests += 1;
    maxRequests = Math.max(maxRequests, activeRequests);
    try {
      if (path.endsWith("/begin")) return { data: { status: "ready", publisher_nonce: nonceA, valid_until_ms: Date.now() + 30_000 } };
      if (path.endsWith("/publish")) {
        const body = JSON.parse(options.body);
        published.push(body);
        if (published.length === 1) return await new Promise((resolve) => { resolveFirst = resolve; });
        return { data: { status: "stored" } };
      }
      if (path.endsWith("/end")) return { data: { status: "ended" } };
      throw new Error("unexpected activity path");
    } finally { activeRequests -= 1; }
  };
  const publisher = createMdtActivityPublisher({ request, sourcePath: "/source", captureEpoch: 4,
    sourceGenerationId: generationA, onUnavailable: () => failures.push(true) });
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const keepFrames = async (milliseconds) => {
    for (let elapsed = 0; elapsed < milliseconds; elapsed += 100) {
      await wait(100);
      publisher.frame();
    }
  };
  publisher.frame(); await wait(40);
  assert.equal(published.length, 1, `initial publish path missing: ${calls.join(",")} / unavailable=${failures.length}`);
  assert.equal(published[0].active, false, "quiet frames publish an explicit false");
  assert.equal(published[0].sequence, 1, "first server sequence starts at one");
  publisher.setActive(true); publisher.frame(); await keepFrames(1_000);
  publisher.setActive(false); publisher.frame(); await keepFrames(1_000);
  assert.equal(published.length, 1, "only one request remains in flight; newer states coalesce");
  resolveFirst({ data: { status: "stored" } }); await keepFrames(1_000);
  assert(published.length >= 2, "the latest state is published after the slow request settles");
  assert(published.slice(1).every((row) => row.active === false), "only the latest coalesced boolean is sent");
  assert(published.every((row, index) => row.sequence === index + 1), "publisher sequences increase strictly");
  assert.equal(maxRequests, 1, "source publisher never overlaps requests");
  const publishedBeforeFramesStop = published.length;
  await wait(1_800);
  assert.equal(published.length, publishedBeforeFramesStop, "activity is not renewed after audio frames stop");
  assert(calls.some((path) => path.endsWith("/speech-activity/end")), "frame timeout ends the source lease");
  publisher.stop();
});

test("missing lease starts a new nonce, while stop fences a late begin", async () => {
  const clock = fakeClock();
  let begins = 0;
  const bodies = [];
  const publisher = createMdtActivityPublisher({ sourcePath: "/source", captureEpoch: 2,
    sourceGenerationId: generationA, now: clock.now, timers: clock.timers,
    request: async (path, options) => {
      if (path.endsWith("/begin")) return ready(++begins === 1 ? nonceA : nonceB, clock);
      if (path.endsWith("/publish")) { bodies.push(JSON.parse(options.body)); return { data: { status: bodies.length === 1 ? "missing" : "stored" } }; }
      return { data: { status: "ended" } };
    } });
  publisher.frame(); clock.advance(0); await flush();
  assert.equal(begins, 1);
  clock.advance(300); publisher.frame();
  clock.advance(300); publisher.frame();
  clock.advance(300); await flush();
  clock.advance(300); publisher.frame();
  clock.advance(300); publisher.frame();
  clock.advance(300); await flush();
  assert.equal(begins, 2);
  assert.equal(bodies[1].publisher_nonce, nonceB);
  publisher.stop(); await flush();

  let resolveBegin;
  let latePublishes = 0;
  const stale = createMdtActivityPublisher({ sourcePath: "/source", captureEpoch: 2,
    sourceGenerationId: generationB, now: clock.now, timers: clock.timers,
    request: async (path) => {
      if (path.endsWith("/begin")) return await new Promise((resolve) => { resolveBegin = resolve; });
      latePublishes += 1; return { data: { status: "stored" } };
    } });
  stale.frame(); clock.advance(0); await flush();
  stale.stop();
  resolveBegin(ready(nonceA, clock)); await flush();
  assert.equal(latePublishes, 0, "a late begin cannot publish after source teardown");
});

test("a late publish after teardown cannot revive activity", async () => {
  const clock = fakeClock();
  let resolvePublish;
  const calls = [];
  const publisher = createMdtActivityPublisher({ sourcePath: "/source", captureEpoch: 9,
    sourceGenerationId: generationA, now: clock.now, timers: clock.timers,
    request: async (path) => {
      calls.push(path);
      if (path.endsWith("/begin")) return ready(nonceA, clock);
      if (path.endsWith("/publish")) return await new Promise((resolve) => { resolvePublish = resolve; });
      return { data: { status: "ended" } };
    } });
  publisher.frame(); clock.advance(0); await flush();
  assert(calls.some((path) => path.endsWith("/publish")));
  publisher.stop();
  resolvePublish({ data: { status: "stored" } }); await flush();
  assert.equal(calls.filter((path) => path.endsWith("/publish")).length, 1);
  assert.equal(calls.filter((path) => path.endsWith("/end")).length, 1);
});

test("pending begin, publish, and end requests do not schedule a zero-delay spin", async () => {
  const clock = fakeClock();
  const calls = [];
  let resolveBegin, resolvePublish, resolveEnd;
  let activeRequests = 0;
  let maxRequests = 0;
  const publisher = createMdtActivityPublisher({ sourcePath: "/source", captureEpoch: 11,
    sourceGenerationId: generationA, now: clock.now, timers: clock.timers,
    request: async (path) => {
      calls.push(path);
      activeRequests += 1;
      maxRequests = Math.max(maxRequests, activeRequests);
      try {
        if (path.endsWith("/begin")) return await new Promise((resolve) => { resolveBegin = resolve; });
        if (path.endsWith("/publish") && calls.filter((item) => item.endsWith("/publish")).length === 1) {
          return await new Promise((resolve) => { resolvePublish = resolve; });
        }
        if (path.endsWith("/end")) return await new Promise((resolve) => { resolveEnd = resolve; });
        return { data: { status: "stored" } };
      } finally { activeRequests -= 1; }
    } });

  publisher.frame(); clock.advance(0); await flush();
  for (let index = 0; index < 5; index += 1) {
    publisher.frame(); clock.advance(0); await flush();
    assert.equal(calls.length, 1, "pending begin is not retried in a timer loop");
    assert(clock.pendingDelays().every((delay) => delay > 0), "pending requests never queue zero-delay retries");
  }
  resolveBegin(ready(nonceA, clock)); await flush();
  assert(calls.some((path) => path.endsWith("/publish")));
  clock.advance(300); publisher.frame();
  clock.advance(300); publisher.frame();
  resolvePublish({ data: { status: "stored" } }); await flush();
  clock.advance(300); await flush();
  assert.equal(calls.filter((path) => path.endsWith("/publish")).length, 2);
  clock.advance(900); await flush();
  assert(calls.some((path) => path.endsWith("/end")), "stale frames queue one bounded end request");
  for (let index = 0; index < 5; index += 1) {
    publisher.frame(); clock.advance(0); await flush();
    assert.equal(calls.filter((path) => path.endsWith("/end")).length, 1);
    assert(clock.pendingDelays().every((delay) => delay > 0), "frames resuming during end do not spin");
  }
  clock.advance(900); await flush();
  assert.equal(calls.filter((path) => path.endsWith("/end")).length, 1);
  assert.equal(maxRequests, 1, "publisher never overlaps begin, publish, or end");
  resolveEnd({ data: { status: "ended" } });
  publisher.stop(); await flush();
});

test("publish failure backoff stays positive while frames continue", async () => {
  const clock = fakeClock();
  let begins = 0;
  let publishes = 0;
  const publisher = createMdtActivityPublisher({ sourcePath: "/source", captureEpoch: 12,
    sourceGenerationId: generationA, now: clock.now, timers: clock.timers,
    request: async (path) => {
      if (path.endsWith("/begin")) return ready(++begins === 1 ? nonceA : nonceB, clock);
      if (path.endsWith("/publish")) return { data: { status: ++publishes === 1 ? "unavailable" : "stored" } };
      return { data: { status: "ended" } };
    } });
  publisher.frame(); clock.advance(0); await flush();
  assert.equal(publishes, 1);
  for (let index = 0; index < 9; index += 1) {
    clock.advance(100); publisher.frame(); await flush();
    assert.equal(begins, 1, "failure backoff prevents repeated begin attempts");
    assert(clock.pendingDelays().every((delay) => delay > 0), "backoff never schedules an immediate retry loop");
  }
  clock.advance(100); publisher.frame(); await flush();
  assert.equal(begins, 2, "publisher retries after the bounded backoff");
  assert.equal(publishes, 2);
  publisher.stop(); await flush();
});

test("overlapping microphone sources keep independent nonces and generations", async () => {
  const clock = fakeClock();
  const sent = [];
  const publishers = [
    createMdtActivityPublisher({ sourcePath: "/source/one", captureEpoch: 8, sourceGenerationId: generationA,
      now: clock.now, timers: clock.timers, request: async (path, options) => {
        if (path.endsWith("/begin")) return ready(nonceA, clock);
        if (path.endsWith("/publish")) { sent.push({ path, body: JSON.parse(options.body) }); return { data: { status: "stored" } }; }
        return { data: { status: "ended" } };
      } }),
    createMdtActivityPublisher({ sourcePath: "/source/two", captureEpoch: 8, sourceGenerationId: generationB,
      now: clock.now, timers: clock.timers, request: async (path, options) => {
        if (path.endsWith("/begin")) return ready(nonceB, clock);
        if (path.endsWith("/publish")) { sent.push({ path, body: JSON.parse(options.body) }); return { data: { status: "stored" } }; }
        return { data: { status: "ended" } };
      } }),
  ];
  publishers.forEach((publisher) => publisher.frame());
  clock.advance(0); await flush();
  assert.equal(sent.length, 2);
  assert.deepEqual(sent.map((item) => item.body.publisher_nonce).sort(), [nonceA, nonceB].sort());
  assert.deepEqual(sent.map((item) => item.body.source_generation_id).sort(), [generationA, generationB].sort());
  publishers.forEach((publisher) => publisher.stop());
  await flush();
});

test("poller subtracts request time from leases and expires rows locally", async () => {
  const clock = fakeClock();
  const views = [];
  let resolvePoll;
  const poller = createMdtActivityPoller({ path: "/meeting/speech-activity", now: clock.now, timers: clock.timers,
    request: async () => await new Promise((resolve) => { resolvePoll = resolve; }),
    onSources: (rows, meta) => views.push({ rows, meta }) });
  poller.start(); await flush();
  clock.advance(400);
  resolvePoll({ data: { enabled: true, capture_epoch: 6, capture_state: "recording", sources: [
    { source_id: sourceId, source_generation_id: generationA, source_label: "🎤".repeat(120),
      roster_names: ["🗣".repeat(120)], host_muted: false, participant_muted: false,
      status: "fresh", active: true, valid_for_ms: 1_000 },
  ] } });
  await flush();
  assert.equal(views.at(-1).rows[0].remainingMs, 600);
  clock.advance(599);
  assert.equal(views.at(-1).rows[0].active, true);
  clock.advance(1);
  assert.equal(views.at(-1).rows[0].active, null);
  assert.equal(views.at(-1).rows[0].status, "unavailable");
  poller.stop();
});

test("poll failure cancels leases from the previous projection", async () => {
  const clock = fakeClock();
  const views = [];
  let calls = 0;
  const poller = createMdtActivityPoller({ path: "/meeting/speech-activity", intervalMs: 100,
    now: clock.now, timers: clock.timers,
    request: async () => {
      calls += 1;
      if (calls > 1) throw new Error("transient failure");
      return { data: { enabled: true, capture_epoch: 1, capture_state: "recording", sources: [
        { source_id: sourceId, source_generation_id: generationA, source_label: "Host microphone", roster_names: [],
          host_muted: false, participant_muted: false, status: "fresh", active: true, valid_for_ms: 2_000 },
      ] } };
    }, onSources: (rows) => views.push(rows) });
  poller.start(); await flush();
  assert.equal(views.at(-1).length, 1);
  clock.advance(100); await flush();
  assert.equal(views.at(-1).length, 0, "request failure clears displayed activity");
  const viewCountAfterError = views.length;
  clock.advance(1_900); await flush();
  assert.equal(views.length, viewCountAfterError, "the previous lease cannot re-render after an error");
  poller.stop();
});

test("disabled data and stale poll responses clear without restoring indicators", async () => {
  const clock = fakeClock();
  const views = [];
  let disabledRequests = 0;
  const disabled = createMdtActivityPoller({ path: "/meeting/speech-activity", now: clock.now, timers: clock.timers,
    request: async () => { disabledRequests += 1; return { data: { enabled: false, capture_epoch: 1, capture_state: "recording", sources: [] } }; },
    onSources: (rows, meta) => views.push({ rows, meta }) });
  disabled.start(); await flush();
  assert.equal(views[0].rows.length, 0);
  assert.equal(views[0].meta.enabled, false);
  assert.equal(disabledRequests, 1);
  clock.advance(1_250); await flush();
  assert.equal(disabledRequests, 1, "disabled deployments use a slow retry instead of normal room polling cadence");
  clock.advance(8_750); await flush();
  assert.equal(disabledRequests, 2);
  disabled.stop();

  let resolvePoll;
  const staleViews = [];
  const stale = createMdtActivityPoller({ path: "/meeting/speech-activity", expectedCaptureEpoch: 1, now: clock.now, timers: clock.timers,
    request: async () => await new Promise((resolve) => { resolvePoll = resolve; }),
    onSources: (rows) => staleViews.push(rows) });
  stale.start(); await flush();
  stale.stop();
  const afterStop = staleViews.length;
  resolvePoll({ data: { enabled: true, capture_epoch: 2, capture_state: "recording", sources: [
    { source_id: sourceId, source_generation_id: generationA, source_label: "Host microphone", roster_names: [],
      host_muted: false, participant_muted: false, status: "fresh", active: true, valid_for_ms: 2_000 },
  ] } });
  await flush();
  assert.equal(staleViews.length, afterStop, "page/room teardown fences late poll responses");
});
