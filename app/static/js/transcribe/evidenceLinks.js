import { csrfFetch } from '../csrf.js';

const ACTIVE = new Set(['queued', 'preparing', 'submitted']);
const ORDER = ['minute_1', 'minute_5', 'complete'];

export function dueEvidenceCheckpoint({ checkpoints = {}, elapsedMs = 0, capturing = false, completionReady = false }) {
  if (checkpoints.complete) return null;
  if (completionReady) return 'complete';
  if (!capturing) return null;
  if (elapsedMs >= 300000 && !checkpoints.minute_5) return 'minute_5';
  if (elapsedMs >= 60000 && !checkpoints.minute_1 && !checkpoints.minute_5) return 'minute_1';
  return null;
}

export function createEvidenceLinksController({
  panel, getTranscriptId, isEnabled, isCapturing, getElapsedMs, getStatus,
  isReadyForCompletion, fetcher = csrfFetch, now = Date.now, pollMs = 2000,
}) {
  const toggle = panel?.querySelector('[data-evidence-links-toggle]');
  const content = panel?.querySelector('[data-evidence-links-content]');
  const message = panel?.querySelector('[data-evidence-links-status]');
  const list = panel?.querySelector('[data-evidence-links-list]');
  let activeId = null, version = 0, payload = null, busy = false, timer = null;
  let lastPoll = -Infinity, lastPost = -Infinity, previousCapture = false;
  let captureElapsed = 0, captureTick = null, previousStatus = null;
  let completeRequested = false, explicitCompletion = false;
  const setMessage = (value) => { if (message && message.textContent !== value) message.textContent = value; };
  const clear = () => { if (list) list.replaceChildren(); };
  const reset = () => {
    version += 1; activeId = getTranscriptId() || null; payload = null; busy = false;
    lastPoll = lastPost = -Infinity; previousCapture = false; previousStatus = null;
    captureElapsed = 0; captureTick = null; completeRequested = explicitCompletion = false;
    if (panel) panel.hidden = true;
    clear(); setMessage('Waiting for consultation content.');
  };
  const render = (value) => {
    if (!panel) return;
    panel.hidden = !value?.enabled;
    if (panel.hidden) { clear(); return; }
    const stages = value.checkpoints || {};
    const latest = [...ORDER].reverse().find(stage => stages[stage]);
    const status = latest ? stages[latest] : null;
    const resultIsCurrent = !latest || latest === value.result_checkpoint;
    if (ACTIVE.has(status)) setMessage('Finding topic references…');
    else if (status === 'failed' || status === 'cancelled') setMessage('Latest reference check unavailable.');
    else if (value.outcome === 'no_meaningful_content') setMessage('No meaningful clinical topics identified.');
    else if (value.outcome === 'no_matching_reference') setMessage('No matching reference in the current index.');
    else if (value.outcome === 'matched') setMessage('References for discussed topics.');
    else setMessage('Waiting for consultation content.');
    clear();
    if (!resultIsCurrent) return;
    for (const ref of Array.isArray(value.references) ? value.references : []) {
      const code = typeof ref.code === 'string' ? ref.code : '';
      if (!/^(NG|CG|TA|PH|DG|MTG|HST|IPG)\d+$/i.test(code) || typeof ref.topic !== 'string') continue;
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = 'https://www.nice.org.uk/guidance/' + code.toLowerCase();
      link.target = '_blank'; link.rel = 'noopener noreferrer';
      link.textContent = ref.topic + ' (' + code.toUpperCase() + ') ↗';
      item.append(link); list?.append(item);
    }
  };
  const tick = async () => {
    if (!panel) return;
    const id = getTranscriptId() || null;
    if (id !== activeId) reset();
    if (!id || !isEnabled()) { if (payload || !panel.hidden) reset(); return; }
    const ts = now();
    const capturing = Boolean(isCapturing());
    const status = getStatus();
    if (previousCapture && captureTick !== null) captureElapsed += Math.max(0, ts - captureTick);
    captureTick = capturing ? ts : null;
    if (previousCapture && !capturing) completeRequested = true;
    if (capturing) { completeRequested = false; explicitCompletion = false; }
    if (previousStatus === 'transcribing' && status === 'ready' && !capturing) completeRequested = true;
    previousCapture = capturing; previousStatus = status;
    if (busy) return;
    const elapsed = Math.max(Number(getElapsedMs()) || 0, captureElapsed);
    const completionReady = completeRequested && !capturing && isReadyForCompletion(explicitCompletion);
    const stage = payload?.enabled && dueEvidenceCheckpoint({ checkpoints: payload.checkpoints, elapsedMs: elapsed, capturing, completionReady });
    const post = Boolean(stage && ts - lastPost >= 10000);
    if (!post && ts - lastPoll < 5000) return;
    const generation = version;
    busy = true;
    if (post) lastPost = ts;
    lastPoll = ts;
    try {
      const endpoint = '/api/v1/transcripts/' + encodeURIComponent(id) + '/evidence-links';
      const response = await fetcher(endpoint, post ? {
        method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ checkpoint: stage }),
      } : { credentials: 'include', cache: 'no-store' });
      if (generation !== version || id !== getTranscriptId() || !isEnabled()) return;
      if (!response.ok) { payload = null; panel.hidden = true; clear(); return; }
      const value = await response.json();
      if (generation !== version || id !== getTranscriptId() || !isEnabled()) return;
      payload = value;
      render(value);
    } catch (_) {
      if (generation === version && id === getTranscriptId()) { payload = null; panel.hidden = true; clear(); }
    } finally { if (generation === version) busy = false; }
  };
  const onTranscriptChanged = () => { reset(); void tick(); };
  const requestCompletionFor = (id) => {
    if (!id || id !== getTranscriptId() || !isEnabled()) return;
    if (id !== activeId) reset();
    completeRequested = explicitCompletion = true; void tick();
  };
  const attach = () => {
    if (!panel || timer !== null) return;
    toggle?.addEventListener('click', () => {
      const collapsed = panel.dataset.collapsed !== 'false';
      panel.dataset.collapsed = collapsed ? 'false' : 'true';
      toggle.setAttribute('aria-expanded', String(collapsed));
      if (content) content.hidden = !collapsed;
    });
    timer = window.setInterval(() => void tick(), pollMs);
    window.addEventListener('pagehide', () => { if (timer !== null) window.clearInterval(timer); timer = null; });
    window.addEventListener('pageshow', () => { if (timer === null) timer = window.setInterval(() => void tick(), pollMs); void tick(); });
    void tick();
  };
  return { attach, tick, onTranscriptChanged, requestCompletionFor };
}
