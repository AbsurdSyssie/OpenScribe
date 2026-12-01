import subprocess
import textwrap
from pathlib import Path


def test_followup_actions_route_and_preserve_steering_state_in_browser(tmp_path):
    """Exercise Follow Ups event wiring without sending any clinical content."""
    root = Path(__file__).resolve().parents[1]
    runner = tmp_path / "followup_actions_runner.mjs"
    runner.write_text(
        textwrap.dedent(
            """
            import assert from 'node:assert/strict';
            import fs from 'node:fs';
            import vm from 'node:vm';

            const actionsPath = __ACTIONS_PATH__;
            const documentsPath = __DOCUMENTS_PATH__;
            const regenerationPath = __REGENERATION_PATH__;
            const appPath = __APP_PATH__;
            const actionsSource = fs.readFileSync(actionsPath, 'utf8')
              .replace("import { csrfFetch } from '../csrf.js';", '')
              .replace("import { createGeneratedNoteRegenerationController } from './regeneration.js?v=20260911-note-regeneration';", '')
              .replace('export function attachTranscribeActions', 'function attachTranscribeActions');
            const documentsSource = fs.readFileSync(documentsPath, 'utf8')
              .replace("import { workingNoteTargetId } from './noteTargets.js?v=20260520-working-note-template-guard';", '')
              .replaceAll('export const ', 'var ')
              .replaceAll('export function ', 'function ')
              .replace('export function createDocumentNavigator', 'function createDocumentNavigator');
            const regenerationSource = fs.readFileSync(regenerationPath, 'utf8')
              .replace('export function createGeneratedNoteRegenerationController', 'function createGeneratedNoteRegenerationController');

            class FakeEvent {
              constructor(type, init = {}) { Object.assign(this, init); this.type = type; this.defaultPrevented = false; }
              preventDefault() { this.defaultPrevented = true; }
              stopPropagation() { this.propagationStopped = true; }
            }
            class FakeElement {
              constructor() {
                this.dataset = {};
                this.listeners = new Map();
                this.value = '';
                this.hidden = false;
                this.disabled = false;
                this.textContent = '';
                this.innerHTML = '';
                this.children = [];
                this.classList = { toggle() {} };
                this.closestMatches = {};
              }
              addEventListener(type, handler) {
                const handlers = this.listeners.get(type) || [];
                handlers.push(handler);
                this.listeners.set(type, handlers);
              }
              dispatchEvent(event) {
                for (const handler of this.listeners.get(event.type) || []) handler(event);
                return !event.defaultPrevented;
              }
              click() { this.dispatchEvent(new FakeEvent('click')); }
              requestSubmit() { this.dispatchEvent(new FakeEvent('submit')); }
              querySelector(selector) { return this.querySelectors?.[selector] || null; }
              querySelectorAll() { return []; }
              setAttribute(name, value) { this[name] = String(value); }
              removeAttribute(name) { delete this[name]; }
              getAttribute() { return null; }
              focus() { this.focused = true; fakeDocument.activeElement = this; }
              select() {}
              appendChild(child) { this.children.push(child); }
              insertAdjacentHTML(_position, html) { this.innerHTML += html; }
              closest(selector) { return this.closestMatches[selector] || null; }
            }
            class FakeTextArea extends FakeElement {}
            class FakeInput extends FakeElement {}

            const documentListeners = new Map();
            const fakeDocument = {
              activeElement: null,
              addEventListener(type, handler) {
                const handlers = documentListeners.get(type) || [];
                handlers.push(handler);
                documentListeners.set(type, handlers);
              },
              dispatchEvent(event) {
                for (const handler of documentListeners.get(event.type) || []) handler(event);
              },
              createElement: () => new FakeElement(),
              querySelector: () => null,
            };
            const mobileMediaListeners = [];
            const mobileMedia = {
              matches: true,
              addEventListener(type, handler) {
                if (type === 'change') mobileMediaListeners.push(handler);
              },
              setMatches(matches) {
                this.matches = matches;
                for (const handler of mobileMediaListeners) handler({ matches });
              },
            };
            let storedHistoryOpen = 'true';
            const persistedHistoryStates = [];
            let confirmResult = true;
            const confirmMessages = [];
            const sandbox = {
              Array,
              Boolean,
              Date,
              Element: FakeElement,
              Event: FakeEvent,
              FormData: class FormData {},
              HTMLInputElement: FakeInput,
              HTMLTextAreaElement: FakeTextArea,
              JSON,
              Map,
              Number,
              Object,
              String,
              setTimeout,
              clearTimeout,
                  window: {
                    document: fakeDocument,
                    CustomEvent: FakeEvent,
                    addEventListener() {},
                    confirm: (message) => { confirmMessages.push(message); return confirmResult; },
                localStorage: {
                  getItem: () => storedHistoryOpen,
                  setItem: (_key, value) => {
                    storedHistoryOpen = value;
                    persistedHistoryStates.push(value);
                  },
                },
                lucide: { createIcons() {} },
                matchMedia: () => mobileMedia,
              },
            };
            sandbox.document = fakeDocument;
            sandbox.globalThis = sandbox;
            vm.createContext(sandbox);
            vm.runInContext(regenerationSource, sandbox, { filename: regenerationPath });
            vm.runInContext(actionsSource, sandbox, { filename: actionsPath });
            vm.runInContext(documentsSource, sandbox, { filename: documentsPath });

            const contextInput = new FakeTextArea();
            const quickActionSelect = new FakeElement();
            quickActionSelect.selectedOptions = [{ dataset: { quickActionName: 'Synthetic action' }, textContent: 'Synthetic action' }];
            const runQuickActionForm = new FakeElement();
            runQuickActionForm.querySelectors = {
              '[data-quick-action-id-input]': new FakeInput(),
              '[data-quick-action-context-hidden]': new FakeInput(),
            };
            const generateFollowupForm = new FakeElement();
            const runQuickActionTrigger = new FakeElement();
            const regenerateButton = new FakeElement();
            const editButton = new FakeElement();
            const followupWorkspace = new FakeElement();
            const requestView = new FakeElement();
            const requestText = new FakeElement();
            const requestExtra = new FakeElement();
            const requestExtraText = new FakeElement();
            const requestEditor = new FakeElement();
            const requestInput = new FakeTextArea();
            const contextEdit = new FakeTextArea();
            const contextEditLabel = new FakeElement();
            const requestSubmit = new FakeElement();
            const requestCancel = new FakeElement();
            followupWorkspace.querySelectors = {
              '[data-followup-request-view]': requestView,
              '[data-followup-request-text]': requestText,
              '[data-followup-request-extra]': requestExtra,
              '[data-followup-request-extra-text]': requestExtraText,
              '[data-followup-request-editor]': requestEditor,
              '[data-followup-request-input-wrap]': new FakeElement(),
              '[data-followup-request-input]': requestInput,
              '[data-followup-context-input-wrap]': new FakeElement(),
              '[data-followup-context-edit-label]': contextEditLabel,
              '[data-followup-context-edit]': contextEdit,
              '[data-followup-request-submit]': requestSubmit,
              '[data-followup-request-cancel]': requestCancel,
              '[data-followup-edit-latest]': editButton,
            };
            const followupHistoryRail = new FakeElement();
            const followupHistoryToggle = new FakeElement();
            const followupHistoryOpenButton = new FakeElement();
            const followupHistoryScrim = new FakeElement();
            const followupHistorySearch = new FakeInput();
            const historyCloseButton = new FakeElement();
            const closedHistoryMenuAction = new FakeElement();
            closedHistoryMenuAction.closestMatches['details:not([open])'] = new FakeElement();
            followupHistoryRail.querySelectorAll = () => [followupHistorySearch, historyCloseButton, closedHistoryMenuAction];
            const followupHistory = new FakeElement();
            const latestFollowupOutput = new FakeElement();
            latestFollowupOutput.dataset.latestFollowupId = 'generated-synthetic';
            latestFollowupOutput.dataset.latestFollowupStatus = 'ready';
            const noteSelector = new FakeElement();
            const latestGeneratedOutput = new FakeElement();
            const noteDeleteButton = new FakeElement();
            noteDeleteButton.closestMatches['[data-note-hover-delete]'] = noteDeleteButton;
            const historyDeleteButton = new FakeElement();
            historyDeleteButton.closestMatches['[data-followup-delete]'] = historyDeleteButton;
            const deleteLatestFollowupButton = new FakeElement();
            const dom = {
              noteSelector,
              latestGeneratedOutput,
              deleteLatestFollowupButton,
              generateFollowupForm,
              runQuickActionForm,
              runQuickActionSelect: quickActionSelect,
              runQuickActionTrigger,
              quickActionContextInput: contextInput,
              latestFollowupOutput,
              regenerateLatestFollowupButton: regenerateButton,
              followupGenerateLabel: new FakeElement(),
              followupWorkspace,
              followupHistoryRail,
              followupHistoryToggle,
              followupHistoryOpenButton,
              followupHistoryScrim,
              followupHistorySearch,
              followupHistory,
            };
            const requests = [];
            const availabilityDrafts = [];
            let fetchWorkspaceCalls = 0;
            let clearWorkingNoteCalls = 0;
            const liveDraftText = 'Synthetic transcript source';
            let failNextRequest = false;
            let flushDictationCalls = 0;
            let failNextDictationFlush = false;
            let holdNextDictationFlush = false;
            let releaseDictationFlush = null;
            let selectedFollowup = {
              id: 'generated-synthetic',
              status: 'ready',
              generator_type: 'followup',
              follow_up_prompt_text: 'Saved custom request',
              follow_up_context_text: 'Saved additional instructions',
            };
            const quickActionFollowup = {
              id: 'generated-quick-action',
              status: 'failed',
              generator_type: 'quick_action',
              follow_up_context_text: 'Saved Quick Action context',
            };
            const selectFollowup = (followup) => {
              selectedFollowup = followup;
              fakeDocument.dispatchEvent(new FakeEvent('transcribe:followup-history-rendered'));
            };
            sandbox.csrfFetch = async (url, options) => {
              requests.push({ url, options });
              if (failNextRequest) {
                failNextRequest = false;
                return { ok: false, text: async () => 'Synthetic failure' };
              }
              return { ok: true, json: async () => ({ id: 'queued-synthetic' }) };
            };
            const flashes = [];
            sandbox.attachTranscribeActions({
              dom,
              getTranscriptId: () => 'transcript-synthetic',
              getSelectedFollowup: () => selectedFollowup,
              getTranscriptText: () => '',
              getActiveIngestionMode: () => 'whole_file',
              getIsLiveCaptureUiActive: () => false,
              getIsRecordingSwitchBlocked: () => false,
              selectDocumentFromUi: async (kind, id) => {
                if (kind === 'followup' && id === quickActionFollowup.id) selectFollowup(quickActionFollowup);
                return true;
              },
              showFlash: (message, kind) => flashes.push({ message, kind }),
              showCopyToast: () => {},
              parseErrorMessage: async (_response, fallback) => fallback,
              fetchWorkspace: async () => { fetchWorkspaceCalls += 1; },
              pollWorkspace: async () => {},
              scheduleWorkspaceRefreshBurst: () => {},
              syncTranscriptTitleIfNeeded: async () => {},
              persistPendingEditorsBeforeWorkspaceSwitch: async () => true,
              enqueueTemplateGeneration: async () => null,
              setVisibleStatus: () => {},
              setSessionProgress: () => {},
              setRetryAvailability: () => {},
              reflectBackendStatus: () => {},
              syncGenerationAvailability: () => availabilityDrafts.push(liveDraftText),
              persistUserAppPreferences: async () => {},
              handleOutputTemplateChange: () => {},
              setMicButtons: () => {},
              setTab: () => {},
              structuredEditor: { clearStructuredSelection() {}, selectStructuredSelection() {} },
              saveWorkingNoteBeforeGeneration: async () => {},
              saveDictationBeforeGeneration: async () => {
                flushDictationCalls += 1;
                if (failNextDictationFlush) {
                  failNextDictationFlush = false;
                  throw new Error('Synthetic dictation save failure');
                }
                if (holdNextDictationFlush) {
                  holdNextDictationFlush = false;
                  await new Promise((resolve) => { releaseDictationFlush = resolve; });
                }
              },
              clearWorkingNote: async () => { clearWorkingNoteCalls += 1; },
            });
            const settle = async () => {
              for (let index = 0; index < 4; index += 1) await new Promise((resolve) => setTimeout(resolve, 0));
            };

            // The drawer ignores a saved desktop preference on a narrow viewport.
            assert.equal(followupHistoryRail.hidden, true);
            assert.equal(followupWorkspace['data-history-collapsed'], 'true');
            assert.deepEqual(persistedHistoryStates, []);
            followupHistoryOpenButton.focus();
            followupHistoryOpenButton.click();
            assert.equal(followupHistoryRail.hidden, false);
            assert.equal(fakeDocument.activeElement, followupHistorySearch);
            assert.equal(followupHistoryRail.role, 'dialog');
            assert.equal(followupHistoryRail['aria-modal'], 'true');
            assert.deepEqual(persistedHistoryStates, []);

            // Tab stays in the open mobile drawer in both directions.
            fakeDocument.activeElement = historyCloseButton;
            const forwardTab = new FakeEvent('keydown', { key: 'Tab' });
            fakeDocument.dispatchEvent(forwardTab);
            assert.equal(forwardTab.defaultPrevented, true);
            assert.equal(fakeDocument.activeElement, followupHistorySearch);
            fakeDocument.activeElement = followupHistorySearch;
            const reverseTab = new FakeEvent('keydown', { key: 'Tab', shiftKey: true });
            fakeDocument.dispatchEvent(reverseTab);
            assert.equal(reverseTab.defaultPrevented, true);
            assert.equal(fakeDocument.activeElement, historyCloseButton);

            // Escape closes the mobile drawer and returns focus to its opener.
            fakeDocument.dispatchEvent(new FakeEvent('keydown', { key: 'Escape' }));
            assert.equal(followupHistoryRail.hidden, true);
            assert.equal(fakeDocument.activeElement, followupHistoryOpenButton);
            assert.deepEqual(persistedHistoryStates, []);

            // Desktop state follows and updates the persisted preference; mobile state never does.
            mobileMedia.setMatches(false);
            assert.equal(followupHistoryRail.hidden, false);
            assert.deepEqual(persistedHistoryStates, []);
            followupHistoryToggle.click();
            assert.equal(followupHistoryRail.hidden, true);
            assert.deepEqual(persistedHistoryStates, ['false']);
            followupHistoryOpenButton.click();
            assert.equal(followupHistoryRail.hidden, false);
            assert.deepEqual(persistedHistoryStates, ['false', 'true']);
            mobileMedia.setMatches(true);
            assert.equal(followupHistoryRail.hidden, true);
            assert.deepEqual(persistedHistoryStates, ['false', 'true']);

            // Context alone creates a custom follow-up, not a Quick Action job.
            contextInput.value = 'Synthetic context';
            runQuickActionTrigger.click();
            await settle();
            assert.equal(flushDictationCalls, 1);
            assert.equal(requests[0].url, '/api/v1/transcripts/transcript-synthetic/generate-followup');
            assert.deepEqual(JSON.parse(requests[0].options.body), { prompt_text: 'Synthetic context' });
            assert.equal(contextInput.value, '');

            // Enter remains a newline; Ctrl/Cmd+Enter submits via the primary control.
            const beforePlainEnter = requests.length;
            contextInput.value = 'Keyboard context';
            contextInput.dispatchEvent(new FakeEvent('keydown', { key: 'Enter' }));
            await settle();
            assert.equal(requests.length, beforePlainEnter);
            contextInput.dispatchEvent(new FakeEvent('keydown', { key: 'Enter', ctrlKey: true }));
            await settle();
            assert.equal(flushDictationCalls, 2);
            assert.equal(requests.length, beforePlainEnter + 1);
            assert.equal(contextInput.value, '');
            contextInput.value = 'Keyboard context';
            contextInput.dispatchEvent(new FakeEvent('keydown', { key: 'Enter', metaKey: true }));
            await settle();
            assert.equal(flushDictationCalls, 3);
            assert.equal(requests.length, beforePlainEnter + 2);

            // A dictation-save failure aborts custom generation and keeps the steering text.
            contextInput.value = 'Keep custom steering after dictation save failure';
            const requestsBeforeCustomDictationFailure = requests.length;
            failNextDictationFlush = true;
            runQuickActionTrigger.click();
            await settle();
            assert.equal(flushDictationCalls, 4);
            assert.equal(requests.length, requestsBeforeCustomDictationFailure);
            assert.equal(contextInput.value, 'Keep custom steering after dictation save failure');

            // A selected Quick Action routes to its dedicated endpoint and survives a successful queue.
            quickActionSelect.value = 'quick-action-synthetic';
            contextInput.value = 'Use concise language';
            runQuickActionTrigger.click();
            await settle();
            assert.equal(flushDictationCalls, 5);
            const quickActionRequest = requests.at(-1);
            assert.equal(quickActionRequest.url, '/api/v1/transcripts/transcript-synthetic/run-quick-action');
            assert.deepEqual(JSON.parse(quickActionRequest.options.body), {
              quick_action_id: 'quick-action-synthetic',
              context_text: 'Use concise language',
            });
            assert.equal(contextInput.value, '');
            assert.equal(quickActionSelect.value, 'quick-action-synthetic');

            // A failed queue leaves the clinician's steering in place.
            contextInput.value = 'Keep this steering after failure';
            failNextRequest = true;
            runQuickActionTrigger.click();
            await settle();
            assert.equal(flushDictationCalls, 6);
            assert.equal(contextInput.value, 'Keep this steering after failure');

            // A dictation-save failure aborts Quick Action generation and keeps the steering text.
            contextInput.value = 'Keep quick action steering after dictation save failure';
            const requestsBeforeQuickActionDictationFailure = requests.length;
            failNextDictationFlush = true;
            runQuickActionTrigger.click();
            await settle();
            assert.equal(flushDictationCalls, 7);
            assert.equal(requests.length, requestsBeforeQuickActionDictationFailure);
            assert.equal(contextInput.value, 'Keep quick action steering after dictation save failure');
            assert.equal(availabilityDrafts.at(-1), liveDraftText);

            // A workspace summary cannot be used to submit an empty replacement for saved instructions.
            const hydratedFollowup = selectedFollowup;
            selectFollowup({
              id: hydratedFollowup.id,
              status: 'ready',
              generator_type: 'quick_action',
              content_hydrated: false,
            });
            assert.equal(editButton.disabled, true);
            assert.equal(regenerateButton.disabled, true);
            selectFollowup(hydratedFollowup);
            assert.equal(editButton.disabled, false);
            assert.equal(regenerateButton.disabled, false);

            // Edit the saved request and additional instructions separately from the composer.
            assert.equal(requestText.textContent, 'Saved custom request');
            assert.equal(requestExtra.hidden, false);
            assert.equal(requestExtraText.textContent, 'Saved additional instructions');
            editButton.click();
            assert.equal(requestEditor.hidden, false);
            assert.equal(latestFollowupOutput.hidden, true);
            assert.equal(followupWorkspace.dataset.followupComposerBlocked, 'true');
            assert.equal(fakeDocument.activeElement, requestInput);
            assert.equal(requestInput.value, 'Saved custom request');
            assert.equal(contextEdit.value, 'Saved additional instructions');
            requestInput.value = ' ';
            requestInput.dispatchEvent(new FakeEvent('input'));
            assert.equal(requestSubmit.disabled, true);
            requestCancel.click();
            assert.equal(requestEditor.hidden, true);
            assert.equal(fakeDocument.activeElement, editButton);
            assert.equal(latestFollowupOutput.hidden, false);
            assert.equal(followupWorkspace.dataset.followupComposerBlocked, 'false');
            assert.equal(requestText.textContent, 'Saved custom request');
            editButton.click();
            requestInput.value = 'Revised custom request';
            requestInput.dispatchEvent(new FakeEvent('input'));
            contextEdit.value = 'Regenerate with another tone';

            // Regeneration flushes fresh dictation before queueing a new draft.
            const unsubmittedComposer = contextInput.value;
            const requestsBeforeHeldRegeneration = requests.length;
            holdNextDictationFlush = true;
            requestEditor.requestSubmit();
            await settle();
            assert.equal(flushDictationCalls, 8);
            assert.equal(requests.length, requestsBeforeHeldRegeneration);
            assert.equal(requestSubmit.disabled, true);
            releaseDictationFlush();
            await settle();
            assert.equal(requests.at(-1).url, '/api/v1/generated-documents/generated-synthetic/regenerate');
            assert.deepEqual(JSON.parse(requests.at(-1).options.body), {
              follow_up_prompt_text: 'Revised custom request',
              steering_text: 'Regenerate with another tone',
            });
            assert.equal(contextInput.value, unsubmittedComposer);
            assert.equal(requestText.textContent, 'Saved custom request');

            // Editing a failed Quick Action from History selects it and opens the saved text.
            followupHistoryOpenButton.click();
            const historyEditButton = new FakeElement();
            const historyCard = new FakeElement();
            historyCard.dataset.documentId = quickActionFollowup.id;
            historyEditButton.closestMatches['[data-followup-history-edit]'] = historyEditButton;
            historyEditButton.closestMatches['[data-document-id]'] = historyCard;
            followupHistory.dispatchEvent(new FakeEvent('click', { target: historyEditButton }));
            await settle();
            assert.equal(followupHistoryRail.hidden, true);
            assert.equal(requestText.textContent, 'Saved Quick Action context');
            assert.equal(requestExtra.hidden, true);
            assert.equal(fakeDocument.activeElement, contextEdit);
            assert.equal(contextEdit.value, 'Saved Quick Action context');
            assert.equal(contextEditLabel.textContent, 'Context and instructions (optional)');
            const revisedContext = 'Keep edited context after failure';
            contextEdit.value = revisedContext;
            const requestsBeforeDictationFailure = requests.length;
            failNextDictationFlush = true;
            requestEditor.requestSubmit();
            await settle();
            assert.equal(flushDictationCalls, 9);
            assert.equal(requests.length, requestsBeforeDictationFailure);
            assert.equal(contextEdit.value, revisedContext);

            // A queue failure keeps the Quick Action edit for a retry.
            failNextRequest = true;
            requestEditor.requestSubmit();
            await settle();
            assert.equal(flushDictationCalls, 10);
            assert.equal(contextEdit.value, revisedContext);
            assert.equal(requests.at(-1).url, '/api/v1/generated-documents/generated-quick-action/regenerate');
            assert.deepEqual(JSON.parse(requests.at(-1).options.body), { steering_text: revisedContext });

            // Clearing context is a valid Quick Action edit.
            contextEdit.value = '   ';
            requestEditor.requestSubmit();
            await settle();
            assert.deepEqual(JSON.parse(requests.at(-1).options.body), { steering_text: null });

            // If the owner moves to another draft during a source save, it cannot submit the old edit.
            editButton.click();
            holdNextDictationFlush = true;
            const requestsBeforeSelectionChange = requests.length;
            requestEditor.requestSubmit();
            await settle();
            selectFollowup({
              id: 'quick-action-without-context',
              status: 'ready',
              generator_type: 'quick_action',
            });
            releaseDictationFlush();
            await settle();
            assert.equal(requests.length, requestsBeforeSelectionChange);
            assert.equal(requestEditor.hidden, true);
            assert.equal(requestText.textContent, 'No context added.');

            // Direct regeneration repeats the selected draft's saved instructions.
            selectFollowup(quickActionFollowup);
            regenerateButton.click();
            await settle();
            assert.equal(requestEditor.hidden, true);
            assert.equal(requests.at(-1).url, '/api/v1/generated-documents/generated-quick-action/regenerate');
            assert.deepEqual(JSON.parse(requests.at(-1).options.body), { steering_text: 'Saved Quick Action context' });
            assert.equal(contextInput.value, unsubmittedComposer);

            // Each deletion entry point preserves its messages, guards, and refresh behavior.
            for (const [name, output, idKey, control, target] of [
              ['note', latestGeneratedOutput, 'latestGeneratedId', noteSelector, noteDeleteButton],
              ['history', historyDeleteButton, 'generatedDocumentId', followupHistory, historyDeleteButton],
              ['latest', latestFollowupOutput, 'latestFollowupId', deleteLatestFollowupButton, null],
            ]) {
              const label = name === 'note' ? 'note' : 'follow-up';
              const confirmation = `Delete this ${label} permanently?${name === 'note' ? '' : ' This cannot be undone.'}`;
              for (const outcome of ['success', 'cancel', 'missing', 'failure']) {
                const documentId = outcome === 'missing' ? '' : `${name}-${outcome}`;
                const requestCount = requests.length;
                const refreshCount = fetchWorkspaceCalls;
                const confirmationCount = confirmMessages.length;
                const flashCount = flashes.length;
                output.dataset[idKey] = documentId;
                latestGeneratedOutput.dataset.latestGeneratedKind = 'generated_note';
                noteDeleteButton.dataset.documentId = documentId;
                confirmResult = outcome !== 'cancel';
                failNextRequest = outcome === 'failure';
                const event = new FakeEvent('click', { target });
                control.dispatchEvent(event);
                await settle();
                const dispatched = outcome === 'success' || outcome === 'failure';
                assert.equal(requests.length, requestCount + Number(dispatched));
                assert.equal(fetchWorkspaceCalls, refreshCount + Number(outcome === 'success'));
                assert.equal(confirmMessages.length, confirmationCount + Number(outcome !== 'missing'));
                if (outcome !== 'missing') assert.equal(confirmMessages.at(-1), confirmation);
                if (target) {
                  assert.equal(event.defaultPrevented, true);
                  assert.equal(event.propagationStopped, true);
                }
                if (dispatched) {
                  assert.equal(requests.at(-1).url, `/api/v1/generated-documents/${documentId}`);
                  assert.equal(requests.at(-1).options.method, 'DELETE');
                  assert.equal(requests.at(-1).options.credentials, 'include');
                  assert.deepEqual(flashes.at(-1), outcome === 'success'
                    ? { message: name === 'note' ? 'Note deleted.' : 'Follow-up deleted.', kind: 'success' }
                    : { message: `Could not delete the ${label}.`, kind: 'error' });
                } else assert.equal(flashes.length, flashCount);
              }
            }
            confirmResult = true;
            latestGeneratedOutput.dataset.latestGeneratedKind = 'working_note';
            const workingNoteRequests = requests.length;
            const workingNoteConfirmations = confirmMessages.length;
            noteSelector.dispatchEvent(new FakeEvent('click', { target: noteDeleteButton }));
            await settle();
            assert.equal(clearWorkingNoteCalls, 1);
            assert.equal(requests.length, workingNoteRequests);
            assert.equal(confirmMessages.length, workingNoteConfirmations);

            // Copy aborts when switching away would discard unsaved Follow Up edits.
            const copyCard = new FakeElement();
            copyCard.dataset.documentId = 'different-followup';
            const copyButton = new FakeElement();
            copyButton.closestMatches['[data-followup-copy]'] = copyButton;
            copyButton.closestMatches['[data-document-id]'] = copyCard;
            const copySelections = [];
            // The production callback returns false when its silent save fails.
            // A second attached handler isolates that failed-selection path.
            const failedCopyHistory = new FakeElement();
            sandbox.attachTranscribeActions({
              dom: { followupHistory: failedCopyHistory, latestFollowupOutput },
              getTranscriptId: () => 'transcript-synthetic',
              selectDocumentFromUi: async (_kind, id) => { copySelections.push(id); return false; },
              showFlash: () => {}, showCopyToast: () => { throw new Error('Copy must not run'); },
              parseErrorMessage: async (_response, fallback) => fallback,
              fetchWorkspace: async () => {}, pollWorkspace: async () => {}, scheduleWorkspaceRefreshBurst: () => {},
              syncTranscriptTitleIfNeeded: async () => {}, persistPendingEditorsBeforeWorkspaceSwitch: async () => true,
              enqueueTemplateGeneration: async () => null, setVisibleStatus: () => {}, setSessionProgress: () => {},
              setRetryAvailability: () => {}, reflectBackendStatus: () => {}, syncGenerationAvailability: () => {},
              persistUserAppPreferences: async () => {}, handleOutputTemplateChange: () => {}, setMicButtons: () => {},
              setTab: () => {}, structuredEditor: {}, saveWorkingNoteBeforeGeneration: async () => {},
              saveDictationBeforeGeneration: async () => {}, clearWorkingNote: async () => {},
            });
            failedCopyHistory.dispatchEvent(new FakeEvent('click', { target: copyButton }));
            await settle();
            assert.deepEqual(copySelections, ['different-followup']);

            // History labels derive only from current title/source metadata, never the old prompt field.
            const history = new FakeElement();
            const navigator = sandbox.createDocumentNavigator({
              dom: { followupHistory: history },
              helpers: {
                escapeHtml: (value) => String(value || ''),
                renderGeneratedOutput: () => {},
                renderFollowupOutput: () => {},
                renderPiiEntities: () => {},
                renderRedactionDebugPanel: () => {},
                refreshIcons: () => {},
                setTab: () => {},
              },
              getState: () => ({
                workspaceFollowupDocuments: [{
                  id: 'history-synthetic',
                  generator_type: 'quick_action',
                  title: 'Quick action: stale prompt label',
                  source_quick_action_name: 'Synthetic action',
                  follow_up_prompt_text: 'This old field must not label history',
                  status: 'ready',
                  created_at: '2026-01-01T00:00:00+00:00',
                }],
                selectedFollowupDocumentId: 'history-synthetic',
              }),
              setState: () => {},
            });
            navigator.renderSelectedFollowup();
            assert.match(history.children[0].innerHTML, /Synthetic action/);
            assert.match(history.children[0].innerHTML, /data-followup-history-edit/);
            assert.doesNotMatch(history.children[0].innerHTML, /old field must not label history/);

            // Follow-up completion must ask the app to recompute availability from the live transcript
            // after both a queued Quick Action and a rejected one.
            assert.ok(availabilityDrafts.length >= 8);
            assert.equal(availabilityDrafts.at(-1), liveDraftText);
            const appSource = fs.readFileSync(appPath, 'utf8');
            assert.ok(appSource.includes(
              'syncGenerationAvailability: () => syncGenerationAvailability(readActiveDraftText().trim())',
            ));
            """
        )
        .replace("__ACTIONS_PATH__", repr(str(root / "app" / "static" / "js" / "transcribe" / "actions.js")))
        .replace("__REGENERATION_PATH__", repr(str(root / "app" / "static" / "js" / "transcribe" / "regeneration.js")))
        .replace("__APP_PATH__", repr(str(root / "app" / "static" / "js" / "transcribe" / "app.js")))
        .replace("__DOCUMENTS_PATH__", repr(str(root / "app" / "static" / "js" / "transcribe" / "documents.js"))),
        encoding="utf-8",
    )

    subprocess.run(["node", str(runner)], check=True, cwd=root)


def test_workspace_tabs_support_keyboard_roving_selection(tmp_path):
    root = Path(__file__).resolve().parents[1]
    runner = tmp_path / "workspace_tab_roving_runner.mjs"
    runner.write_text(
        textwrap.dedent(
            """
            import assert from 'node:assert/strict';
            import fs from 'node:fs';
            import vm from 'node:vm';

            const layoutPath = __LAYOUT_PATH__;
            const layoutSource = fs.readFileSync(layoutPath, 'utf8')
              .replace('export function createTranscribeLayout', 'function createTranscribeLayout');

            class FakeEvent {
              constructor(type, init = {}) { Object.assign(this, init); this.type = type; this.defaultPrevented = false; }
              preventDefault() { this.defaultPrevented = true; }
            }
            class FakeElement {
              constructor(target) {
                this.dataset = { tabTrigger: target, tabPanel: target };
                this.listeners = new Map();
                this.classList = { toggle: (_name, active) => { this.active = active; } };
                this.hidden = false;
                this.tabIndex = 0;
              }
              addEventListener(type, handler) {
                const handlers = this.listeners.get(type) || [];
                handlers.push(handler);
                this.listeners.set(type, handlers);
              }
              dispatchEvent(event) {
                for (const handler of this.listeners.get(event.type) || []) handler(event);
              }
              setAttribute(name, value) { this[name] = String(value); }
              focus() { fakeDocument.activeElement = this; }
            }
            const fakeDocument = { activeElement: null };
            const sandbox = {
              document: fakeDocument,
              window: { localStorage: { setItem() {} } },
            };
            vm.createContext(sandbox);
            vm.runInContext(layoutSource, sandbox, { filename: layoutPath });

            const output = new FakeElement('output');
            const followups = new FakeElement('followups');
            const history = new FakeElement('history');
            const currentTab = { value: 'output' };
            const controller = sandbox.createTranscribeLayout({
              dom: {
                shell: { dataset: {}, style: { setProperty() {} } },
                triggers: [output, followups, history],
                panels: [new FakeElement('output'), new FakeElement('followups'), new FakeElement('history')],
                paneToggles: [],
              },
              getCurrentAssistantTab: () => currentTab.value,
              setCurrentAssistantTab: (value) => { currentTab.value = value; },
              getTranscriptId: () => 'synthetic',
              paneStorageKey: 'pane', splitRatioStorageKey: 'ratio',
              initialPaneState: 'normal', initialSplitRatio: 50,
            });
            controller.attach();

            const right = new FakeEvent('keydown', { key: 'ArrowRight' });
            output.dispatchEvent(right);
            assert.equal(right.defaultPrevented, true);
            assert.equal(currentTab.value, 'followups');
            assert.equal(fakeDocument.activeElement, followups);
            assert.equal(followups['aria-selected'], 'true');
            assert.equal(followups.tabIndex, 0);
            assert.equal(output.tabIndex, -1);

            const end = new FakeEvent('keydown', { key: 'End' });
            followups.dispatchEvent(end);
            assert.equal(currentTab.value, 'history');
            assert.equal(fakeDocument.activeElement, history);

            const home = new FakeEvent('keydown', { key: 'Home' });
            history.dispatchEvent(home);
            assert.equal(currentTab.value, 'output');
            assert.equal(fakeDocument.activeElement, output);

            const left = new FakeEvent('keydown', { key: 'ArrowLeft' });
            output.dispatchEvent(left);
            assert.equal(currentTab.value, 'history');
            assert.equal(fakeDocument.activeElement, history);
            """
        ).replace("__LAYOUT_PATH__", repr(str(root / "app" / "static" / "js" / "transcribe" / "layout.js"))),
        encoding="utf-8",
    )

    subprocess.run(["node", str(runner)], check=True, cwd=root)
