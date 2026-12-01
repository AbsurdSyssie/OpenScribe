import test from "node:test";
import assert from "node:assert/strict";
import worker, { expectedBackDay, isPageNavigation, isOfflineTime, parseClock } from "./index.mjs";

const at = (iso) => new Date(iso);
const start = parseClock("19:00");
const end = parseClock("07:00");

test("parses valid schedule clocks and rejects malformed values", () => {
  assert.equal(parseClock("19:00"), 1140);
  assert.equal(parseClock("07:00"), 420);
  for (const value of ["7:00", "24:00", "12:60", "noon"]) assert.equal(parseClock(value), null);
});

test("weekday gate follows London time and includes the overnight boundaries", () => {
  assert.equal(isOfflineTime(at("2026-11-24T18:59:00Z"), start, end), false); // Tue 18:59 GMT
  assert.equal(isOfflineTime(at("2026-11-24T19:00:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-25T06:59:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-25T07:00:00Z"), start, end), false);
  assert.equal(isOfflineTime(at("2026-07-20T17:59:00Z"), start, end), false); // Mon 18:59 BST
  assert.equal(isOfflineTime(at("2026-07-20T18:00:00Z"), start, end), true); // Mon 19:00 BST
});

test("weekend shutdown runs Friday evening through Monday 07:00 London time", () => {
  assert.equal(isOfflineTime(at("2026-11-27T18:59:00Z"), start, end), false); // Fri
  assert.equal(isOfflineTime(at("2026-11-27T19:00:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-28T12:00:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-29T12:00:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-30T06:59:00Z"), start, end), true);
  assert.equal(isOfflineTime(at("2026-11-30T07:00:00Z"), start, end), false);
});

test("reopening label is Monday on weekend and today during weekday early hours", () => {
  assert.equal(expectedBackDay(at("2026-11-27T20:00:00Z"), start, end), "Monday");
  assert.equal(expectedBackDay(at("2026-11-29T12:00:00Z"), start, end), "Monday");
  assert.equal(expectedBackDay(at("2026-11-24T06:00:00Z"), start, end), "today");
});

test("document navigations qualify across the site with service paths excluded", () => {
  const nav = new Request("https://openscribe.co.uk/", { headers: { accept: "text/html", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document" } });
  assert.equal(isPageNavigation(nav), true);
  assert.equal(isPageNavigation(new Request("https://openscribe.co.uk/admin/example?tab=members", { headers: nav.headers })), true);
  for (const path of ["/api/v1/example", "/static/site.css", "/health", "/.well-known/security.txt", "/cdn-cgi/example"]) {
    assert.equal(isPageNavigation(new Request("https://openscribe.co.uk" + path, { headers: nav.headers })), false);
  }
  assert.equal(isPageNavigation(new Request("https://openscribe.co.uk/", { headers: { accept: "text/html" } })), false);
  assert.equal(isPageNavigation(new Request("https://openscribe.co.uk/", { method: "POST", headers: nav.headers })), false);
});

test("homepage failures use schedule-aware copy and preserve HTTP status", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: at("2026-11-24T12:00:00Z") });
  const request = new Request("https://openscribe.co.uk/", {
    headers: { accept: "text/html", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document" },
  });
  let upstream = new Response("normal homepage");
  t.mock.method(globalThis, "fetch", async () => {
    if (!upstream) throw new Error("Synthetic origin connection failure");
    return upstream;
  });

  assert.equal(await worker.fetch(request), upstream);
  for (const status of [500, 502, 522]) {
    upstream = new Response("Synthetic upstream error", { status });
    const response = await worker.fetch(request);
    assert.equal(response.status, status);
    assert.match(response.headers.get("cache-control"), /no-store/);
    const html = await response.text();
    assert.match(html, /OpenScribe is temporarily unavailable/);
    assert.doesNotMatch(html, /Expected back|Synthetic upstream error/);
  }

  assert.equal(await worker.fetch(new Request("https://openscribe.co.uk/api")), upstream);
  upstream = null;
  const unavailable = await worker.fetch(request);
  assert.equal(unavailable.status, 502);
  assert.match(await unavailable.text(), /OpenScribe is temporarily unavailable/);

  t.mock.timers.setTime(at("2026-11-28T12:00:00Z").getTime());
  upstream = new Response("homepage still running");
  assert.equal(await worker.fetch(request), upstream);
  upstream = new Response("Synthetic upstream error", { status: 522 });
  const overnight = await worker.fetch(request);
  assert.equal(overnight.status, 522);
  const weekendHtml = await overnight.text();
  assert.match(weekendHtml, /OpenScribe is offline over the weekend/);
  assert.match(weekendHtml, /Monday at 7/);
  upstream = null;
  const disconnected = await worker.fetch(request);
  assert.equal(disconnected.status, 502);
  assert.match(await disconnected.text(), /Monday at 7/);

  t.mock.timers.setTime(at("2026-11-24T19:00:00Z").getTime());
  assert.match(await (await worker.fetch(request)).text(), /Around 7/);
});

test("scheduled deep links have a three-second origin deadline", async (t) => {
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: at("2026-11-25T19:00:00Z") });
  const headers = { accept: "text/html", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document" };
  const request = new Request("https://openscribe.co.uk/admin/example?tab=members", { headers });
  const healthy = new Response("normal homepage");
  let signal;

  t.mock.method(globalThis, "fetch", (_request, options) => {
    signal = options?.signal;
    return Promise.resolve(healthy);
  });
  assert.equal(await worker.fetch(request), healthy);
  const successfulSignal = signal;
  t.mock.timers.tick(3000);
  assert.equal(successfulSignal.aborted, false);

  await worker.fetch(new Request("https://openscribe.co.uk/api/v1/example", { headers }));
  assert.equal(signal, undefined);

  const slowFetch = t.mock.method(globalThis, "fetch", (_request, { signal }) =>
    new Promise((_resolve, reject) => {
      signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    }),
  );
  const pending = worker.fetch(request);
  const deadline = slowFetch.mock.calls[0].arguments[1].signal;
  t.mock.timers.tick(2999);
  assert.equal(deadline.aborted, false);
  t.mock.timers.tick(1);
  const response = await pending;
  assert.equal(response.status, 504);
  assert.match(await response.text(), /Around 7/);
});
