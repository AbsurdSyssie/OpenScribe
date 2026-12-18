import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeNode {
  constructor(tag = '') { this.tagName = tag.toUpperCase(); this.children = []; this.parentElement = null; this.dataset = {}; this.hidden = false; this.disabled = false; this.value = ''; this.textContent = ''; this.listeners = new Map(); }
  get firstElementChild() { return this.children.find((node) => node instanceof FakeElement) || null; }
  get options() { return this.children.filter((node) => node.tagName === 'OPTION'); }
  get nextSibling() { return this.parentElement?.children[this.parentElement.children.indexOf(this) + 1] || null; }
  append(...nodes) { nodes.forEach((node) => this._append(node)); }
  appendChild(node) { this._append(node); return node; }
  _append(node) { if (typeof node === 'string') { this.textContent += node; return; } node.remove?.(); node.parentElement = this; this.children.push(node); }
  replaceChildren(...nodes) { this.children.forEach((node) => { node.parentElement = null; }); this.children = []; this.textContent = ''; this.append(...nodes); }
  insertBefore(node, before) { if (!before) return this.appendChild(node); node.remove?.(); const index = this.children.indexOf(before); node.parentElement = this; this.children.splice(index, 0, node); return node; }
  remove() { if (this.parentElement) { this.parentElement.children = this.parentElement.children.filter((item) => item !== this); this.parentElement = null; } }
  setAttribute() {}
  addEventListener(name, callback) { const listeners = this.listeners.get(name) || []; listeners.push(callback); this.listeners.set(name, listeners); }
  removeEventListener(name, callback) { this.listeners.set(name, (this.listeners.get(name) || []).filter((item) => item !== callback)); }
  click() { if (!this.disabled) for (const callback of this.listeners.get('click') || []) callback({ target: this }); }
  change() { if (!this.disabled) for (const callback of this.listeners.get('change') || []) callback({ target: this }); }
  focus() {}
  querySelector(selector) { const key = selector.match(/\[data-([\w-]+)\]/)?.[1]?.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); if (!key) return null; const visit = (node) => { for (const child of node.children) { if (Object.hasOwn(child.dataset, key)) return child; const found = visit(child); if (found) return found; } return null; }; return visit(this); }
  querySelectorAll(selector) { const key = selector.match(/\[data-([\w-]+)\]/)?.[1]?.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); const found = []; const visit = (node) => { for (const child of node.children) { if (Object.hasOwn(child.dataset, key)) found.push(child); visit(child); } }; visit(this); return found; }
}
class FakeElement extends FakeNode {}
class FakeText extends FakeNode { constructor(value) { super(); this.nodeValue = value; this.textContent = value; } }

const selectorNames = ['open','panel','close','close-part','status','parts','parts-empty','more','detail','placeholder','part-heading','part-meta','selection','text','whole','assignment','patient','assign','needs','exclude','ranges'];
const container = new FakeElement('main');
const nodes = Object.fromEntries(selectorNames.map((name) => [name, new FakeElement(name)]));
for (const [name, node] of Object.entries(nodes)) { node.dataset[`review${name.replace(/(^|-)([a-z])/g, (_, __, c) => c.toUpperCase())}`] = ''; container[name] = node; }
const lookup = Object.fromEntries(Object.entries(nodes).map(([name, node]) => [`review${name.replace(/(^|-)([a-z])/g, (_, __, c) => c.toUpperCase())}`, node]));
container.querySelector = (selector) => { const key = selector.match(/\[data-([\w-]+)\]/)?.[1]?.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); return lookup[key] || FakeNode.prototype.querySelector.call(container, selector); };
const wrapper = new FakeElement('div'); wrapper.append(nodes.text); nodes.detail.append(wrapper);
nodes.placeholder.append(new FakeElement('p'));
for (const [name, node] of Object.entries(nodes)) if (name !== 'text') container.append(node);
const document = { createElement: (tag) => new FakeElement(tag), createTextNode: (text) => new FakeText(text), createRange: () => ({ setStart() {}, setEnd() {} }), addEventListener() {}, removeEventListener() {} };
const selection = { removeAllRanges() {}, rangeCount: 0 };
const window = { getSelection: () => selection, addEventListener() {}, removeEventListener() {} };
vm.runInNewContext(fs.readFileSync(new URL('../app/static/js/mdt-review.js', import.meta.url), 'utf8'), { window, document, Element: FakeElement, AbortController, URLSearchParams, Date, Number, String, Array, Set, Map, Object, TypeError, Error, Math, JSON });

const sourceId = '11111111-1111-4111-8111-111111111111';
const receiptA = '22222222-2222-4222-8222-222222222222';
const receiptB = '33333333-3333-4333-8333-333333333333';
const rosterA = '44444444-4444-4444-8444-444444444444';
const rosterB = '55555555-5555-4555-8555-555555555555';
const resultA = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
const resultB = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
const legacy = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc';
const parts = [resultA, resultB, legacy].map((result_id, index) => ({ result_id, source_id: sourceId, capture_epoch: 1, sequence_no: index + 1, available_at: '2026-01-01T00:00:00Z' }));
const makeDetail = (resultId, receiptId, mode = 'valid') => {
  const turnRanges = [{ start: 0, end: 1 }, { start: 2, end: 6 }];
  const base = { result_id: resultId, revision: 6, text: '🩺 café', ranges: [{ start: 0, end: 6, status: 'needs_assignment', patient_id: null }], turn_ranges: turnRanges,
    speaker_scope: { kind: 'receipt', source_id: sourceId, receipt_id: receiptId, capture_epoch: 1 },
    speaker_turns: [{ start: 0, end: 1, speaker_id: '0' }, { start: 2, end: 6, speaker_id: null }] };
  if (mode === 'legacy') return base;
  base.attribution_revision = 4;
  base.attribution_scope = { kind: 'receipt', source_id: sourceId, receipt_id: mode === 'invalid-scope' ? receiptA : receiptId, capture_epoch: 1 };
  base.roster_choices = [
    { roster_entry_id: rosterA, display_name: 'Alex', role: null, name: 'Alex' },
    { roster_entry_id: rosterB, display_name: 'Dr. Bé', role: null, name: 'Dr. Bé' },
  ];
  base.speaker_mappings = [{ speaker_id: '0', roster_entry_id: rosterA }];
  base.speaker_turns = [
    { start: 0, end: 1, speaker_id: '0', effective_roster_entry_id: rosterA, effective_display_name: 'Alex', effective_role: null, effective_name: 'Alex', attribution_kind: 'mapping' },
    { start: 2, end: 6, speaker_id: null, effective_roster_entry_id: null, effective_display_name: null, effective_role: null, effective_name: null, attribution_kind: 'unassigned' },
  ];
  if (mode === 'empty-roster') {
    base.roster_choices = []; base.speaker_mappings = [];
    base.speaker_turns[0] = { ...base.speaker_turns[0], effective_roster_entry_id: null, effective_display_name: null,
      effective_role: null, effective_name: null, attribution_kind: 'unassigned' };
  }
  if (mode === 'invalid-choice') base.roster_choices[1].roster_entry_id = rosterA;
  if (mode === 'invalid-revision') base.attribution_revision = -1;
  if (mode === 'long-name-240' || mode === 'long-name-241') {
    const name = '🗣'.repeat(mode === 'long-name-240' ? 240 : 241);
    base.roster_choices[0].display_name = name;
    base.speaker_turns[0].effective_display_name = name;
  }
  return base;
};
let currentA = makeDetail(resultA, receiptA);
let roomGeneration = 9;
let detailModeB = 'invalid-scope';
let deferredMutation = null;
let malformedMutationResponse = null;
let deferredRosterPost = null;
const rosterPosts = [];
const mutations = [];
const request = async (url, options = {}) => {
  if (url.includes('?')) return { data: { items: parts, next_cursor: null } };
  if (options.method === 'POST') {
    const body = JSON.parse(options.body); rosterPosts.push({ url, body, headers: options.headers });
    if (deferredRosterPost) return await new Promise((resolve) => { deferredRosterPost.resolve = resolve; });
    currentA.roster_choices.push({ roster_entry_id: '66666666-6666-4666-8666-666666666666', display_name: body.display_name,
      role: null, name: body.display_name });
    return { data: { roster_entry_id: '66666666-6666-4666-8666-666666666666', display_name: body.display_name,
      role: null, name: body.display_name } };
  }
  if (options.method === 'PATCH') {
    const body = JSON.parse(options.body); mutations.push({ url, body, headers: options.headers });
    if (body.action === 'set_turn_override' && body.start === 0 && deferredMutation) return await new Promise((resolve) => { deferredMutation.resolve = resolve; });
    const response = JSON.parse(JSON.stringify(currentA));
    response.attribution_revision += 1;
    if (body.action === 'map_speaker') {
      response.speaker_mappings = [...response.speaker_mappings.filter((row) => row.speaker_id !== body.speaker_id), { speaker_id: body.speaker_id, roster_entry_id: body.roster_entry_id }];
      response.speaker_turns.forEach((turn) => { if (turn.speaker_id === body.speaker_id && turn.attribution_kind !== 'override') {
        turn.effective_roster_entry_id = body.roster_entry_id;
        turn.effective_display_name = body.roster_entry_id === rosterA ? 'Alex' : 'Dr. Bé';
        turn.effective_role = null; turn.effective_name = turn.effective_display_name; turn.attribution_kind = 'mapping';
      } });
    } else if (body.action === 'clear_speaker') {
      response.speaker_mappings = response.speaker_mappings.filter((row) => row.speaker_id !== body.speaker_id);
      response.speaker_turns.forEach((turn) => { if (turn.speaker_id === body.speaker_id && turn.attribution_kind === 'mapping') {
        turn.effective_roster_entry_id = null; turn.effective_display_name = null;
        turn.effective_role = null; turn.effective_name = null; turn.attribution_kind = 'unassigned';
      } });
    } else {
      const index = response.turn_ranges.findIndex((turn) => turn.start === body.start && turn.end === body.end);
      if (body.action === 'set_turn_override') {
        const name = body.roster_entry_id === rosterA ? 'Alex' : 'Dr. Bé';
        response.speaker_turns[index] = { ...response.speaker_turns[index], effective_roster_entry_id: body.roster_entry_id,
          effective_display_name: name, effective_role: null, effective_name: name, attribution_kind: 'override' };
      } else {
        const turn = response.speaker_turns[index];
        const mapped = response.speaker_mappings.find((row) => row.speaker_id === turn.speaker_id);
        const name = mapped ? (mapped.roster_entry_id === rosterA ? 'Alex' : 'Dr. Bé') : null;
        response.speaker_turns[index] = { ...turn, effective_roster_entry_id: mapped?.roster_entry_id || null,
          effective_display_name: name, effective_role: null, effective_name: name,
          attribution_kind: mapped ? 'mapping' : 'unassigned' };
      }
    }
    currentA = JSON.parse(JSON.stringify(response));
    const returned = JSON.parse(JSON.stringify(response));
    if (malformedMutationResponse === 'receipt') returned.attribution_scope.receipt_id = receiptB;
    if (malformedMutationResponse === 'text') returned.text = 'changed text';
    malformedMutationResponse = null;
    return { data: returned };
  }
  const resultId = decodeURIComponent(url.split('/').at(-1));
  if (resultId === resultA) return { data: JSON.parse(JSON.stringify(currentA)) };
  if (resultId === resultB) return { data: makeDetail(resultB, receiptB, detailModeB) };
  return { data: makeDetail(legacy, '66666666-6666-4666-8666-666666666666', 'legacy') };
};
window.mountMdtTranscriptReview(container, { transcriptId: 'transcript', meetingId: 'meeting', request,
  getControllerEpoch: () => 3, getCaptureState: () => 'paused', getAgendaRows: () => [], getRoomGeneration: () => roomGeneration });
const tick = async () => { for (let i = 0; i < 3; i++) { await Promise.resolve(); await new Promise((resolve) => setImmediate(resolve)); } };
nodes.open.click(); await tick();
nodes.parts.children[0].children[0].click(); await tick();
const group = () => nodes.detail.children.find((node) => node.dataset.reviewTurns !== undefined);
const controls = () => group().querySelectorAll('[data-speaker-attribution-control]');
assert.equal(nodes.text.children.length, 1);
assert.equal(nodes.text.children[0].nodeValue, '🩺 café');
assert.match(group().children[2].textContent, /Speaker 0 · Alex \(mapped\)/);
assert.equal(controls().length, 3, 'one mapping plus one override selector per valid turn');
assert(controls().every((control) => !control.disabled), 'paused host with controller can edit attribution controls');

// Map a speaker, then override a labeled turn and an unlabeled turn.
controls()[0].value = rosterB; controls()[0].change(); await tick();
assert.equal(mutations.at(-1).body.action, 'map_speaker');
assert.equal(mutations.at(-1).body.speaker_id, '0');
assert.equal(mutations.at(-1).body.roster_entry_id, rosterB);
assert.equal(mutations.at(-1).body.expected_assignment_revision, 6);
assert.equal(mutations.at(-1).body.expected_attribution_revision, 4);
assert.match(group().children[2].textContent, /Speaker 0 · Dr\. Bé \(mapped\)/);
controls()[1].value = rosterA; controls()[1].change(); await tick();
assert.equal(mutations.at(-1).body.action, 'set_turn_override');
assert.deepEqual([mutations.at(-1).body.start, mutations.at(-1).body.end], [0, 1]);
assert.match(group().children[2].textContent, /Speaker 0 · Alex \(turn override\)/);
controls()[0].value = ''; controls()[0].change(); await tick();
assert.equal(mutations.at(-1).body.action, 'clear_speaker');
assert.match(group().children[2].textContent, /Speaker 0 · Alex \(turn override\)/, 'clearing mapping preserves the turn override');
controls()[1].value = ''; controls()[1].change(); await tick();
assert.equal(mutations.at(-1).body.action, 'clear_turn_override');
assert.match(group().children[2].textContent, /Speaker 0$/);
controls()[2].value = rosterB; controls()[2].change(); await tick();
assert.deepEqual([mutations.at(-1).body.start, mutations.at(-1).body.end], [2, 6]);
assert.match(group().children[3].textContent, /Unlabeled turn · Dr\. Bé \(turn override\)/);
assert.equal(nodes.text.children[0].nodeValue, '🩺 café', 'attribution never rewrites canonical text');

// Mutations cannot switch receipt scope or rewrite canonical text in their response.
malformedMutationResponse = 'receipt';
controls()[0].value = rosterA; controls()[0].change(); await tick();
assert.equal(nodes.text.children[0].nodeValue, '🩺 café');
assert.equal(nodes.status.textContent, 'Saved speech loaded. Assignment changes require host control.');
malformedMutationResponse = 'text';
controls()[0].value = rosterB; controls()[0].change(); await tick();
assert.equal(nodes.text.children[0].nodeValue, '🩺 café', 'malformed response text is discarded before rendering');

// Invalid attribution scope hides all roster controls; legacy details retain anonymous labels.
nodes.parts.children[1].children[0].click(); await tick();
assert.equal(container.querySelectorAll('[data-review-turns]').length, 1, 'switching details removes stale turn groups');
assert.equal(controls().length, 0);
assert.match(group().children[2].textContent, /Speaker 0/);
detailModeB = 'invalid-choice';
nodes.parts.children[1].children[0].click(); await tick();
assert.equal(controls().length, 0, 'duplicate roster IDs invalidate attribution controls');
detailModeB = 'invalid-revision';
nodes.parts.children[1].children[0].click(); await tick();
assert.equal(controls().length, 0, 'invalid attribution revision fails closed');
detailModeB = 'long-name-240';
nodes.parts.children[1].children[0].click(); await tick();
assert.equal(controls().length, 3, 'a 240-codepoint roster name is accepted even when UTF-16 length is larger');
detailModeB = 'long-name-241';
nodes.parts.children[1].children[0].click(); await tick();
assert.equal(controls().length, 0, 'roster names above 240 codepoints fail closed');
nodes.parts.children[2].children[0].click(); await tick();
assert.equal(controls().length, 0);
assert.match(group().children[2].textContent, /Speaker 0/);

// The host can append a manually named entry when the source roster is empty.
currentA = makeDetail(resultA, receiptA, 'empty-roster');
nodes.parts.children[0].children[0].click(); await tick();
const addControls = () => group().querySelectorAll('[data-speaker-roster-add-control]');
assert.equal(controls().length, 1, 'empty roster preserves the map control with its empty choice');
assert.equal(addControls().length, 2, `empty roster still exposes manual attendee entry: ${nodes.status.textContent} / ${JSON.stringify(group().children.map((node) => node.textContent))}`);
let adds = addControls();
adds[0].value = '🗣'.repeat(121); adds[1].click(); await tick();
assert.equal(rosterPosts.length, 0, '121 Unicode code points are rejected locally');
adds[0].value = `  ${'🗣'.repeat(120)}  `;
const mutationCountBeforeRoster = mutations.length;
adds[1].click(); await tick();
assert.equal(rosterPosts.length, 1);
assert.equal(rosterPosts[0].url, `/api/v1/mdt/meetings/transcript/meeting/sources/${sourceId}/roster`);
assert.equal(rosterPosts[0].headers['X-MDT-Controller-Epoch'], '3');
assert.equal(rosterPosts[0].body.display_name, '🗣'.repeat(120));
assert.equal(Object.hasOwn(rosterPosts[0].body, 'waiting_entry_id'), false);
assert.equal(mutations.length, mutationCountBeforeRoster, 'adding a name never changes speaker attribution');
assert.equal(group().querySelectorAll('[data-speaker-attribution-control]').length, 3, 'new roster entry is available after detail refetch');
assert.equal(currentA.speaker_mappings.length, 0, 'roster entry is not selected or mapped automatically');
assert(addControls().every((control) => !control.disabled), 'roster controls are enabled after append and detail refetch');

// Busy and stale roster responses cannot perform follow-up work.
deferredRosterPost = {};
adds = addControls();
adds[0].value = 'Delayed name'; adds[1].click(); await tick();
assert(adds.every((control) => control.disabled), `roster controls disable while a POST is pending (${adds.map((control) => control.disabled)} / ${nodes.status.textContent})`);
assert(nodes.parts.children.every((item) => item.children[0].disabled), 'part navigation disables while a roster POST is pending');
const postCountWhileBusy = rosterPosts.length;
adds[1].click();
assert.equal(rosterPosts.length, postCountWhileBusy, 'disabled add button cannot issue another POST');
nodes['close-part'].click();
const statusBeforeStaleRoster = nodes.status.textContent;
deferredRosterPost.resolve({ data: { roster_entry_id: '77777777-7777-4777-8777-777777777777', display_name: 'Delayed name' } });
deferredRosterPost = null;
await tick();
assert.equal(nodes.status.textContent, statusBeforeStaleRoster, 'late roster response after close cannot change status');
assert.equal(nodes.text.children.length, 0, 'late roster response after close cannot reload closed detail');
assert(nodes.parts.children.every((item) => !item.children[0].disabled), 'part navigation re-enables after the closed-part POST settles');

// A late mapping response after switching receipts cannot overwrite the later part.
currentA = makeDetail(resultA, receiptA);
nodes.parts.children[0].children[0].click(); await tick();
deferredMutation = {};
const delayedOverride = group().children.find((node) => node.tagName === 'LABEL' && node.textContent.startsWith('Override attribution for turn 1'))?.children[0];
delayedOverride.value = rosterB; delayedOverride.change(); await tick();
nodes['close-part'].click();
const statusBeforeStaleMutation = nodes.status.textContent;
roomGeneration += 1;
detailModeB = 'valid';
assert.equal(typeof deferredMutation.resolve, 'function', `override request was not deferred; last action=${mutations.at(-1)?.body.action}`);
deferredMutation.resolve({ data: makeDetail(resultA, receiptA) }); await tick();
assert.equal(nodes.text.children.length, 0, 'late mutation cannot restore a closed part');
assert.equal(nodes['part-heading'].textContent, '');
assert.equal(nodes.status.textContent, statusBeforeStaleMutation, 'late mutation cannot overwrite status after room change');

console.log('MDT speaker attribution UI checks passed');
