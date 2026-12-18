import assert from "node:assert/strict";
import test from "node:test";
import { createMdtHostDraftReview } from "../app/static/js/mdt-host-drafts.js";

class Node {
  constructor() { this.children = []; this.textContent = ""; this.hidden = false; this.disabled = false; this.value = ""; this.listeners = new Map(); }
  addEventListener(name, callback) {
    const callbacks = this.listeners.get(name) || [];
    callbacks.push(callback);
    this.listeners.set(name, callbacks);
  }
  click() { if (!this.disabled) for (const callback of this.listeners.get("click") || []) callback({ target: this }); }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = [...nodes]; this.textContent = ""; }
  setAttribute() {}
}

const attrs = [
  "heading", "older", "versions", "status", "output", "copy", "reviewed", "regenerate",
  "incomplete-regenerate", "incomplete-warning", "marker-status", "warning", "source-changed",
  "assignment-changed", "contribution-deleted", "source-unknown", "generation-warning",
  "attribution-warning", "copy-stale", "copy-caveat", "coverage", "edit", "editor", "fields",
  "save", "cancel", "refresh", "close",
];

function makeReview(request, confirms = true) {
  const nodes = Object.fromEntries(attrs.map((name) => [name, new Node()]));
  nodes["incomplete-warning"].textContent = "Transcription did not complete for this patient. A new draft can use assigned speech only and will carry an incomplete-source warning for clinician review.";
  const selectors = Object.fromEntries(attrs.map((name) => [`[data-draft-${name}]`, nodes[name]]));
  const panel = { hidden: true, querySelector: (selector) => selectors[selector] };
  globalThis.document = { createElement: () => new Node() };
  globalThis.window = { confirm: (message) => { globalThis.confirmation = message; return confirms; } };
  const review = createMdtHostDraftReview({
    panel, request, isCurrent: () => true, canEdit: () => false,
  });
  return { nodes, review };
}

const patientId = "22222222-2222-4222-8222-222222222222";
const draftId = "11111111-1111-4111-8111-111111111111";
const context = {
  transcript: "33333333-3333-4333-8333-333333333333",
  meeting: "44444444-4444-4444-8444-444444444444",
  closed: true,
};
const tick = async () => { for (let i = 0; i < 8; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)); };

test("closed incomplete generation requires server eligibility and explicit owner confirmation", async () => {
  const calls = [];
  const request = async (path, options = {}) => {
    calls.push({ path, options });
    if (path.endsWith("/drafts")) return { data: { items: [{ id: draftId, version: 1 }], next_cursor: null } };
    if (path.endsWith("/generations")) return { data: {
      meeting_id: context.meeting, patient_id: patientId,
      incomplete_generation_available: true, incomplete_switch_revision: 9,
    } };
    if (path.endsWith(`/${draftId}`)) return { data: {
      id: draftId, content_revision: 1, sections: [], text: "Saved draft",
      removed_participant_source: false, recording_coverage_status_unknown: false,
      recording_coverage_warnings: [], recording_coverage_warnings_truncated: false,
    } };
    if (path.endsWith("/closed-generate") && options.method === "POST") return { data: {
      meeting_id: context.meeting, patient_id: patientId, draft_id: "55555555-5555-4555-8555-555555555555",
      status: "queued",
    } };
    throw new Error("Unexpected request");
  };
  const { nodes, review } = makeReview(request);
  review.open({ id: patientId, patient_name: "Synthetic patient" }, context);
  await tick();
  assert.equal(nodes["incomplete-regenerate"].hidden, false);
  assert.equal(nodes["incomplete-regenerate"].disabled, false);
  assert.match(nodes["incomplete-warning"].textContent, /assigned speech only/);
  assert.equal(nodes.regenerate.disabled, true, "ordinary closed regeneration is gated while an incomplete hold exists");

  nodes["incomplete-regenerate"].click();
  await tick();
  assert.match(globalThis.confirmation, /assigned speech only/);
  assert.match(globalThis.confirmation, /guest access remains ended/);
  const call = calls.find(({ path, options }) => path.endsWith("/closed-generate") && options.method === "POST");
  assert.ok(call);
  assert.deepEqual(JSON.parse(call.options.body), {
    expected_switch_revision: 9, confirm_incomplete: true,
  });
  assert.equal(call.options.headers?.["X-MDT-Controller-Epoch"], undefined);
  assert.match(nodes.status.textContent, /warning for clinician review/);
  assert.equal(nodes["incomplete-regenerate"].hidden, true);
  review.close();
});

test("closed incomplete generation stays hidden without server eligibility", async () => {
  const request = async (path) => {
    if (path.endsWith("/drafts")) return { data: { items: [{ id: draftId, version: 1 }], next_cursor: null } };
    if (path.endsWith("/generations")) return { data: {
      meeting_id: context.meeting, patient_id: patientId,
      incomplete_generation_available: false, incomplete_switch_revision: null,
    } };
    return { data: {
      id: draftId, content_revision: 1, sections: [], text: "Saved draft",
      removed_participant_source: false, recording_coverage_status_unknown: false,
      recording_coverage_warnings: [], recording_coverage_warnings_truncated: false,
    } };
  };
  const { nodes, review } = makeReview(request);
  review.open({ id: patientId, patient_name: "Synthetic patient" }, context);
  await tick();
  assert.equal(nodes["incomplete-regenerate"].hidden, true);
  assert.equal(nodes.regenerate.disabled, false);
  review.close();
});
