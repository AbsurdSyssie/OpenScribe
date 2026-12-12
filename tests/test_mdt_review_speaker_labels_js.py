import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the transcript review UI contract")
def test_mounted_review_scopes_labels_and_preserves_unicode_selection(tmp_path):
    source = Path(__file__).parents[1]
    script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeNode {
  constructor(tag = '') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentElement = null;
    this.dataset = {};
    this.attributes = {};
    this.listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.textContent = '';
  }
  get firstElementChild() { return this.children.find((child) => child instanceof FakeElement) || null; }
  get nextSibling() {
    if (!this.parentElement) return null;
    const index = this.parentElement.children.indexOf(this);
    return this.parentElement.children[index + 1] || null;
  }
  get options() { return this.children.filter((child) => child.tagName === 'OPTION'); }
  append(...items) { for (const item of items) this._append(item); }
  appendChild(item) { this._append(item); return item; }
  _append(item) {
    if (typeof item === 'string') { this.textContent += item; return; }
    if (item.parentElement) item.remove();
    item.parentElement = this;
    this.children.push(item);
  }
  replaceChildren(...items) {
    for (const child of this.children) child.parentElement = null;
    this.children = [];
    this.textContent = '';
    this.append(...items);
  }
  insertBefore(item, before) {
    if (!before) { this.append(item); return item; }
    if (item.parentElement) item.remove();
    const index = this.children.indexOf(before);
    item.parentElement = this;
    this.children.splice(index < 0 ? this.children.length : index, 0, item);
    return item;
  }
  remove() {
    if (this.parentElement) {
      this.parentElement.children = this.parentElement.children.filter((child) => child !== this);
      this.parentElement = null;
    }
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  addEventListener(name, callback) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push(callback);
  }
  removeEventListener(name, callback) {
    this.listeners.set(name, (this.listeners.get(name) || []).filter((item) => item !== callback));
  }
  click() { for (const callback of this.listeners.get('click') || []) callback({ target: this }); }
  querySelector(selector) {
    const target = selector.match(/\[data-([\w-]+)\]/)?.[1];
    if (!target) return null;
    const key = target.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    const visit = (node) => {
      for (const child of node.children) {
        if (Object.prototype.hasOwnProperty.call(child.dataset, key)) return child;
        const found = visit(child);
        if (found) return found;
      }
      return null;
    };
    return visit(this);
  }
}
class FakeElement extends FakeNode {}
class FakeText extends FakeNode {
  constructor(value) { super(); this.nodeValue = value; this.textContent = value; }
}

const selectors = [
  'review-open', 'review-panel', 'review-close', 'review-close-part', 'review-status',
  'review-parts', 'review-parts-empty', 'review-more', 'review-detail', 'review-placeholder',
  'review-part-heading', 'review-part-meta', 'review-selection', 'review-text', 'review-whole',
  'review-assignment', 'review-patient', 'review-assign', 'review-needs', 'review-exclude', 'review-ranges',
];
const nodes = Object.fromEntries(selectors.map((name) => [name, new FakeElement(name)]));
const lookup = {
  reviewOpen: nodes['review-open'], reviewPanel: nodes['review-panel'], reviewClose: nodes['review-close'],
  reviewClosePart: nodes['review-close-part'], reviewStatus: nodes['review-status'], reviewParts: nodes['review-parts'],
  reviewPartsEmpty: nodes['review-parts-empty'], reviewMore: nodes['review-more'], reviewDetail: nodes['review-detail'],
  reviewPlaceholder: nodes['review-placeholder'], reviewPartHeading: nodes['review-part-heading'],
  reviewPartMeta: nodes['review-part-meta'], reviewSelection: nodes['review-selection'], reviewText: nodes['review-text'],
  reviewWhole: nodes['review-whole'], reviewAssignment: nodes['review-assignment'], reviewPatient: nodes['review-patient'],
  reviewAssign: nodes['review-assign'], reviewNeeds: nodes['review-needs'], reviewExclude: nodes['review-exclude'],
  reviewRanges: nodes['review-ranges'],
};
const container = new FakeElement('main');
for (const [name, node] of Object.entries(nodes)) container[name] = node;
container.querySelector = (selector) => {
  const direct = selector.match(/\[data-([\w-]+)\]/)?.[1];
  if (direct === 'review-turns') return FakeNode.prototype.querySelector.call(container, selector);
  const key = direct?.replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
  return key ? lookup[key] || null : null;
};
const detailTextWrapper = new FakeElement('div');
detailTextWrapper.append(nodes['review-text']);
nodes['review-detail'].append(detailTextWrapper);
const placeholderMessage = new FakeElement('p');
nodes['review-placeholder'].append(placeholderMessage);

let selectedRange = null;
const selection = {
  rangeCount: 0, anchorNode: null, focusNode: null,
  removeAllRanges() { selectedRange = null; this.rangeCount = 0; },
  addRange(range) { selectedRange = range; this.rangeCount = 1; this.anchorNode = range.startContainer; this.focusNode = range.endContainer; },
  getRangeAt() { return selectedRange; },
};
const document = {
  createElement: (tag) => new FakeElement(tag),
  createTextNode: (text) => new FakeText(text),
  createRange: () => ({
    setStart(node, offset) { this.startContainer = node; this.startOffset = offset; },
    setEnd(node, offset) { this.endContainer = node; this.endOffset = offset; this.collapsed = this.startOffset === offset; },
  }),
  addEventListener() {}, removeEventListener() {},
};
const window = {
  getSelection: () => selection,
  addEventListener() {}, removeEventListener() {},
};
const source = fs.readFileSync(process.argv[1], 'utf8');
vm.runInNewContext(source, {
  window, document, Element: FakeElement, AbortController, URLSearchParams, Date,
  Number, String, Array, Set, Map, Object, TypeError, Error, Math, JSON,
});

const sourceId = '11111111-1111-4111-8111-111111111111';
const parts = [
  { result_id: 'part-a', source_id: sourceId, capture_epoch: 1, sequence_no: 1, available_at: '2026-01-01T00:00:00Z' },
  { result_id: 'part-b', source_id: sourceId, capture_epoch: 1, sequence_no: 2, available_at: '2026-01-01T00:00:01Z' },
];
const detail = (id, receiptId, speaker) => ({
  result_id: id, revision: 0, text: '🩺 café',
  ranges: [{ start: 0, end: 6, status: 'needs_assignment', patient_id: null }],
  turn_ranges: [{ start: 0, end: 1 }, { start: 2, end: 6 }],
  speaker_scope: { kind: 'receipt', source_id: sourceId, receipt_id: receiptId, capture_epoch: 1 },
  speaker_turns: [{ start: 0, end: 1, speaker_id: speaker }, { start: 2, end: 6, speaker_id: null }],
});
let releasePartB;
let stalePartB = false;
let corruptPartB = '';
const request = async (url) => {
  if (url.includes('?')) return { data: { items: parts, next_cursor: null } };
  const id = decodeURIComponent(url.split('/').at(-1));
  if (id === 'part-b' && stalePartB) return await new Promise((resolve) => { releasePartB = resolve; });
  if (id === 'part-a') return { data: detail('part-a', '22222222-2222-4222-8222-222222222222', '0') };
  const response = detail('part-b', '33333333-3333-4333-8333-333333333333', '9');
  if (corruptPartB === 'scope') response.speaker_scope.receipt_id = 'bad-receipt';
  if (corruptPartB === 'epoch') response.speaker_scope.capture_epoch = 2;
  if (corruptPartB === 'offset') response.speaker_turns[0].end = 2;
  if (corruptPartB === 'surrogate') response.speaker_turns[0].speaker_id = '\ud800';
  if (corruptPartB === 'c1') response.speaker_turns[0].speaker_id = '\u0085';
  if (corruptPartB === 'bidi') response.speaker_turns[0].speaker_id = '\u202e';
  if (corruptPartB === 'bom') response.speaker_turns[0].speaker_id = '0\ufeff1';
  if (corruptPartB === 'label64') response.speaker_turns[0].speaker_id = '🗣'.repeat(64);
  if (corruptPartB === 'label65') response.speaker_turns[0].speaker_id = '🗣'.repeat(65);
  return { data: response };
};
window.mountMdtTranscriptReview(container, {
  transcriptId: 'transcript-a', meetingId: 'meeting-a', request,
  getControllerEpoch: () => 1, getCaptureState: () => 'paused', getAgendaRows: () => [],
});
const tick = async () => { await Promise.resolve(); await new Promise((resolve) => setImmediate(resolve)); };
nodes['review-open'].click();
await tick();
assert.equal(nodes['review-parts'].children.length, 2);
nodes['review-parts'].children[0].children[0].click();
await tick();

const turnGroup = () => nodes['review-detail'].children.find((child) => child.dataset.reviewTurns !== undefined);
const turnButtons = () => turnGroup().children.filter((child) => child.tagName === 'BUTTON');
assert.equal(nodes['review-text'].children.length, 1, 'transcript text stays in one canonical text node');
assert.equal(nodes['review-text'].children[0].nodeValue, '🩺 café');
assert.equal(turnButtons()[0].textContent, 'Turn 1 · characters 1–1 · Speaker 0');
assert.match(turnGroup().children[1].textContent, /limited to this audio part/);
turnButtons()[0].click();
assert.equal(selectedRange.startContainer, nodes['review-text'].children[0]);
assert.equal(selectedRange.startOffset, 0);
assert.equal(selectedRange.endOffset, 2, 'the selected emoji spans its two UTF-16 code units');
assert.match(nodes['review-selection'].textContent, /characters 1–1/);

// A new receipt in the same source replaces the displayed label, and a late
// response from a previously selected receipt must not restore its label.
stalePartB = true;
nodes['review-parts'].children[1].children[0].click();
await tick();
assert.equal(nodes['review-text'].children.length, 0, 'switching parts clears the prior canonical text');
nodes['review-parts'].children[0].children[0].click();
await tick();
releasePartB({ data: detail('part-b', '33333333-3333-4333-8333-333333333333', '9') });
await tick();
assert.equal(turnButtons()[0].textContent, 'Turn 1 · characters 1–1 · Speaker 0');

// Valid source scope alone is insufficient: invalid receipt or offsets omit
// all labels while the ordinary review and selection buttons still work.
stalePartB = false;
nodes['review-parts'].children[1].children[0].click();
await tick();
assert.equal(turnButtons()[0].textContent, 'Turn 1 · characters 1–1 · Speaker 9');
for (const corruption of ['scope', 'epoch', 'offset', 'surrogate', 'c1', 'bidi', 'bom', 'label65']) {
  nodes['review-parts'].children[0].children[0].click();
  await tick();
  corruptPartB = corruption;
  nodes['review-parts'].children[1].children[0].click();
  await tick();
  assert.equal(turnButtons()[0].textContent, 'Turn 1 · characters 1–1', `${corruption} metadata falls back to ordinary review`);
  assert.equal(nodes['review-text'].children.length, 1);
  turnButtons()[0].click();
  assert.equal(selectedRange.startOffset, 0);
  assert.equal(selectedRange.endOffset, 2);
}
nodes['review-parts'].children[0].children[0].click();
await tick();
corruptPartB = 'label64';
nodes['review-parts'].children[1].children[0].click();
await tick();
assert.equal(turnButtons()[0].textContent, `Turn 1 · characters 1–1 · Speaker ${'🗣'.repeat(64)}`);
nodes['review-close-part'].click();
assert.equal(nodes['review-text'].children.length, 0);
"""
    result = subprocess.run(
        [shutil.which("node"), "--input-type=module", "-e", script,
         str(source / "app/static/js/mdt-review.js")],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
