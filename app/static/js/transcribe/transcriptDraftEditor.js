import { createAutosaveController } from './autosaveController.js?v=20261127-transcript-draft';

const browserText = (text) => String(text || '').replace(/\r\n?/g, '\n');

export function createTranscriptDraftEditor({
  allocate,
  send,
  onSaved,
  setStatus,
  timers = window,
  operationId = () => crypto.randomUUID(),
}) {
  let transcriptId = null;
  let revision = null;
  let versionId = null;
  let savedSourceText = '';
  let savedText = '';
  let text = '';
  let attempt = null;
  let allocation = null;
  let conflict = false;

  const dirty = () => Boolean(attempt || (transcriptId ? text !== savedText : text.trim()));

  const autosave = createAutosaveController({
    timers,
    delay: 5000,
    maxDelay: 25000,
    isDirty: () => !conflict && dirty(),
    save: async ({ keepalive }) => {
      const request = attempt ||= {
        transcriptId: transcriptId ?? allocation?.transcriptId,
        revision: revision ?? allocation?.revision,
        text,
        operationId: operationId(),
      };
      setStatus('saving', 'Saving transcript…');
      try {
        if (!request.transcriptId) {
          allocation = await allocate(request, { keepalive });
          request.transcriptId = allocation.transcriptId;
          request.revision = allocation.revision;
        }
        return await send(request, { keepalive });
      } catch (error) {
        if (error.conflict) conflict = true;
        if (error.definitive) attempt = null;
        throw error;
      }
    },
    onSaved: (result) => {
      const previousId = transcriptId;
      transcriptId = result.transcriptId || transcriptId;
      revision = result.revision;
      versionId = result.versionId;
      savedSourceText = result.text;
      savedText = browserText(savedSourceText);
      if (text === attempt.text) text = savedText;
      attempt = null;
      allocation = null;
      setStatus(dirty() ? 'pending' : 'saved', dirty() ? 'Unsaved transcript changes' : 'Transcript saved');
      onSaved({ previousId, transcriptId, revision, versionId, text: savedText });
    },
    onFailure: (error) => {
      setStatus(
        conflict ? 'conflict' : 'error',
        conflict
          ? 'The saved transcript changed. Copy your edits before reloading the consultation.'
          : error.definitive ? error.message : 'Transcript could not be saved. Your edits are still here.',
      );
    },
  });

  return {
    applySource(source) {
      const nextId = source?.id || null;
      if (nextId === transcriptId && dirty()) return;
      const nextRevision = source?.source_revision ?? null;
      if (nextId === transcriptId && nextRevision !== null && revision !== null && nextRevision < revision) return;
      if (nextId !== transcriptId) {
        attempt = null;
        allocation = null;
        conflict = false;
        setStatus('', '');
      }
      transcriptId = nextId;
      revision = nextRevision;
      versionId = source?.source_version_id ?? null;
      savedSourceText = source?.current_draft_text || '';
      savedText = text = browserText(savedSourceText);
    },
    edit(value) {
      text = value;
      if (!conflict) setStatus(dirty() ? 'pending' : '', dirty() ? 'Unsaved transcript changes' : '');
      autosave.markDirty();
    },
    async flush(options) {
      if (dirty() && !conflict) await autosave.flush(options);
      return !dirty();
    },
    get dirty() { return dirty(); },
    get transcriptId() { return transcriptId; },
    get revision() { return revision; },
    get versionId() { return versionId; },
    get savedText() { return savedText; },
    get savedSourceText() { return savedSourceText; },
    get text() { return text; },
  };
}
