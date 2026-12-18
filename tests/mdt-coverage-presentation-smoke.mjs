import assert from "node:assert/strict";
import test from "node:test";
import { mdtCoverageIdentity, renderMdtCoverage } from "../app/static/js/mdt-coverage-presentation.js";
import { createMdtHostDraftReview } from "../app/static/js/mdt-host-drafts.js";

class Node {
  constructor(tag = "div") { this.tagName = tag.toUpperCase(); this.children = []; this.textContent = ""; this.attributes = {}; }
  append(node) { this.children.push(node); }
  addEventListener(name, handler) { this.listeners ||= new Map(); const list = this.listeners.get(name) || []; list.push(handler); this.listeners.set(name, list); }
  fire(name) { for (const handler of this.listeners?.get(name) || []) handler({ target: this }); }
  replaceChildren(...nodes) { this.children = [...nodes]; this.textContent = ""; }
  setAttribute(name, value) { this.attributes[name] = value; }
  allText() { return [this.textContent, ...this.children.map((child) => child.allText())].join(" "); }
}
globalThis.document = { createElement: (tag) => new Node(tag) };

test("coverage rendering separates known source gaps from unknown coverage and processing", () => {
  const output = new Node();
  renderMdtCoverage(output, {
    status_unknown: true,
    warnings: [
      { evidence_id: "gap-1", source_id: "mic-1", source_label: "Host <img>", kind: "recording_gap", confidence: "certain",
        interval_start: "2025-01-01T10:00:00Z", interval_end: "2025-01-01T10:01:00Z" },
      { evidence_id: "tail-1", source_id: "mic-2", source_label: "Shared mic", kind: "unconfirmed_tail", confidence: "unknown" },
    ],
    processing: [{ source_id: "mic-2", source_label: "Shared mic", pending_count: 2, failed_count: 1 }],
  });
  const text = output.allText();
  assert.match(text, /Host <img>: Recording gap/);
  assert.match(text, /Shared mic: Final audio was not confirmed \(timing uncertain\)/);
  assert.match(text, /coverage history is incomplete or unknown/);
  assert.match(text, /2 transcription items pending/);
  assert.match(text, /1 transcription item failed/);
  assert.doesNotMatch(text, /identified speaker|fully covered/i);
  assert.equal(output.children[0].children.length, 5);
});

function makeHostDraftReview(request) {
  const attrs = ["heading", "older", "versions", "status", "output", "copy", "warning", "source-changed",
    "assignment-changed", "contribution-deleted", "source-unknown", "coverage", "generation-warning",
    "attribution-warning", "copy-stale", "copy-caveat", "marker-status", "edit", "editor", "fields",
    "save", "cancel", "refresh", "close", "reviewed", "regenerate",
    "incomplete-regenerate", "incomplete-warning"];
  const nodes = Object.fromEntries(attrs.map((name) => [name, new Node(name === "versions" ? "select" : "div")]));
  const selectors = Object.fromEntries(attrs.map((name) => [`[data-draft-${name}]`, nodes[name]]));
  const panel = { hidden: true, querySelector: (selector) => selectors[selector] };
  const review = createMdtHostDraftReview({ panel, request, isCurrent: () => true, canEdit: () => false });
  return { nodes, review };
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

test("host draft refresh renders late coverage for the selected saved version", async () => {
  const draftId = "11111111-1111-4111-8111-111111111111";
  let gap = false;
  const request = async (path) => {
    if (path.endsWith("/drafts")) return { data: { items: [{ id: draftId, version: 1 }], next_cursor: null } };
    return { data: { id: draftId, content_revision: 1, sections: [], text: "Saved note", removed_participant_source: false,
      recording_coverage_status_unknown: false,
      recording_coverage_warnings: gap ? [{ evidence_id: "e1", source_id: "s1", source_label: "Host mic",
        kind: "recording_gap", confidence: "certain" }] : [],
      recording_coverage_warnings_truncated: false } };
  };
  const { nodes, review } = makeHostDraftReview(request);
  review.open({ id: "22222222-2222-4222-8222-222222222222", patient_name: "Patient" }, {
    transcript: "33333333-3333-4333-8333-333333333333", meeting: "44444444-4444-4444-8444-444444444444",
  });
  await tick(); await tick(); await tick();
  assert.match(nodes.coverage.allText(), /does not confirm full recording coverage/);
  const copiesBefore = nodes.copy.disabled;
  gap = true;
  await review.refresh();
  await tick();
  assert.match(nodes.coverage.allText(), /Host mic: Recording gap/);
  assert.equal(nodes.copy.disabled, copiesBefore, "coverage refresh does not disable the existing copy action");
  review.close();
});

test("host ignores a late draft coverage response after the panel closes", async () => {
  const draftId = "11111111-1111-4111-8111-111111111111";
  let finishDetail;
  const request = async (path) => {
    if (path.endsWith("/drafts")) return { data: { items: [{ id: draftId, version: 1 }], next_cursor: null } };
    return new Promise((resolve) => { finishDetail = resolve; });
  };
  const { nodes, review } = makeHostDraftReview(request);
  review.open({ id: "22222222-2222-4222-8222-222222222222", patient_name: "Patient" }, {
    transcript: "33333333-3333-4333-8333-333333333333", meeting: "44444444-4444-4444-8444-444444444444",
  });
  for (let i = 0; i < 5 && !finishDetail; i += 1) await tick();
  assert.equal(typeof finishDetail, "function");
  review.close();
  finishDetail({ data: { id: draftId, content_revision: 1, sections: [], text: "Note", removed_participant_source: false,
    recording_coverage_status_unknown: true, recording_coverage_warnings: [] } });
  await tick();
  assert.equal(nodes.coverage.children.length, 0, "closed draft view is not repopulated by a stale response");
});

test("empty and truncated coverage never claims complete recording", () => {
  const output = new Node();
  renderMdtCoverage(output, { status_unknown: false, warnings: [], warnings_truncated: true,
    processing: [], processing_truncated: true });
  const text = output.allText();
  assert.match(text, /does not confirm full recording coverage/);
  assert.match(text, /warnings are omitted/);
  assert.match(text, /processing statuses are omitted/);
});

test("guest draft coverage identity changes when late evidence becomes known", () => {
  const base = { recording_coverage_status_unknown: false, recording_coverage_warnings: [],
  };
  const original = mdtCoverageIdentity(base);
  assert.notEqual(mdtCoverageIdentity({ ...base, recording_coverage_warnings: [{ evidence_id: "late",
    source_id: "s1", kind: "recording_gap", confidence: "certain", interval_start: null, interval_end: null }] }), original);
  assert.notEqual(mdtCoverageIdentity({ ...base, recording_coverage_status_unknown: true }), original);
  const known = { ...base, recording_coverage_warnings: [{ evidence_id: "late", source_id: "s1",
    source_label: "Original microphone", kind: "recording_gap", confidence: "certain" }] };
  assert.notEqual(mdtCoverageIdentity({ ...known, recording_coverage_warnings: [
    { ...known.recording_coverage_warnings[0], source_label: "Renamed microphone" },
  ] }), mdtCoverageIdentity(known));
});

test("processing retains historical microphones and reports its own display limit", () => {
  const output = new Node();
  const processing = Array.from({ length: 65 }, (_, index) => ({ source_id: `mic-${index}`,
    source_label: `Microphone ${index + 1}`, pending_count: 1, failed_count: 0 }));
  renderMdtCoverage(output, { warnings: [], processing: processing.slice(0, 20), processing_truncated: false });
  assert.match(output.allText(), /Microphone 20: 1 transcription item pending/);
  assert.doesNotMatch(output.allText(), /processing statuses are omitted/);
  renderMdtCoverage(output, { warnings: [], processing, processing_truncated: false });
  assert.match(output.allText(), /Microphone 64: 1 transcription item pending/);
  assert.doesNotMatch(output.allText(), /Microphone 65: 1 transcription item pending/);
  assert.match(output.allText(), /processing statuses are omitted/);
});
