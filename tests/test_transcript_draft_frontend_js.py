import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_transcript_draft_debounce_retries_exact_operation_and_fences_conflicts(tmp_path):
    modules = ROOT / "app/static/js/transcribe"
    (tmp_path / "autosaveController.mjs").write_text((modules / "autosaveController.js").read_text())
    editor = (modules / "transcriptDraftEditor.js").read_text().replace(
        "./autosaveController.js?v=20261127-transcript-draft", "./autosaveController.mjs"
    )
    (tmp_path / "transcriptDraftEditor.mjs").write_text(editor)
    runner = tmp_path / "run.mjs"
    runner.write_text(
        """
        import assert from 'node:assert/strict';
        import { createTranscriptDraftEditor } from './transcriptDraftEditor.mjs';

        let now = 0;
        let nextTimer = 0;
        const waiting = new Map();
        const timers = {
          setTimeout(callback, delay) {
            const id = ++nextTimer;
            waiting.set(id, { at: now + delay, callback });
            return id;
          },
          clearTimeout(id) { waiting.delete(id); },
        };
        const advance = async (duration) => {
          const end = now + duration;
          while (true) {
            const next = [...waiting].sort((a, b) => a[1].at - b[1].at)[0];
            if (!next || next[1].at > end) break;
            now = next[1].at;
            waiting.delete(next[0]);
            next[1].callback();
            await new Promise(setImmediate);
          }
          now = end;
        };
        let nextOperation = 0;
        let sendError = null;
        const requests = [];
        const allocations = [];
        const statuses = [];
        const allocate = async (operation) => {
          allocations.push(operation.operationId);
          return { transcriptId: 'first-session', revision: 0 };
        };
        const editor = createTranscriptDraftEditor({
          timers,
          operationId: () => ++nextOperation,
          allocate,
          send: async (operation) => {
            requests.push({ ...operation });
            if (sendError) throw sendError;
            return {
              transcriptId: operation.transcriptId || 'first-session',
              revision: (operation.revision || 0) + 1,
              versionId: 'saved-version',
              text: operation.text,
            };
          },
          onSaved: () => {},
          setStatus: (status) => statuses.push(status),
        });

        editor.edit('   ');
        assert.equal(editor.dirty, false);
        assert.equal(await editor.flush(), true);
        assert.equal(requests.length, 0);
        assert.equal(editor.text, '   ');

        editor.edit('Synthetic line 1');
        await advance(4999);
        assert.equal(requests.length, 0);
        await advance(1);
        assert.equal(requests.length, 1);
        assert.equal(editor.transcriptId, 'first-session');

        // Initial workspace responses must not overwrite newer saved source state.
        editor.applySource({ id: 'first-session', source_revision: 0, current_draft_text: '' });
        assert.equal(editor.text, 'Synthetic line 1');
        assert.equal(editor.revision, 1);
        editor.edit('Temporary edit');
        editor.edit('Synthetic line 1');
        assert.equal(await editor.flush(), true);
        assert.equal(requests.length, 1);

        for (let index = 0; index < 6; index++) {
          editor.edit('Continually typing ' + index);
          await advance(4000);
        }
        assert.equal(requests.length, 1);
        await advance(1000);
        assert.equal(requests.length, 2);
        assert.equal(requests[1].text, 'Continually typing 5');

        editor.edit('Save whose response is lost');
        sendError = new Error('network unavailable');
        assert.equal(await editor.flush(), false);
        assert.equal(statuses.at(-1), 'error');
        const lost = requests.at(-1);
        editor.edit('Additional typing after ambiguous save');
        editor.applySource({
          id: 'first-session', source_revision: 3, current_draft_text: 'Stale workspace response',
        });
        assert.equal(editor.text, 'Additional typing after ambiguous save');
        sendError = null;
        assert.equal(await editor.flush(), true);
        assert.deepEqual(requests.at(-2), lost);
        assert.equal(requests.at(-1).revision, lost.revision + 1);
        assert.notEqual(requests.at(-1).operationId, lost.operationId);

        editor.edit('Keep these local edits');
        sendError = Object.assign(new Error('conflict'), { definitive: true, conflict: true });
        assert.equal(await editor.flush(), false);
        assert.equal(statuses.at(-1), 'conflict');
        const requestsAtConflict = requests.length;
        editor.applySource({
          id: 'first-session', source_revision: 8, current_draft_text: 'Other tab edit',
        });
        sendError = null;
        assert.equal(await editor.flush(), false);
        assert.equal(requests.length, requestsAtConflict);
        assert.equal(editor.text, 'Keep these local edits');

        const initialRetryTargets = [];
        const initial = createTranscriptDraftEditor({
          timers, operationId: () => ++nextOperation, allocate,
          send: async (operation) => {
            initialRetryTargets.push(operation.transcriptId);
            throw Object.assign(new Error('Consultation deleted'), { definitive: true });
          },
          onSaved: () => {}, setStatus: () => {},
        });
        const allocationsBefore = allocations.length;
        initial.edit('Synthetic text for a deleted consultation');
        assert.equal(await initial.flush(), false);
        initial.edit('Edited again after deletion');
        assert.equal(await initial.flush(), false);
        assert.equal(allocations.length, allocationsBefore + 1);
        assert.deepEqual(initialRetryTargets, ['first-session', 'first-session']);

        const original = 'Line\\r\\nAlex';
        initial.applySource({ id: 'legacy', source_revision: 0, current_draft_text: original });
        assert.equal(initial.text, 'Line\\nAlex');
        assert.equal(initial.savedSourceText, original);
        """,
    )
    subprocess.run(["node", str(runner)], cwd=ROOT, check=True)
