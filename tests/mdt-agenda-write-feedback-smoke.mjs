import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeNode {
  constructor() {
    this.children = []; this.dataset = {}; this.listeners = new Map(); this.value = '';
    this.textContent = ''; this.disabled = false; this.hidden = false; this.focusCount = 0;
    this.classList = { toggle() {} };
  }
  addEventListener(name, callback) { this.listeners.set(name, [...(this.listeners.get(name) || []), callback]); }
  removeEventListener() {}
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.children.push(node); return node; }
  querySelectorAll() { return []; }
  querySelector() { return null; }
  setAttribute() {}
  focus() { this.focusCount++; }
  remove() {}
  get isConnected() { return true; }
}

const source = fs.readFileSync(new URL('../app/static/js/mdt-host.js', import.meta.url), 'utf8');
const ids = new Set([...source.matchAll(/\$\("([a-z0-9-]+)"\)/g)].map((match) => match[1]));
const nodes = new Map([...ids].map((id) => [id, new FakeNode()]));
const root = new FakeNode(); root.dataset = { transcriptId: '11111111-1111-4111-8111-111111111111', meetingId: '22222222-2222-4222-8222-222222222222' };
nodes.set('mdt-host-app', root);
const document = {
  getElementById: (id) => nodes.get(id) || null,
  createElement: () => new FakeNode(),
  addEventListener() {}, removeEventListener() {},
  querySelectorAll: () => [],
};
const window = { addEventListener() {}, removeEventListener() {}, setInterval: () => 1, clearInterval() {}, location: { pathname: '/mdt' } };
const fetch = async () => window.__nextResponse;
const injected = source
  .replace('  void bootPage();\n})();', `
  window.__agendaTest = {
    request,
    async addPatient() {
      transcriptId = root.dataset.transcriptId;
      meetingId = root.dataset.meetingId;
      detailReady = true;
      captureState = "paused";
      selection = { selection_known: true, selected_patient_id: null };
      nodes.state.dataset.open = "true";
      $("patient-name").value = "Synthetic patient";
      $("nhs-number").value = "9990000017";
      await addPatient();
    },
    setResponse(response) { window.__nextResponse = response; },
  };
})();`);
assert.notEqual(injected, source, 'host test seam is installed');
vm.runInNewContext(injected, {
  window, document, fetch, Headers, FormData, AbortController, URL, URLSearchParams,
  Date, Number, String, Array, Set, Map, Object, TypeError, Error, Math, JSON,
  console, setTimeout, clearTimeout, setInterval, clearInterval,
});

const api = window.__agendaTest;
const makeResponse = (status, code, message) => ({
  status, ok: false, json: async () => ({ error: { code, message } }),
});

for (const [serverMessage, expected] of [
  ['NHS number must contain ten digits', 'Enter a 10-digit NHS number or leave the field blank.'],
  ['NHS number check digit is invalid', 'Check the NHS number. The check digit is invalid.'],
]) {
  const previousFocusCount = nodes.get('nhs-number').focusCount;
  api.setResponse(makeResponse(422, 'validation_error', serverMessage));
  await api.addPatient();
  assert.equal(nodes.get('host-status').textContent, expected);
  assert.equal(nodes.get('nhs-number').focusCount, previousFocusCount + 1, 'NHS input receives focus');
  assert.equal(nodes.get('patient-name').value, 'Synthetic patient', 'name input is retained');
  assert.equal(nodes.get('nhs-number').value, '9990000017', 'identifier input is retained');
  assert.equal(nodes.get('host-status').textContent.includes('9990000017'), false, 'patient input is never echoed');
}

api.setResponse(makeResponse(422, 'validation_error', 'patient input leaked by server'));
await api.addPatient();
assert.equal(nodes.get('host-status').textContent, 'Check the patient details and try again. Only the name is required.');
assert.equal(nodes.get('host-status').textContent.includes('leaked'), false, 'unknown server text is not rendered');

api.setResponse(makeResponse(409, 'mdt_patient_scope_conflict', 'synthetic scope detail'));
await api.addPatient();
assert.equal(nodes.get('host-status').textContent, 'Pause recording or select No patient before changing the agenda.');
assert.equal(nodes.get('host-status').textContent.includes('synthetic'), false);

api.setResponse(makeResponse(422, 'validation_error', 'NHS number check digit is invalid'));
await assert.rejects(api.request('/synthetic', { agendaWrite: false }), /This action could not be completed/);
await assert.rejects(api.request('/synthetic', { method: 'PATCH', agendaWrite: true }), (error) => {
  assert.equal(error.message, 'Check the NHS number. The check digit is invalid.');
  assert.equal(error.field, 'nhs_number');
  assert.equal(error.message.includes('9990000017'), false);
  return true;
});

api.setResponse(makeResponse(422, 'business_rule_violation', 'No active STT selection for team and purpose'));
await assert.rejects(api.request('/synthetic-source/audio-parts', { method: 'POST', captureWrite: true }), (error) => {
  assert.equal(error.message, 'No speech-to-text provider is selected for this team. Configure one before recording.');
  assert.equal(error.captureSetup, true);
  assert.equal(error.message.includes('team and purpose'), false);
  return true;
});

for (const code of ['stt_config_secret_missing', 'mdt_diarization_unavailable']) {
  api.setResponse(makeResponse(409, code, 'synthetic sensitive server details'));
  await assert.rejects(api.request('/synthetic-source/audio-parts', { method: 'POST', captureWrite: true }), (error) => {
    assert.equal(error.captureSetup, true);
    assert(error.message.length > 0);
    assert.equal(error.message.includes('synthetic'), false);
    assert.equal(error.message.includes(code), false);
    return true;
  });
}

api.setResponse(makeResponse(422, 'business_rule_violation', 'unrelated validation reason'));
await assert.rejects(api.request('/synthetic-source/audio-parts', { method: 'POST', captureWrite: true }), (error) => {
  assert.equal(error.captureSetup, undefined, 'unrecognized 422 is not turned into speech provider guidance');
  assert.match(error.message, /This action could not be completed/);
  return true;
});

console.log('MDT agenda write feedback smoke checks passed');
