import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeNode {
  constructor(tag = '') { this.tagName = tag.toUpperCase(); this.children = []; this.parentElement = null; this.dataset = {}; this.hidden = false; this.disabled = false; this.value = ''; this.textContent = ''; this.listeners = new Map(); this.attributes = {}; }
  get firstElementChild() { return this.children.find((node) => node instanceof FakeElement) || null; }
  get options() { return this.children.filter((node) => node.tagName === 'OPTION'); }
  get nextSibling() { return this.parentElement?.children[this.parentElement.children.indexOf(this) + 1] || null; }
  append(...nodes) { nodes.forEach((node) => this._append(node)); }
  appendChild(node) { this._append(node); return node; }
  _append(node) { if (typeof node === 'string') { this.textContent += node; return; } node.remove?.(); node.parentElement = this; this.children.push(node); }
  replaceChildren(...nodes) { this.children.forEach((node) => { node.parentElement = null; }); this.children = []; this.textContent = ''; this.append(...nodes); }
  insertBefore(node, before) { if (!before) return this.appendChild(node); node.remove?.(); const index = this.children.indexOf(before); node.parentElement = this; this.children.splice(index, 0, node); return node; }
  remove() { if (this.parentElement) { this.parentElement.children = this.parentElement.children.filter((item) => item !== this); this.parentElement = null; } }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, callback) { const callbacks = this.listeners.get(name) || []; callbacks.push(callback); this.listeners.set(name, callbacks); }
  removeEventListener(name, callback) { this.listeners.set(name, (this.listeners.get(name) || []).filter((item) => item !== callback)); }
  click() { if (!this.disabled) for (const callback of this.listeners.get('click') || []) callback({ target: this }); }
  focus() {}
  querySelector(selector) { const key = selector.match(/\[data-([\w-]+)\]/)?.[1]?.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); if (!key) return null; const visit = (node) => { for (const child of node.children) { if (Object.hasOwn(child.dataset, key)) return child; const found = visit(child); if (found) return found; } return null; }; return visit(this); }
}
class FakeElement extends FakeNode {}
class FakeText extends FakeNode { constructor(value) { super(); this.nodeValue = value; this.textContent = value; } }

const selectorNames = ['open','panel','close','close-part','status','parts','parts-empty','more','detail','placeholder','part-heading','part-meta','selection','text','whole','assignment','patient','assign','needs','exclude','ranges','delete-context','delete-context-title','delete-context-copy','delete-selection-count','delete-add','delete-remove','delete-cancel','delete-assert-exclusive','delete-review-shared','delete-selected','delete-confirm','delete-confirm-title','delete-confirm-copy','delete-audio-parts','delete-audio-warning','delete-confirm-button','delete-confirm-cancel'];
const container = new FakeElement('main');
const nodes = Object.fromEntries(selectorNames.map((name) => [name, new FakeElement(name)]));
for (const [name, node] of Object.entries(nodes)) { node.dataset[`review${name.replace(/(^|-)([a-z])/g, (_, __, c) => c.toUpperCase())}`] = ''; container[name] = node; }
const lookup = Object.fromEntries(Object.entries(nodes).map(([name, node]) => [`review${name.replace(/(^|-)([a-z])/g, (_, __, c) => c.toUpperCase())}`, node]));
container.querySelector = (selector) => { const key = selector.match(/\[data-([\w-]+)\]/)?.[1]?.replace(/-([a-z])/g, (_, c) => c.toUpperCase()); return lookup[key] || FakeNode.prototype.querySelector.call(container, selector); };
const wrapper = new FakeElement('div'); wrapper.append(nodes.text); nodes.detail.append(wrapper);
const placeholderText = new FakeElement('p'); nodes.placeholder.append(placeholderText);
let range = null;
const selection = { rangeCount: 0, anchorNode: null, focusNode: null, removeAllRanges() { range = null; this.rangeCount = 0; }, addRange(next) { range = next; this.rangeCount = 1; this.anchorNode = next.startContainer; this.focusNode = next.endContainer; }, getRangeAt() { return range; } };
const documentListeners = new Map();
const document = { createElement: (tag) => new FakeElement(tag), createTextNode: (text) => new FakeText(text), createRange: () => ({ setStart(node, offset) { this.startContainer = node; this.startOffset = offset; }, setEnd(node, offset) { this.endContainer = node; this.endOffset = offset; } }), addEventListener(name, callback) { documentListeners.set(name, callback); }, removeEventListener() {} };
const window = { crypto: { randomUUID: () => 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' }, getSelection: () => selection, addEventListener() {}, removeEventListener() {} };
vm.runInNewContext(fs.readFileSync(new URL('../app/static/js/mdt-review.js', import.meta.url), 'utf8'), { window, document, Element: FakeElement, AbortController, URLSearchParams, Date, Number, String, Array, Set, Map, Object, TypeError, Error, Math, JSON });

const sourceId = '11111111-1111-4111-8111-111111111111';
const participantId = '22222222-2222-4222-8222-222222222222';
const resultId = '33333333-3333-4333-8333-333333333333';
const part = { result_id: resultId, source_id: sourceId, capture_epoch: 1, sequence_no: 7, available_at: '2026-01-01T00:00:00Z' };
const detail = { result_id: resultId, revision: 4, text: '🩺 café', ranges: [{ start: 0, end: 6, status: 'needs_assignment', patient_id: null }] };
let room = 3;
let controllerEpoch = 2;
const posts = [];
let audioRetryAt = 1;
let audioSampleRate = 16000;
let deferParticipantFinish = false;
let releaseParticipantFinish;
let deletionCompleteCount = 0;
let reloadCount = 0;
const request = async (url, options = {}) => {
  if (options.method === 'POST') {
    const body = JSON.parse(options.body);
    posts.push(body);
    if (posts.length === audioRetryAt) {
      const error = new Error('Audio overlap'); error.code = 'mdt_deletion_audio_confirmation_required'; error.status = 409;
      error.details = { affected_audio_parts: [{ receipt_id: '44444444-4444-4444-8444-444444444444', source_id: sourceId, capture_epoch: 1, sequence_no: 7, sample_count: body.delete_exclusive_source ? 480000 : 16000, sample_rate: audioSampleRate }], additional_part_count: 2 };
      throw error;
    }
    return { data: { operation_id: '55555555-5555-4555-8555-555555555555', replayed: false, result_revisions: [{ result_id: resultId, revision: 5 }], warning_count: 1, cleanup_pending: false } };
  }
  if (url.includes('?')) { reloadCount++; assert.match(url, new RegExp(`source_id=${sourceId}`)); return { data: { items: [part], next_cursor: null } }; }
  return { data: detail };
};
const api = window.mountMdtTranscriptReview(container, { transcriptId: 'transcript', meetingId: 'meeting', request,
  getControllerEpoch: () => controllerEpoch, getCaptureState: () => 'paused', getRoomGeneration: () => room,
  onParticipantDeletionFinish: async () => { if (deferParticipantFinish) await new Promise((resolve) => { releaseParticipantFinish = resolve; }); },
  onDeletionComplete: async () => { deletionCompleteCount++; } });
const tick = async () => { for (let i = 0; i < 3; i++) { await Promise.resolve(); await new Promise((resolve) => setImmediate(resolve)); } };

// Unknown exclusivity requires explicit assertion or source-scoped review; Cancel has no side effect.
api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: false });
await tick();
assert.equal(nodes['delete-assert-exclusive'].hidden, false);
nodes['delete-cancel'].click(); await tick();
assert.equal(posts.length, 0);

api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: false }); await tick();
nodes['delete-review-shared'].click();
await tick();
assert.equal(nodes.parts.children.length, 1, 'source-filtered saved part is rendered');
for (let i = 0; i < 5 && nodes.parts.children[0].children[0].disabled; i++) await tick();
assert.equal(nodes.parts.children[0].children[0].disabled, false);
nodes.parts.children[0].children[0].click(); await tick();
assert.equal(nodes.detail.hidden, false, `detail loaded: ${nodes.status.textContent}`);
assert.equal(nodes.text.children[0].nodeValue, '🩺 café');
const textNode = nodes.text.children[0];
range = { startContainer: textNode, startOffset: 0, endContainer: textNode, endOffset: 2, collapsed: false };
selection.rangeCount = 1; selection.anchorNode = textNode; selection.focusNode = textNode;
documentListeners.get('selectionchange')();
assert.equal(nodes['delete-add'].disabled, false);
nodes['delete-add'].click();
nodes['delete-remove'].click();
const postCount = posts.length;
room += 1;
nodes['delete-confirm-button'].click(); await tick();
assert.equal(posts.length, postCount, 'stale room confirmation cannot submit');
room -= 1;
nodes['delete-confirm-cancel'].click();
nodes['delete-remove'].click();
assert.equal(nodes['delete-confirm'].hidden, false);

// Retry uses identical request id after rendering all validated whole audio parts and durations.
nodes['delete-confirm-button'].click(); await tick();
assert.match(nodes['delete-confirm-copy'].textContent, /2 additional/);
assert.match(nodes['delete-audio-parts'].children[0].textContent, /1\.0 seconds/);
nodes['delete-confirm-button'].click(); await tick();
assert.equal(posts.length, 2);
assert.equal(posts[0].request_id, posts[1].request_id);
assert.equal(posts[0].confirm_wider_audio, false);
assert.equal(posts[1].confirm_wider_audio, true);
assert.deepEqual(posts[1].selections[0].ranges, [{ start: 0, end: 1 }], 'codepoint offsets preserve the emoji as one character');
assert.equal(posts[1].remove_waiting_entry_id, participantId);
assert.equal(posts[1].delete_exclusive_source, false);

// Explicit “used only by this participant” requires a separate irreversible confirmation.
api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: false }); await tick();
nodes['delete-assert-exclusive'].click();
assert.equal(nodes['delete-confirm'].hidden, false);
assert.match(nodes['delete-confirm-copy'].textContent, /used only by this participant/);
audioRetryAt = posts.length + 1;
nodes['delete-confirm-button'].click(); await tick();
assert.match(nodes['delete-audio-parts'].children[0].textContent, /30\.0 seconds/);
assert.match(nodes['delete-confirm-copy'].textContent, /2 additional/);
nodes['delete-confirm-button'].click(); await tick();
assert.equal(posts.at(-1).delete_exclusive_source, true);
assert.equal(posts.at(-1).confirm_wider_audio, true);
assert.equal(posts.at(-1).request_id, posts.at(-2).request_id);

// Invalid audio metadata fails closed and requires reloading before another selection.
api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: true }); await tick();
for (let i = 0; i < 5 && nodes.parts.children[0]?.children[0]?.disabled; i++) await tick();
nodes.parts.children[0].children[0].click(); await tick();
nodes.whole.click(); nodes['delete-add'].click(); nodes['delete-remove'].click();
audioSampleRate = 48000;
audioRetryAt = posts.length + 1;
const beforeMalformedAudio = posts.length;
nodes['delete-confirm-button'].click(); await tick();
assert.equal(posts.length, beforeMalformedAudio + 1);
assert.equal(posts.at(-1).confirm_wider_audio, false, 'invalid sample rate does not enable wider-audio retry');
assert.equal(nodes['delete-confirm'].hidden, true);
assert.match(nodes.status.textContent, /Reload the transcript/);
audioSampleRate = 16000;
nodes['delete-cancel'].click(); await tick();

// Closing a part invalidates an open confirmation before it can submit.
api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: true }); await tick();
for (let i = 0; i < 5 && nodes.parts.children[0]?.children[0]?.disabled; i++) await tick();
nodes.parts.children[0].children[0].click(); await tick();
nodes.whole.click();
nodes['delete-add'].click();
nodes['delete-remove'].click();
assert.equal(nodes['delete-confirm'].hidden, false);
const beforeClosedPart = posts.length;
nodes['close-part'].click();
nodes['delete-confirm-button'].click(); await tick();
assert.equal(posts.length, beforeClosedPart, 'closing the transcript part invalidates its pending confirmation');

// A room change while participant reconciliation is pending suppresses completion callback and UI followup.
api.openForDeletion({ sourceId, participantId, displayName: 'Alex', exclusive: false, shared: false }); await tick();
nodes['delete-assert-exclusive'].click();
deferParticipantFinish = true;
const listCountBeforeCompletion = reloadCount;
const completionCountBefore = deletionCompleteCount;
nodes['delete-confirm-button'].click();
await tick();
assert.equal(typeof releaseParticipantFinish, 'function');
const statusBeforeRoomChange = nodes.status.textContent;
room += 1;
releaseParticipantFinish();
await tick();
assert.equal(reloadCount, listCountBeforeCompletion, 'stale completion does not reload a later room epoch');
assert.equal(deletionCompleteCount, completionCountBefore, 'completion callback is skipped after the room changes');
assert.equal(nodes.status.textContent, statusBeforeRoomChange, 'stale completion does not change the newer room status');

console.log('MDT deletion UI lifecycle checks passed');
