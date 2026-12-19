import { attachTranscribeActions } from './actions.js?v=20261207-empty-workspace';
import { readTranscribeBootstrap } from './bootstrap.js?v=20261005-multiple-problems';
import { clearDelayedGenerationStatus, createDocumentNavigator, createInitialNoteRenderPreserver, formatWorkspaceCreatedAt, generationFailureDetailsHtml, generationFailureMessage, generationLoadingHtml, scheduleDelayedGenerationStatus } from './documents.js?v=20261201-production-reconcile';
import { createTranscribeLayout } from './layout.js?v=20260810-followups-accessibility';
import { createAudioCaptureController } from './media.js?v=20261215-live-chunk-order';
import { attachTelehealthControls } from './telehealthUI.js?v=20261127-transcript-draft';
import { DeepgramLiveStream, trimPinnedVadSpeechBuffer } from './deepgramLiveStream.js?v=20261027-dictation-live-preview';
import { createOwnedMicStream, createVadCaptureOptions } from './vadCapture.js?v=20261027-shared-vad-capture';
import { createMicVisualizer } from './micVisualizer.js?v=20261106-patient-audio-meter';
import { createStructuredEditor } from './structured.js?v=20261129-freeform-editor-surface';
import { attachSmartPhraseExpander } from './smart-phrases.js?v=20260430-smart-phrases-reorder';
import { attachNoteReordering } from './reorder.js?v=20260501-blank-line-reorder-guard';
import { createGuidedTour } from './tour.js?v=20261016-accessible-manual-guide';
import { csrfFetch, csrfToken } from '../csrf.js';
import { isWorkingNoteTargetId, workingNoteTargetId } from './noteTargets.js?v=20260520-working-note-template-guard';
import { captureNoteDirtyBaseline, noteBaselineForSave } from './noteSaveState.js?v=20261029-empty-note-version';
import { createTemplateSuggestionController } from './templateSuggestions.js?v=20261127-transcript-draft';
import { createExampleConsultationBoundary, createExampleConsultationInitializer } from './exampleConsultation.js?v=20261021-example-consultation';
import { createTranscriptTurnsEditor } from './transcriptTurnsEditor.js?v=20261108-source-warning';
import { createTranscriptDraftEditor } from './transcriptDraftEditor.js?v=20261127-draft-replay-safety';
import { createAutosaveController } from './autosaveController.js?v=20261127-transcript-draft';
import { createWorkingNoteAttemptStore } from './workingNoteSaveRecovery.js?v=20261103-working-note-save-recovery';
import { createMultipleProblemsController, createSplitAnalysisRestorationPoller, createSplitGenerateController, createSplitPartialActionsController, createSplitReviewController, createWorkspaceFetchCoordinator, dispatchTemplateGeneration, isConsultationSplitCreateEnabled, splitDiagnosticMessage } from './splitReview.js?v=20261201-production-reconcile';
import {
  formatSessionRailCreatedAt,
  keepSessionRailItemVisible,
  mergeSessionRailItem,
  reconcileSessionRailItems,
  sessionRailGroup,
  sessionRailTimestamp,
  sortSessionRailItems,
  syncSessionRailCreatedAt,
} from './sessionRail.js?v=20261121-history-reconciliation';

      const bootstrap = readTranscribeBootstrap();
      const shell = document.querySelector('[data-workspace-endpoint]');
      const routeBase = shell?.dataset.routeBase || '/transcribe';
      const triggers = [...document.querySelectorAll('[data-tab-trigger]')];
      const panels = [...document.querySelectorAll('[data-tab-panel]')];
      const paneToggles = [...document.querySelectorAll('[data-pane-toggle]')];
      const dividerGrip = document.querySelector('[data-divider-grip]');
      const splitWorkspace = document.querySelector('[data-split-workspace]');
      const initialWorkspaceEndpoint = shell?.dataset.workspaceEndpoint || '';
      const initialWorkspaceStreamEndpoint = shell?.dataset.workspaceStreamEndpoint || '';
      const exampleConsultationPending = shell?.dataset.exampleConsultationPending === 'true';
      const exampleConsultationBanner = document.querySelector('[data-example-consultation-banner]');
      let transcriptId = bootstrap.activeTranscriptId;
      let workspaceDiarizationAvailable = Boolean(bootstrap.diarizationAvailable);
      let priorDiarizationCapabilityKey = null;
      const unsupportedDiarizationToastKeys = new Set();
      let recordingDiarizationEnabledSnapshot = false;
      let diarizationStopWarningShownThisPage = false;
      let missingSpeakerWarningShownThisCapture = false;
      let activeTranscriptIsExample = shell?.dataset.activeTranscriptIsExample === 'true';
      let exampleInitializationStarted = false;
      let transcriptSelectionGeneration = 0;
      const initialTranscriptSelectionGeneration = transcriptSelectionGeneration;
      let activeIngestionMode = bootstrap.activeIngestionMode;
      let nextLiveChunkSequenceNo = bootstrap.nextLiveChunkSequenceNo;
      let hasSttSelection = bootstrap.hasSttSelection;
      let hasDictationSttSelection = bootstrap.hasDictationSttSelection;
      let hasLlmSelection = bootstrap.hasLlmSelection;
      let sttAvailable = bootstrap.sttAvailable;
      let deepgramLiveStreamingAvailable = Boolean(bootstrap.deepgramLiveStreamingAvailable);
      let dictationLiveStreamingAvailable = Boolean(bootstrap.dictationLiveStreamingAvailable);
      let activeTranscriptStreamGap = bootstrap.activeTranscriptStreamGap || null;
      let activeTranscriptStreamGapRetryAvailable = false;
      let streamGapActionBusy = false;
      let dictationSttAvailable = bootstrap.dictationSttAvailable;
      let sttStatusMessage = bootstrap.sttStatusMessage;
      let sttHealth = bootstrap.sttHealth || null;
      let dictationSttStatusMessage = bootstrap.dictationSttStatusMessage;
      let latestIngestionJobStatus = bootstrap.latestIngestionJobStatus;
      let latestIngestionErrorMessage = bootstrap.latestIngestionErrorMessage;
      let activeTranscriptHasContent = Boolean(bootstrap.activeTranscriptHasContent);
      let latestSuccessfulIngestionCompletedAt = bootstrap.latestSuccessfulIngestionCompletedAt || null;
      let currentTranscriptStatus = null;
      let workspaceEventSource = null;
      let workspaceEventSourceEndpoint = null;
      let workspaceStreamFallbackPolling = false;
      let workspaceNoteDocuments = [];
      let workspaceNoteHistoryDocuments = [];
      let workspaceFollowupDocuments = [];
      let workspaceStructuredContext = {};
      let selectedNoteDocumentId = null;
      let selectedNoteSlotKey = null;
      let selectedFollowupDocumentId = null;
      let selectedSummaryHydrationEndpoint = null;
      let noteEditorDirty = false;
      let dirtyNoteTargetId = null;
      let dirtyNoteMode = null;
      let dirtyNoteExpectedUpdatedAt = null;
      let dirtyNoteExpectedRevision = null;
      let noteEditVersion = 0;
      let noteSaveConflictShown = false;
      let noteGenerationInFlight = null;
      let generationSubmissionBarrier = null;
      let noteGenerationBusy = false;
      let noteGenerationCloseDictationAfterCurrentRequest = false;
      let followupEditorDirty = false;
      let dirtyFollowupDocumentId = null;
      let followupEditVersion = 0;
      let followupSaveTimer = null;
      let followupSaveInFlight = null;
      let followupSaveQueued = false;
      let followupSaveConflictShown = false;
      let userAppPreferences = (bootstrap.userAppPreferences && typeof bootstrap.userAppPreferences === 'object') ? { ...bootstrap.userAppPreferences } : {};
      let dictationDirty = false;
      let dictationSaveInFlight = null;
      let dictationUiBusy = false;
      let lastSavedDictationText = '';
      let activeWorkingNote = bootstrap.activeWorkingNote || null;
      const workingNoteSaveAttempts = createWorkingNoteAttemptStore();
      const workingNoteClearAttempts = createWorkingNoteAttemptStore();
      let workingNoteClearInFlight = null;
      const newWorkingNoteOperationId = () => {
        if (typeof globalThis.crypto?.randomUUID !== 'function') {
          throw new Error('Secure operation IDs are unavailable. Keep this working-note draft open and try again later.');
        }
        return globalThis.crypto.randomUUID();
      };
      let dictationPendingAudioBlob = null;
      let dictationPendingAudioFilename = 'dictation.webm';
      let dictationNeedsExplicitRetry = false;
      let dictationMediaRecorder = null;
      let dictationMediaStream = null;
      let dictationCapture = null;
      let dictationLiveMode = false;
      let dictationLiveCapture = null;
      let dictationLiveStartup = null;
      let dictationLiveFailurePending = false;
      let dictationLivePreview = { windowNo: null, confirmedText: '', interimText: '' };
      let dictationLiveCommittedText = [];
      let dictationLiveCommittedWindows = new Set();
      let dictationRecordingState = 'idle';
      let dictationCaptureGeneration = 0;
      let dictationModalGeneration = 0;
      let dictationCaptureStartPromise = null;
      let dictationCaptureLeaseId = null;
      let dictationCaptureLeaseTimer = null;
      const releaseDictationCaptureLease = async (leaseId = dictationCaptureLeaseId) => {
        if (!leaseId) return;
        if (dictationCaptureLeaseId === leaseId) {
          if (dictationCaptureLeaseTimer) window.clearInterval(dictationCaptureLeaseTimer);
          dictationCaptureLeaseTimer = null;
          dictationCaptureLeaseId = null;
        }
        try {
          await csrfFetch(`/api/v1/capture-activity/${encodeURIComponent(leaseId)}`, {
            method: 'DELETE', credentials: 'include', keepalive: true,
          });
        } catch (_) {}
      };
      const beginDictationCaptureLease = async (targetTranscriptId) => {
        const response = await csrfFetch('/api/v1/capture-activity', {
          method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ transcript_id: targetTranscriptId, source: 'dictation' }),
        });
        if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not start audio capture.'));
        const lease = await response.json();
        if (!lease?.id) throw new Error('The server did not confirm audio capture.');
        dictationCaptureLeaseId = lease.id;
        const leaseId = lease.id;
        dictationCaptureLeaseTimer = window.setInterval(async () => {
          if (dictationCaptureLeaseId !== leaseId) return;
          const controller = new AbortController();
          const timeoutId = window.setTimeout(() => controller.abort(), 10000);
          try {
            const renewed = await csrfFetch(`/api/v1/capture-activity/${encodeURIComponent(leaseId)}/renew`, {
              method: 'POST', credentials: 'include', signal: controller.signal,
            });
            if (!renewed.ok) throw new Error('Capture lease renewal failed.');
          } catch (_) {
            if (dictationCaptureLeaseId !== leaseId) return;
            await stopDictationRecording({ keepAudio: true });
            setDictationMicStatus('Recording stopped because the server could not confirm it.', 'error');
          } finally {
            window.clearTimeout(timeoutId);
          }
        }, 15000);
        return leaseId;
      };
      let dictationPreviewPromise = null;
      let dictationActionPromise = null;
      let dictationGenerationContext = null;
      let dictationRecordingStartedAt = null;
      let dictationRecordedMs = 0;
      let dictationTimerId = null;
      let currentDraftText = '';
      let workspaceStructuredTurns = null;
      let workspaceStructuredRevisionId = null;
      let workspaceStructuredEditable = false;
      let currentPiiEntities = [];
      let workspaceTranscriptPiiEntities = Array.isArray(bootstrap.activeTranscriptPiiEntities) ? [...bootstrap.activeTranscriptPiiEntities] : [];
      let piiMasked = false;
      let workspaceRedactionStatus = bootstrap.activeTranscriptRedactionStatus || { status: 'not_run', entity_count: 0, error_code: null };
      let workspaceClinicalNlpStatus = bootstrap.activeTranscriptClinicalNlpStatus || { status: 'not_run', entity_count: 0, error_code: null };
      const showRedactionDebug = bootstrap.showRedactionDebug;
      const initialTranscriptErrorMessage = bootstrap.initialTranscriptErrorMessage;

      const activeStatus = document.querySelector('[data-active-status]');
      const activeStatusPill = document.querySelector('[data-active-status-pill]');
      const activeIngestionModeChip = document.querySelector('[data-active-ingestion-mode]');
      currentTranscriptStatus = activeStatus?.textContent?.trim() || null;
      const sessionTitleDisplay = document.querySelector('[data-session-title-display]');
      const activeDraft = document.querySelector('[data-active-draft]');
      const transcriptSourceInput = document.querySelector('[data-transcript-source-input]');
      const transcriptDraftStatus = document.querySelector('[data-transcript-draft-status]');
      const transcriptDraftMessage = document.querySelector('[data-transcript-draft-message]');
      const transcriptDraftRetry = document.querySelector('[data-transcript-draft-retry]');
      const transcriptionLoading = document.querySelector('[data-transcription-loading]');
      const transcriptEmpty = document.querySelector('[data-transcript-empty]');
      const transcriptStats = document.querySelector('[data-transcript-stats]');
      const piiCount = document.querySelector('[data-pii-count]');
      const piiStatus = document.querySelector('[data-pii-status]');
      const clinicalNlpStatus = document.querySelector('[data-clinical-nlp-status]');
      const piiTableWrap = document.querySelector('[data-pii-table-wrap]');
      const piiVisibilityToggle = document.querySelector('[data-toggle-pii-visibility]');
      const piiAddForm = document.querySelector('[data-pii-add-form]');
      const piiAddTypeInput = document.querySelector('[data-pii-add-type]');
      const piiAddValueInput = document.querySelector('[data-pii-add-value]');
      const activeProgress = document.querySelector('[data-session-progress]');
      const micStatus = document.querySelector('[data-mic-status]');
      const deepgramInterim = document.querySelector('[data-deepgram-interim]');
      const micTimer = document.querySelector('[data-mic-timer]');
      const micVisualizer = document.querySelector('[data-mic-visualizer]');
      const silencePrompt = document.querySelector('[data-vad-silence-prompt]');
      const silencePromptDismiss = document.querySelector('[data-vad-silence-prompt-dismiss]');
      const dictationMicStatus = document.querySelector('[data-dictation-mic-status]');
      const dictationMicTimer = document.querySelector('[data-dictation-mic-timer]');
      const dictationMicVisualizer = document.querySelector('[data-dictation-mic-visualizer]');
      const dictationVisualizer = createMicVisualizer(dictationMicVisualizer);
      const dictationLiveToggleButton = document.querySelector('[data-dictation-live-toggle]');
      const dictationLiveTail = document.querySelector('[data-dictation-live-tail]');
      const dictationLiveConfirmed = document.querySelector('[data-dictation-live-confirmed]');
      const dictationLiveInterim = document.querySelector('[data-dictation-live-interim]');
      const dictationLiveFailure = document.querySelector('[data-dictation-live-failure]');
      const dictationLiveUseConfirmedButton = document.querySelector('[data-dictation-live-use-confirmed]');
      const dictationLiveDiscardButton = document.querySelector('[data-dictation-live-discard]');
      const dictationSessionProgress = document.querySelector('[data-dictation-session-progress]');
      const dictationCombinedInput = document.querySelector('[data-dictation-combined-input]');
      const dictationWordCount = document.querySelector('[data-dictation-word-count]');
      const updateDictationWordCount = () => {
        if (!dictationWordCount || !dictationCombinedInput) return;
        const words = `${dictationCombinedInput.value} ${dictationLivePreview.confirmedText}`.trim().match(/\S+/g)?.length || 0;
        dictationWordCount.textContent = `${words} ${words === 1 ? 'word' : 'words'}`;
      };
      dictationCombinedInput?.addEventListener('input', updateDictationWordCount);
      updateDictationWordCount();
      const dictationProvenance = document.querySelector('[data-dictation-provenance]');
      const dictationModal = document.querySelector('[data-dictation-modal]');
      const dictationModalCloseButtons = [...document.querySelectorAll('[data-dictation-modal-close]')];
      const dictationPauseRecordingButton = document.querySelector('[data-dictation-pause-recording]');
      const dictationPauseRecordingIcon = document.querySelector('[data-dictation-pause-recording-icon]');
      const dictationCancelButton = document.querySelector('[data-dictation-cancel]');
      const dictationSaveButton = document.querySelector('[data-dictation-save]');
      const dictationSaveGenerateButton = document.querySelector('[data-dictation-save-generate]');
      const dictationSaveGenerateLabel = document.querySelector('[data-dictation-save-generate-label]');
      const dictationTemplateSelect = document.querySelector('[data-dictation-template-select]');
      const dictationCompact = document.querySelector('[data-dictation-compact]');
      const dictationCompactBody = document.querySelector('[data-dictation-compact-body]');
      const dictationCompactEdit = document.querySelector('[data-dictation-compact-edit]');
      const dictationCompactMore = document.querySelector('[data-dictation-compact-more]');
      const transcriptReviewGrid = document.querySelector('[data-transcript-review-grid]');
      const dictationCta = document.querySelector('[data-dictation-cta]');
      const dictationCtaStatus = document.querySelector('[data-dictation-cta-status]');
      const flashWrap = document.querySelector('[data-flash-wrap]');
      const flashBanner = document.querySelector('[data-flash]');
      const splitOperationStatus = document.querySelector('[data-split-operation-status]');
      const latestGeneratedOutput = document.querySelector('[data-latest-generated-output]');
      const noteCheckStatus = document.querySelector('[data-note-check-status]');
      const noteEditorToolbar = document.querySelector('[data-note-editor-toolbar]');
      const generatedFreeformPanel = document.querySelector('[data-generated-freeform-panel]');
      const generatedFreeformRows = document.querySelector('[data-generated-freeform-rows]');
      const generatedStructuredPanel = document.querySelector('[data-generated-structured-panel]');
      const generatedStructuredSections = document.querySelector('[data-generated-structured-sections]');
      const latestFollowupOutput = document.querySelector('[data-latest-followup-output]');
      const followupOutputTitle = document.querySelector('[data-followup-output-title]');
      const followupOutputSubtitle = document.querySelector('[data-followup-output-subtitle]');
      const noteSelectorWrap = document.querySelector('[data-note-selector-wrap]');
      const noteSelector = document.querySelector('[data-note-selector]');
      const noteSelectorCount = document.querySelector('[data-note-selector-count]');
      const noteSelectorScrollPrev = document.querySelector('[data-note-selector-scroll-prev]');
      const noteSelectorScrollNext = document.querySelector('[data-note-selector-scroll-next]');
      const followupSelectorWrap = document.querySelector('[data-followup-selector-wrap]');
      const followupSelector = document.querySelector('[data-followup-selector]');
      const followupSelectorCount = document.querySelector('[data-followup-selector-count]');
      const noteMeta = document.querySelector('[data-note-meta]');
      const followupMeta = document.querySelector('[data-followup-meta]');
      const followupHistory = document.querySelector('[data-followup-history]');
      const outputRedactionSlot = document.querySelector('[data-output-redaction-debug-slot]');
      const followupRedactionSlot = document.querySelector('[data-followup-redaction-debug-slot]');
      const outputLlmRequestSlot = document.querySelector('[data-output-llm-request-slot]');
      const copyStructuredLinesButton = document.querySelector('[data-copy-structured-lines]');
      const clearStructuredSelectionButton = document.querySelector('[data-clear-structured-selection]');
      const selectStructuredSelectionButton = document.querySelector('[data-select-structured-selection]');
      const structuredCopyStatus = document.querySelector('[data-structured-copy-status]');
      const copyTranscriptButton = document.querySelector('[data-copy-transcript]');
      const copyRedactedTranscriptButton = document.querySelector('[data-copy-redacted-transcript]');
      const tabActions = [...document.querySelectorAll('[data-tab-action]')];
      const templateModeBadge = document.querySelector('[data-selected-template-mode]');
      const sessionList = document.querySelector('[data-session-list]');
      const sessionListSentinel = document.querySelector('[data-session-list-sentinel]');
      const currentSessionLinks = () => sessionList ? [...sessionList.querySelectorAll('[data-session-link]')] : [];
      const currentSelectionBoxes = () => sessionList ? [...sessionList.querySelectorAll('[data-session-select]')] : [];
      const deleteButton = document.querySelector('[data-delete-selected]');
      const newSessionButton = document.querySelector('[data-new-session-button]');
      const uploadForm = document.querySelector('[data-upload-form]');
      const fileInput = document.querySelector('[data-audio-file-input]');
      const dictationFileInput = document.querySelector('[data-dictation-audio-file-input]');
      const retryIngestionForm = document.querySelector('[data-retry-ingestion-form]');
      const retryIngestionTrigger = document.querySelector('[data-retry-ingestion-trigger]');
      const retryTranscriptIdInput = document.querySelector('[data-retry-transcript-id]');
      const retryIngestionJobIdInput = document.querySelector('[data-retry-ingestion-job-id]');
      const retryIngestionExpired = document.querySelector('[data-retry-ingestion-expired]');
      const pendingAudioRetryRegion = document.querySelector('[data-pending-audio-retry-region]');
      const pendingAudioRetryMessage = document.querySelector('[data-pending-audio-retry-message]');
      const pendingAudioRetryButton = document.querySelector('[data-pending-audio-retry]');
      const pendingAudioDiscardButton = document.querySelector('[data-pending-audio-discard]');
      const deepgramGapRegion = document.querySelector('[data-deepgram-gap-region]');
      const deepgramGapMessage = document.querySelector('[data-deepgram-gap-message]');
      const deepgramGapRetryButton = document.querySelector('[data-deepgram-gap-retry]');
      const deepgramGapDiscardButton = document.querySelector('[data-deepgram-gap-discard]');
      const newSessionForm = document.querySelector('#new-session-form');
      const bulkDeleteForm = document.querySelector('#bulk-delete-sessions');
      const titleForm = document.querySelector('[data-transcript-title-form]');
      const renameTitleInput = document.querySelector('[data-transcript-title-input]');
        const generateOutputForm = document.querySelector('[data-generate-output-form]');
        const multipleProblemsToggle = document.querySelector('[data-multiple-problems-toggle]');
        const splitContinueOneNoteButton = document.querySelector('[data-split-continue-one-note]');
        const splitReviewContinueOneNoteButton = document.querySelector('[data-split-review-continue]');
      const generateOutputTemplateSelect = document.querySelector('[data-template-select]');
      const templatePickerButton = document.querySelector('[data-template-picker-button]');
      const templatePickerLabel = document.querySelector('[data-template-picker-label]');
      const templatePickerMode = document.querySelector('[data-template-picker-mode]');
      const templatePickerModal = document.querySelector('[data-template-picker-modal]');
      const templatePickerOptions = [...document.querySelectorAll('[data-template-picker-option]')];
      const templatePickerCloseButtons = [...document.querySelectorAll('[data-template-picker-close]')];
      const templatePickerSearch = document.querySelector('[data-template-picker-search]');
      const templatePickerClear = document.querySelector('[data-template-picker-clear]');
      const templatePickerResults = document.querySelector('[data-template-picker-results]');
      const templatePickerActionButtons = [...document.querySelectorAll('[data-template-picker-generate]')];
      const templatePickerEditLinks = [...document.querySelectorAll('[data-template-picker-edit]')];
      let templatePickerOpener = null;
      let templatePickerInertState = [];
      let templatePickerAnimationToken = 0;
      let templatePickerCloseTimer = null;
      let templatePickerActionInFlight = false;
      let templatePickerSelectionInFlight = false;
      let templateChangeInFlight = null;
      let templateChangeTargetId = null;
      const templateSuggestionRegion = document.querySelector('[data-template-suggestion]');
      const templateSuggestionMessage = document.querySelector('[data-template-suggestion-message]');
      const templateSuggestionUse = document.querySelector('[data-template-suggestion-use]');
      const templateSuggestionDismiss = document.querySelector('[data-template-suggestion-dismiss]');
      const generateFollowupForm = document.querySelector('[data-generate-followup-form]');
      const generateFollowupTrigger = document.querySelector('[data-generate-followup-trigger]');
      const runQuickActionForm = document.querySelector('[data-run-quick-action-form]');
      const runQuickActionSelect = document.querySelector('[data-quick-action-select]');
      const runQuickActionTrigger = document.querySelector('[data-run-quick-action-trigger]');
      const quickActionContextInput = document.querySelector('[data-quick-action-context-input]');
      const quickActionCombobox = document.querySelector('[data-quick-action-combobox]');
      const quickActionComboboxToggle = document.querySelector('[data-quick-action-combobox-toggle]');
      const quickActionComboboxLabel = document.querySelector('[data-quick-action-combobox-label]');
      const quickActionComboboxPanel = document.querySelector('[data-quick-action-combobox-panel]');
      const quickActionOptions = [...document.querySelectorAll('[data-quick-action-option]')];
      const quickActionNoResults = document.querySelector('[data-quick-action-no-results]');
      const quickActionSearchInput = document.querySelector('[data-quick-action-search]');
      const quickActionContextRecordButton = document.querySelector('[data-quick-action-context-record]');
      const quickActionContextRecordLabel = document.querySelector('[data-quick-action-context-record-label]');
      const quickActionContextStatus = document.querySelector('[data-quick-action-context-status]');
      const contextCharCount = document.querySelector('[data-context-char-count]');
      const clearQuickActionButton = document.querySelector('[data-clear-quick-action]');
      const copyLatestFollowupButton = document.querySelector('[data-copy-latest-followup]');
      const deleteLatestFollowupButton = document.querySelector('[data-followup-delete-latest]');
      const regenerateLatestFollowupButton = document.querySelector('[data-followup-regenerate-latest]');
      const followupGenerateLabel = document.querySelector('[data-followup-generate-label]');
      const followupWorkspace = document.querySelector('[data-followup-workspace]');
      const followupHistoryRail = document.querySelector('[data-followup-history-rail]');
      const followupHistoryToggle = document.querySelector('[data-followup-history-toggle]');
      const followupHistoryOpenButton = document.querySelector('[data-followup-history-open]');
      const followupHistoryScrim = document.querySelector('[data-followup-history-scrim]');
      const followupHistorySearch = document.querySelector('[data-followup-history-search]');
      const followupHistoryNoResults = document.querySelector('[data-followup-history-no-results]');
      const audioActionTrigger = document.querySelector('[data-audio-action-trigger]');
      const dictationAudioActionTrigger = document.querySelector('[data-dictation-audio-action-trigger]');
      const recordingModeSelect = document.querySelector('[data-recording-mode-select]');
      const recordingModeDropdown = document.querySelector('[data-record-mode-dropdown]');
      const recordingModeOptions = [...document.querySelectorAll('[data-record-mode-menu] [data-mode]')];
      const recordToggleButton = document.querySelector('[data-record-toggle]');
      const recordToggleLabel = document.querySelector('[data-record-toggle-label]');
      const getRecordToggleIcon = () => document.querySelector('[data-record-toggle-icon]');
      const consultBoundaryModal = document.querySelector('[data-consult-boundary-modal]');
      const consultBoundaryStartButton = document.querySelector('[data-consult-boundary-start]');
      const consultBoundaryNewButton = document.querySelector('[data-consult-boundary-new]');
      const consultBoundaryCancelButtons = [...document.querySelectorAll('[data-consult-boundary-cancel]')];
      const dictationRecordToggleButton = document.querySelector('[data-dictation-record-toggle]');
      const dictationRecordToggleLabel = document.querySelector('[data-dictation-record-toggle-label]');
      const dictationRecordToggleIcon = document.querySelector('[data-dictation-record-toggle-icon]');
      const dictationRetryTranscriptionButton = document.querySelector('[data-dictation-retry-transcription]');
      const localBusyProtected = [...document.querySelectorAll('[data-local-busy-protected]')];
      const newSessionControls = [newSessionButton].filter(Boolean);
      const guideStartButtons = [...document.querySelectorAll('[data-start-guide]')];
      const tourOverlay = document.querySelector('[data-tour-overlay]');
      const tourHighlight = document.querySelector('[data-tour-highlight]');
      const tourCard = document.querySelector('[data-tour-card]');
      const tourTitle = document.querySelector('[data-tour-title]');
      const tourBody = document.querySelector('[data-tour-body]');
      const tourProgress = document.querySelector('[data-tour-progress]');
      const tourBackButton = document.querySelector('[data-tour-back]');
      const tourNextButton = document.querySelector('[data-tour-next]');
      const tourCloseButtons = [...document.querySelectorAll('[data-tour-close], [data-tour-close-button]')];

      selectedNoteDocumentId = latestGeneratedOutput?.dataset.latestGeneratedId || null;
      selectedFollowupDocumentId = latestFollowupOutput?.dataset.latestFollowupId || null;
      const initialNoteRenderMode = latestGeneratedOutput?.dataset.latestGeneratedMode || '';
      const initialNoteRenderPreserver = createInitialNoteRenderPreserver({
        targetId: selectedNoteDocumentId,
        documentMode: initialNoteRenderMode,
        kind: latestGeneratedOutput?.dataset.latestGeneratedKind || (selectedNoteDocumentId ? 'generated_note' : ''),
        status: latestGeneratedOutput?.dataset.latestGeneratedStatus || '',
        updatedAt: latestGeneratedOutput?.dataset.latestGeneratedUpdatedAt || '',
        hasEditorDom: Boolean(
          selectedNoteDocumentId
          && (
            (
              initialNoteRenderMode === 'freeform'
              && !generatedFreeformPanel?.hidden
              && generatedFreeformRows?.querySelector('[data-freeform-note-row]')
            )
            || (
              initialNoteRenderMode === 'structured'
              && !generatedStructuredPanel?.hidden
              && generatedStructuredSections?.querySelector('[data-structured-statement-row]')
            )
          )
        ),
      });

      let currentTranscriptTitle = (renameTitleInput?.value || '').trim();
      let captureController = null;
      let telehealthUi = null;
      let localStatusLabel = null;
      let micIssue = null;
      let dictationModalOpener = null;
      let lastRenderedTranscriptId = transcriptId || null;
      let statusDetailsVisible = false;
let statusDetailsHideTimer = null;
      let structuredEditor = null;
      let sessionRailItems = [];
      let sessionRailNextCursor = null;
      let sessionRailHasMore = false;
      let sessionRailLoading = false;
      let sessionRailPaginationStarted = false;
      const sessionRailPageSize = 12;
      let sessionRailRenderVersion = 0;
      let sessionRailTranscriptToReveal = null;
      let lastSessionRailRegionSignature = null;
      let lastPiiRegionSignature = null;
      let lastDictationRegionSignature = null;
      let lastNoteRegionSignature = null;
      let lastFollowupRegionSignature = null;
      let hasAppliedInitialWorkspacePayload = false;
      let hasBoundTranscriptDraftSource = false;
      const workspaceFetchesByEndpoint = new Map();
      let workspaceRefreshBurstTimeoutIds = [];
      let splitReviewController = null;
       let splitAnalysisRestorationPoller = null;
       let splitGenerateController = null;
       let splitPartialActionsController = null;
      let workspaceFetchCoordinator = null;
      let consultationSplittingEnabled = Boolean(bootstrap.consultationSplittingEnabled);
      let consultationSplittingAvailable = Boolean(bootstrap.consultationSplittingAvailable);
      let multipleProblemsSavePending = false;
      let multipleProblemsController = null;
      let latestSplitAnalysis = null;
      let latestSplitIntent = null;
      let latestSplitBatch = null;
      let splitPlaceholderState = null;
      let splitBatchFallbackState = null;
      const splitCreateEnabled = () => isConsultationSplitCreateEnabled({
        workspaceEnabled: consultationSplittingEnabled,
        capabilityAvailable: consultationSplittingAvailable,
        multipleProblemsMarked: multipleProblemsController?.isMarked?.(),
      });
      const isTemplatePickerDirectGenerationAvailable = () => !splitCreateEnabled() && !multipleProblemsSavePending;
      const syncTemplatePickerDirectGenerationVisibility = () => {
        const available = isTemplatePickerDirectGenerationAvailable();
        templatePickerActionButtons.forEach((button) => { button.hidden = !available; });
      };
      const splitSuggestionReadiness = () => {
        if (!transcriptId) return { ready: false, message: 'Open a consultation before reviewing problems.' };
        if (isConsultationCaptureActive() || currentTranscriptStatus === 'recording') {
          return { ready: false, message: 'Stop the consultation recording before suggesting problems.' };
        }
        if (['starting', 'recording', 'paused', 'transcribing'].includes(dictationRecordingState) || dictationPendingAudioBlob || dictationUiBusy) {
          return { ready: false, message: 'Finish post-consultation dictation before suggesting problems.' };
        }
        if (['queued', 'processing'].includes(latestIngestionJobStatus || '')
          || ['queued', 'transcribing', 'processing', 'uploading'].includes(currentTranscriptStatus || '')) {
          return { ready: false, message: 'Wait for transcription to finish before suggesting problems.' };
        }
        if (!hasLlmSelection) return { ready: false, message: 'Choose a writing assistant before suggesting problems.' };
        if (!hasSelectableOptions(generateOutputTemplateSelect) || !generateOutputTemplateSelect?.value) {
          return { ready: false, message: 'Choose an available template before suggesting problems.' };
        }
        if (!(readActiveDraftText().trim() || workingNoteHasContent() || hasDictationContent())) {
          return { ready: false, message: 'Add transcript text, a Working note, or dictation before suggesting problems.' };
        }
        return { ready: true, message: '' };
      };
      const syncSplitSuggestionReadiness = () => {
        const readiness = splitSuggestionReadiness();
        splitReviewController?.updateSuggestionReadiness?.({
          nextCapabilityAvailable: consultationSplittingAvailable,
          nextSourceReady: readiness.ready,
          nextSourceReadinessMessage: readiness.message,
        });
      };
      const renderRestoredSplitOperationStatus = (workspace) => {
        if (
          !splitOperationStatus
          || splitGenerateController?.getOperation?.()
          || splitOperationStatus.dataset.statusSource === 'operation'
        ) return;
        const intent = workspace?.consultation_split_intent;
        const analysis = workspace?.consultation_split_analysis;
        const draft = workspace?.consultation_split_draft;
        let message = '';
        const exactAnalysis = Boolean(intent?.analysis_id && intent.analysis_id === analysis?.analysis_id);
        if (intent?.manual_review_requested && intent.status === 'analysis_pending' && exactAnalysis) {
          if (['queued', 'processing'].includes(analysis?.status || '')) {
            message = 'Suggested problems are being prepared. This request is saved and will continue if you leave this page.';
          } else if (draft?.status === 'active' && draft.analysis_id === analysis?.analysis_id) {
            message = 'Suggested problems are ready for review. Open Review problems to review them.';
          } else if (['ready', 'not_required'].includes(analysis?.status || '')) {
            message = 'Preparing your problem review. This accepted request is saved and will continue if you leave this page.';
          }
        }
        if (message || splitOperationStatus.dataset.statusSource === 'restored') {
          splitOperationStatus.textContent = message;
          splitOperationStatus.hidden = !message;
          splitOperationStatus.dataset.statusKind = message ? 'progress' : '';
          splitOperationStatus.dataset.statusSource = message ? 'restored' : '';
        }
      };
      const splitBatchInFlightStatuses = new Set(['generation_queued', 'generating', 'verifying']);
      const splitBatchTerminalStatuses = new Set(['ready', 'partially_ready', 'completed_partial', 'failed']);
      const protectedInitialDisabled = new Map(localBusyProtected.map((button) => [button, button.disabled]));
      const liveVadBundleVersion = '0.0.29';
      const liveVadModel = 'v5';
      const liveVadAssetBasePath = `/static/vendor/vad-web/${liveVadBundleVersion}/`;
      const liveVadOnnxBasePath = '/static/vendor/onnxruntime-web/1.22.0/';
      const liveVadSampleRate = 16000;
      const livePreRollMs = 800;
      const livePostRollTrimMs = 1000;
      const liveSilenceThresholdMs = 2000;
      const liveMaxChunkMs = 30000;
      const liveMinChunkMs = 400;
      const liveChunkOverlapMs = 800;
      const liveChunkUploadMinIntervalMs = 1100;
      const liveChunkRateLimitRetryMs = 1200;
      const liveRestartDelayMs = 150;
      const batchVadPreRollMs = 800;
      const batchVadSilenceThresholdMs = 1200;
      const batchVadTrailingBufferMs = 350;
      const batchRolloverMaxDurationMs = 12 * 60 * 1000;
      const batchRolloverMaxBytes = 22 * 1024 * 1024;
      const batchRolloverConflictRetryMs = 5000;
      const STALE_CONSULT_RECORDING_WARNING_MS = 30000;
      const structuredSectionDefinitions = bootstrap.emisSections;

      let currentAssistantTab = bootstrap.activeTab;
      const paneStorageKey = 'openscribe-glm2-pane-state';
      const splitRatioStorageKey = 'openscribe-glm2-split-ratio';
      const dictationNudgeStoragePrefix = 'openscribe:dictation-nudge:';
      const initialPaneState = window.localStorage.getItem(paneStorageKey) || shell?.dataset.layoutState || 'normal';
      const initialSplitRatio = Number.parseFloat(window.localStorage.getItem(splitRatioStorageKey) || '');
      let lastSelectedOutputTemplateId = generateOutputTemplateSelect?.value || '';

      const friendlyModeLabel = (mode) => mode === 'live_chunked' ? 'live capture' : 'recorded upload';
      const refreshIcons = (root) => {
        window.refreshLucideIcons?.(root);
      };

      const markNoteEditorDirty = () => {
        const targetId = currentRenderedNoteTargetId();
        if (!noteEditorDirty || dirtyNoteTargetId !== targetId) {
          const renderedUpdatedAt = currentNoteUpdatedAt(targetId);
          dirtyNoteExpectedUpdatedAt = captureNoteDirtyBaseline({
            currentUpdatedAt: renderedUpdatedAt ?? '',
            currentUpdatedAtAvailable: renderedUpdatedAt !== null,
            workingNoteUpdatedAt: activeWorkingNote?.updated_at || '',
            isWorkingNote: isWorkingNoteTargetId(targetId),
          });
          dirtyNoteExpectedRevision = isWorkingNoteTargetId(targetId)
            ? currentNoteRevision(targetId)
            : null;
        }
        noteEditorDirty = true;
        dirtyNoteTargetId = targetId;
        dirtyNoteMode = currentRenderedNoteMode();
        noteEditVersion += 1;
        noteAutosave.markDirty();
      };

      const clearNoteEditorDirty = () => {
        noteEditorDirty = false;
        dirtyNoteTargetId = null;
        dirtyNoteMode = null;
        clearNoteDirtyBaseline();
        noteSaveConflictShown = false;
      };

      const clearNoteDirtyBaseline = () => {
        dirtyNoteExpectedUpdatedAt = null;
        dirtyNoteExpectedRevision = null;
      };

      const markFollowupEditorDirty = () => {
        followupEditorDirty = true;
        dirtyFollowupDocumentId = latestFollowupOutput?.dataset.latestFollowupId || selectedFollowupDocumentId || '';
        followupEditVersion += 1;
        scheduleFollowupAutosave();
      };

      const clearFollowupEditorDirty = () => {
        followupEditorDirty = false;
        dirtyFollowupDocumentId = null;
        followupSaveConflictShown = false;
      };

      const currentRenderedNoteTargetId = () => latestGeneratedOutput?.dataset?.latestGeneratedId || '';

      const currentRenderedNoteMode = () => latestGeneratedOutput?.dataset?.latestGeneratedMode || selectedWorkingNoteMode();

      const isNoteEditorFocused = () => {
        const activeElement = document.activeElement;
        return activeElement instanceof HTMLElement
          && Boolean(activeElement.closest('[data-generated-structured-panel], [data-generated-freeform-panel]'));
      };

      const hasPendingGeneratedNoteEdits = () => {
        const currentTargetId = currentRenderedNoteTargetId();
        return Boolean(workingNoteClearAttempts.pending || workingNoteSaveAttempts.pending)
          || Boolean(noteEditorDirty && currentTargetId && dirtyNoteTargetId === currentTargetId);
      };

      let hydratedInitialNoteTargetId = null;
      const shouldPreserveNoteEditorRender = (
        nextSelectedNoteDocumentId = currentRenderedNoteTargetId(),
        nextSelectedNote = null,
      ) => {
        const currentTargetId = currentRenderedNoteTargetId();
        const targetDocumentId = nextSelectedNoteDocumentId || '';
        const preserveInitialRender = initialNoteRenderPreserver({
          targetId: targetDocumentId,
          documentMode: nextSelectedNote?.document_mode || '',
          kind: nextSelectedNote?.kind || (isWorkingNoteTargetId(targetDocumentId) ? 'working_note' : 'generated_note'),
          status: nextSelectedNote?.status || '',
          updatedAt: nextSelectedNote?.updated_at || '',
        });
        if (preserveInitialRender) {
          hydratedInitialNoteTargetId = targetDocumentId;
          return true;
        }
        if (noteEditorDirty) {
          return dirtyNoteTargetId === targetDocumentId;
        }
        return Boolean(isNoteEditorFocused() && currentTargetId === targetDocumentId);
      };
      const shouldInitializeHydratedNoteEditor = (document) => {
        const targetId = document?.id || '';
        if (!targetId || targetId !== hydratedInitialNoteTargetId) return false;
        hydratedInitialNoteTargetId = null;
        return true;
      };
      const currentNoteUpdatedAt = (targetId = currentRenderedNoteTargetId()) => {
        if (latestGeneratedOutput?.dataset?.latestGeneratedId !== targetId) return null;
        return latestGeneratedOutput.dataset.latestGeneratedUpdatedAt || '';
      };

      const currentNoteRevision = (targetId = currentRenderedNoteTargetId()) => {
        if (latestGeneratedOutput?.dataset?.latestGeneratedId !== targetId) return null;
        const rawRevision = latestGeneratedOutput.dataset.latestGeneratedRevision;
        if (rawRevision === undefined || rawRevision === null || rawRevision === '') return null;
        const revision = Number(rawRevision);
        return Number.isInteger(revision) && revision >= 0 ? revision : null;
      };

      const noteSaveExpectedUpdatedAtForTarget = (targetId) => {
        const renderedUpdatedAt = currentNoteUpdatedAt(targetId);
        return noteBaselineForSave({
          targetId,
          noteEditorDirty,
          dirtyNoteTargetId,
          dirtyNoteExpectedUpdatedAt,
          currentUpdatedAt: renderedUpdatedAt ?? '',
          currentUpdatedAtAvailable: renderedUpdatedAt !== null,
          workingNoteUpdatedAt: activeWorkingNote?.updated_at || '',
          isWorkingNoteTarget: isWorkingNoteTargetId,
        });
      };

      const currentRenderedFollowupDocumentId = () => latestFollowupOutput?.dataset?.latestFollowupId || '';

      const hasPendingGeneratedFollowupEdits = () => {
        const currentDocumentId = currentRenderedFollowupDocumentId();
        return Boolean(followupEditorDirty && currentDocumentId && dirtyFollowupDocumentId === currentDocumentId);
      };

      const shouldPreserveFollowupEditorRender = (nextSelectedFollowupDocumentId = currentRenderedFollowupDocumentId()) => {
        const currentDocumentId = currentRenderedFollowupDocumentId();
        const targetDocumentId = nextSelectedFollowupDocumentId || '';
        if (followupEditorDirty) {
          return dirtyFollowupDocumentId === targetDocumentId;
        }
        return Boolean(currentDocumentId === targetDocumentId && document.activeElement?.closest?.('[data-latest-followup-output], [data-followup-output-title]'));
      };

      const buildNoteSaveRequest = ({ workingNoteTranscriptId = transcriptId } = {}) => {
        const targetId = currentRenderedNoteTargetId();
        if (isWorkingNoteTargetId(targetId)) {
          const mode = dirtyNoteMode || currentRenderedNoteMode();
          const serializedEditor = structuredEditor?.serializeCurrentNoteEditor?.({
            mode,
          }) || { mode };
          const expectedUpdatedAt = noteSaveExpectedUpdatedAtForTarget(targetId);
          return {
            targetId,
            kind: 'working_note',
            endpoint: `/api/v1/transcripts/${workingNoteTranscriptId}/working-note`,
            payload: buildWorkingNotePayload(serializedEditor, expectedUpdatedAt),
          };
        }
        const generatedDocumentId = latestGeneratedOutput?.dataset?.latestGeneratedId || selectedNoteDocumentId || '';
        const mode = latestGeneratedOutput?.dataset?.latestGeneratedMode || '';
        const expectedUpdatedAt = noteSaveExpectedUpdatedAtForTarget(generatedDocumentId);
        if (!generatedDocumentId || !expectedUpdatedAt || (mode !== 'structured' && mode !== 'freeform')) {
          return null;
        }
        if (mode === 'structured') {
          const serializedEditor = structuredEditor?.serializeCurrentNoteEditor?.({ mode: 'structured' }) || { mode: 'structured', sections: [] };
          return {
            targetId: generatedDocumentId,
            kind: 'generated_note',
            generatedDocumentId,
            endpoint: `/api/v1/generated-documents/${generatedDocumentId}`,
            payload: {
              expected_updated_at: expectedUpdatedAt,
              edited_output_text: '',
              sections: serializedEditor.sections || [],
            },
          };
        }
        const serializedEditor = structuredEditor?.serializeCurrentNoteEditor?.({ mode: 'freeform' }) || { mode: 'freeform', edited_output_text: '' };
        return {
          targetId: generatedDocumentId,
          kind: 'generated_note',
          generatedDocumentId,
          endpoint: `/api/v1/generated-documents/${generatedDocumentId}`,
          payload: {
            expected_updated_at: expectedUpdatedAt,
            edited_output_text: serializedEditor.edited_output_text || '',
            sections: [],
          },
        };
      };

      const currentFollowupUpdatedAt = () => latestFollowupOutput?.dataset?.latestFollowupUpdatedAt || '';

      const buildFollowupSavePayload = () => {
        const generatedDocumentId = latestFollowupOutput?.dataset?.latestFollowupId || selectedFollowupDocumentId || '';
        const expectedUpdatedAt = currentFollowupUpdatedAt();
        const titleInput = document.querySelector('[data-followup-title-input]');
        const bodyInput = document.querySelector('[data-followup-body-input]');
        if (!generatedDocumentId || !expectedUpdatedAt || !bodyInput) {
          return null;
        }
        return {
          generatedDocumentId,
          payload: {
            expected_updated_at: expectedUpdatedAt,
            title: titleInput?.value || '',
            edited_output_text: bodyInput.value || '',
            sections: [],
          },
        };
      };

      const syncRecordingModeControl = (mode = activeIngestionMode) => {
        if (!recordingModeSelect) return;
        recordingModeSelect.value = mode === 'live_chunked' ? 'live_chunked' : 'whole_file';
      };

      const layoutController = createTranscribeLayout({
        dom: {
          dividerGrip,
          paneToggles,
          panels,
          shell,
          splitWorkspace,
          tabActions,
          triggers,
        },
        getCurrentAssistantTab: () => currentAssistantTab,
        setCurrentAssistantTab: (value) => {
          currentAssistantTab = value;
        },
        getTranscriptId: () => transcriptId,
        paneStorageKey,
        splitRatioStorageKey,
        initialPaneState,
        initialSplitRatio,
      });
      const setTab = layoutController.setTab;

      const showFlash = (message, kind = 'success') => {
        if (flashWrap) {
          flashWrap.hidden = true;
        }
        if (flashBanner) {
          flashBanner.hidden = true;
          flashBanner.textContent = message || '';
          flashBanner.classList.remove('success', 'error', 'warning', 'info');
          flashBanner.classList.add(['error', 'warning', 'info'].includes(kind) ? kind : 'success');
        }
        if (message) {
          window.showToast?.(message, kind);
        }
      };

      const parseErrorResponse = async (response, fallback) => {
        try {
          const payload = await response.json();
          return {
            code: payload?.error?.code || null,
            message: payload?.error?.message || fallback,
            details: payload?.error?.details || null,
          };
        } catch (_) {
          return { code: null, message: fallback, details: null };
        }
      };

      const parseErrorMessage = async (response, fallback) => (
        await parseErrorResponse(response, fallback)
      ).message;

      const showCopyToast = () => {
        window.showToast?.('Copied', 'success', 2000);
      };

      const persistUserAppPreferences = async (patch) => {
        const nextPreferences = {
          favorite_quick_action_ids: Array.isArray(userAppPreferences.favorite_quick_action_ids) ? userAppPreferences.favorite_quick_action_ids : [],
          favorite_template_ids: Array.isArray(userAppPreferences.favorite_template_ids) ? userAppPreferences.favorite_template_ids : [],
          default_quick_action_id: userAppPreferences.default_quick_action_id || null,
          default_template_id: userAppPreferences.default_template_id || null,
          template_suggestions_enabled: userAppPreferences.template_suggestions_enabled !== false,
          split_consultations_into_separate_notes: userAppPreferences.split_consultations_into_separate_notes === true,
          llm_detail_level: userAppPreferences.llm_detail_level || null,
          note_generation_length: userAppPreferences.note_generation_length || null,
          preferred_recording_mode: userAppPreferences.preferred_recording_mode || null,
          preferred_transcribe_tab: userAppPreferences.preferred_transcribe_tab || null,
          diarization_enabled: userAppPreferences.diarization_enabled === true,
          diarization_warning_acknowledged: userAppPreferences.diarization_warning_acknowledged === true,
          show_telehealth_control: userAppPreferences.show_telehealth_control !== false,
          telehealth_guidance_acknowledged: userAppPreferences.telehealth_guidance_acknowledged === true,
          ...patch,
        };
        const response = await csrfFetch('/api/v1/app-preferences', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(nextPreferences),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not save your workspace preferences.'));
        }
        userAppPreferences = await response.json();
        const newSessionModeInput = document.querySelector('#new-session-form input[name="ingestion_mode"]');
        if (newSessionModeInput && userAppPreferences.preferred_recording_mode) {
          newSessionModeInput.value = userAppPreferences.preferred_recording_mode;
        }
        return userAppPreferences;
      };

      const persistDictationExplicitly = async ({ targetTranscriptId = transcriptId } = {}) => {
        if (dictationSaveInFlight) {
          return dictationSaveInFlight;
        }
        if (!targetTranscriptId || !dictationCombinedInput) {
          return null;
        }
        const combinedText = dictationCombinedInput.value;
        dictationSaveInFlight = (async () => {
          try {
            const response = await csrfFetch(`/api/v1/transcripts/${targetTranscriptId}/post-consultation-dictation`, {
              method: 'PATCH',
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ combined_text: combinedText }),
            });
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, 'Could not save dictation.'));
            }
            const savedDictation = await response.json();
            if (transcriptId !== targetTranscriptId) return savedDictation;
            lastSavedDictationText = savedDictation.effective_text || '';
            dictationDirty = false;
            renderDictation(savedDictation);
            return savedDictation;
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not save dictation.', 'error');
            return null;
          } finally {
            dictationSaveInFlight = null;
          }
        })();
        return dictationSaveInFlight;
      };

      const persistNoteEditsSilently = async ({ keepalive = false, targetTranscriptId = transcriptId } = {}) => {
        if (workingNoteClearAttempts.pending) return null;
        if (!noteEditorDirty && !workingNoteSaveAttempts.pending) {
          return null;
        }
        if (!workingNoteSaveAttempts.pending && discardEmptyWorkingNoteDraft()) {
          return { kind: 'working_note_empty_draft_discarded' };
        }
        let saveRequest = buildNoteSaveRequest({ workingNoteTranscriptId: targetTranscriptId });
        const pendingAttempt = workingNoteSaveAttempts.pending;
        if (!pendingAttempt && saveRequest?.kind === 'working_note' && noteSaveConflictShown) return null;
        if (pendingAttempt) {
          if (pendingAttempt.transcriptId !== targetTranscriptId) return null;
          saveRequest = { kind: 'working_note', targetId: pendingAttempt.targetId, endpoint: pendingAttempt.endpoint };
        }
        if (!saveRequest) return null;
        if (saveRequest.kind === 'working_note' && !targetTranscriptId) return null;
        let attempt = pendingAttempt;
        if (saveRequest.kind === 'working_note' && !attempt) {
          const expectedRevision = dirtyNoteTargetId === saveRequest.targetId
            ? dirtyNoteExpectedRevision
            : currentNoteRevision(saveRequest.targetId);
          if (!Number.isInteger(expectedRevision) || expectedRevision < 0) {
            showFlash('The working note revision is unavailable. Refresh before saving.', 'error');
            return null;
          }
          let operationId;
          try {
            operationId = newWorkingNoteOperationId();
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Secure operation IDs are unavailable.', 'error');
            return null;
          }
          attempt = workingNoteSaveAttempts.prepare({
            endpoint: saveRequest.endpoint,
            payload: saveRequest.payload,
            expectedRevision,
            editVersion: noteEditVersion,
            operationId,
            targetId: saveRequest.targetId,
            transcriptId: targetTranscriptId,
          });
        }
        const requestVersion = attempt?.editVersion ?? noteEditVersion;
        try {
            const request = (frozenAttempt) => csrfFetch(frozenAttempt.endpoint, {
              method: frozenAttempt.method,
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              keepalive,
              body: frozenAttempt.body,
            });
            const outcome = saveRequest.kind === 'working_note'
              ? await workingNoteSaveAttempts.transmit(attempt, request)
              : null;
            if (saveRequest.kind === 'working_note' && workingNoteSaveAttempts.pending !== attempt) return null;
            const response = saveRequest.kind === 'working_note'
              ? outcome.response
              : await csrfFetch(saveRequest.endpoint, {
                method: 'PATCH',
                credentials: 'include',
                headers: { 'Content-Type': 'application/json' },
                keepalive,
                body: JSON.stringify(saveRequest.payload),
              });
            if (saveRequest.kind === 'working_note' && outcome.kind === 'uncertain') {
              throw new Error('The working note save could not be confirmed. It will be retried before later edits.');
            }
            if (saveRequest.kind === 'working_note' && outcome.kind === 'rejected' && response.status !== 409) {
              workingNoteSaveAttempts.reject(attempt);
            }
            if (response.status === 409) {
              if (saveRequest.kind === 'working_note') workingNoteSaveAttempts.reject(attempt);
              if (!noteSaveConflictShown) {
                noteSaveConflictShown = true;
                showFlash('Note changed elsewhere. Your edits remain here but are not saved. Copy any unsaved edits before reloading.', 'error');
              }
              return null;
            }
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, 'Could not save note edits.'));
            }
            const savedDocument = saveRequest.kind === 'working_note' ? outcome.result : await response.json();
            if (saveRequest.kind === 'working_note') {
              workingNoteSaveAttempts.acknowledge(attempt);
              if (transcriptId !== attempt.transcriptId) return savedDocument;
              activeWorkingNote = savedDocument;
              noteSaveConflictShown = false;
              if (latestGeneratedOutput && currentRenderedNoteTargetId() === attempt.targetId) {
                latestGeneratedOutput.dataset.latestGeneratedUpdatedAt = savedDocument.updated_at || '';
                latestGeneratedOutput.dataset.latestGeneratedRevision = String(savedDocument.revision);
              }
              if (requestVersion === noteEditVersion && attempt.targetId === dirtyNoteTargetId) {
                clearNoteEditorDirty();
              } else if (attempt.targetId === dirtyNoteTargetId) {
                dirtyNoteExpectedUpdatedAt = savedDocument.updated_at || '';
                dirtyNoteExpectedRevision = savedDocument.revision;
              }
              if (requestVersion !== noteEditVersion && attempt.targetId === dirtyNoteTargetId) {
                noteAutosave.schedule({ immediate: true });
              }
              setWorkingNoteStatus(`Saved ${savedDocument.mode || selectedWorkingNoteMode()} working note`);
              if (!keepalive && !sessionRailItems.find((item) => item.id === attempt.transcriptId)?.has_saved_content) {
                void fetchWorkspace(attempt.transcriptId, { guardTranscriptId: attempt.transcriptId });
              }
              return savedDocument;
            }
            workspaceNoteDocuments = workspaceNoteDocuments.map((document) => (
              document.id === savedDocument.id ? savedDocument : document
            ));
            workspaceNoteHistoryDocuments = workspaceNoteHistoryDocuments.map((document) => (
              document.id === savedDocument.id ? savedDocument : document
            ));
            if (latestGeneratedOutput && savedDocument.id === (selectedNoteDocumentId || latestGeneratedOutput.dataset.latestGeneratedId || '')) {
              latestGeneratedOutput.dataset.latestGeneratedUpdatedAt = savedDocument.updated_at || '';
              latestGeneratedOutput.dataset.latestGeneratedStatus = savedDocument.status || '';
              latestGeneratedOutput.dataset.latestGeneratedMode = savedDocument.document_mode || '';
              latestGeneratedOutput.dataset.latestGeneratedId = savedDocument.id || '';
            }
            noteSaveConflictShown = false;
            if (requestVersion === noteEditVersion) {
              clearNoteEditorDirty();
            } else if (saveRequest.targetId === dirtyNoteTargetId) {
              dirtyNoteExpectedUpdatedAt = savedDocument.updated_at || '';
            }
            return savedDocument;
        } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not save note edits.', 'error');
            return null;
        }
      };

      const noteAutosave = createAutosaveController({
        save: ({ keepalive, targetTranscriptId: saveTranscriptId }) => persistNoteEditsSilently({ keepalive, targetTranscriptId: saveTranscriptId || transcriptId }),
        isDirty: () => noteEditorDirty,
      });

      const persistNoteEditsUntilDrained = async ({ keepalive = false, targetTranscriptId = transcriptId } = {}) => {
        if (workingNoteSaveAttempts.pending && !noteEditorDirty) {
          return persistNoteEditsSilently({ keepalive, targetTranscriptId });
        }
        return noteAutosave.flush({ keepalive, targetTranscriptId });
      };

      const persistFollowupEditsSilently = async ({ keepalive = false } = {}) => {
        if (followupSaveInFlight) {
          followupSaveQueued = true;
          return followupSaveInFlight;
        }
        if (!followupEditorDirty) {
          return null;
        }
        const saveRequest = buildFollowupSavePayload();
        if (!saveRequest) {
          return null;
        }
        const requestVersion = followupEditVersion;
        followupSaveInFlight = (async () => {
          try {
            const response = await csrfFetch(`/api/v1/generated-documents/${saveRequest.generatedDocumentId}`, {
              method: 'PATCH',
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              keepalive,
              body: JSON.stringify(saveRequest.payload),
            });
            if (response.status === 409) {
              followupSaveQueued = false;
              if (!followupSaveConflictShown) {
                followupSaveConflictShown = true;
                showFlash('Follow-up changed elsewhere. Reload before saving again.', 'error');
              }
              return null;
            }
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, 'Could not save follow-up edits.'));
            }
            const savedDocument = await response.json();
            workspaceFollowupDocuments = workspaceFollowupDocuments.map((document) => (
              document.id === savedDocument.id ? savedDocument : document
            ));
            if (latestFollowupOutput && savedDocument.id === (selectedFollowupDocumentId || latestFollowupOutput.dataset.latestFollowupId || '')) {
              latestFollowupOutput.dataset.latestFollowupUpdatedAt = savedDocument.updated_at || '';
              latestFollowupOutput.dataset.latestFollowupStatus = savedDocument.status || '';
              latestFollowupOutput.dataset.latestFollowupId = savedDocument.id || '';
            }
            followupSaveConflictShown = false;
            if (requestVersion === followupEditVersion) {
              clearFollowupEditorDirty();
            }
            renderSelectedFollowup?.({ preserveEditor: true });
            return savedDocument;
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not save follow-up edits.', 'error');
            return null;
          } finally {
            followupSaveInFlight = null;
            if (followupSaveQueued) {
              followupSaveQueued = false;
              scheduleFollowupAutosave({ immediate: true });
            }
          }
        })();
        return followupSaveInFlight;
      };

      const persistFollowupEditsUntilDrained = async ({ keepalive = false } = {}) => {
        let savedDocument = null;
        while (true) {
          if (followupSaveTimer) {
            window.clearTimeout(followupSaveTimer);
            followupSaveTimer = null;
          }
          if (followupSaveInFlight) {
            followupSaveQueued = true;
            savedDocument = await followupSaveInFlight;
            if (!savedDocument) return null;
            continue;
          }
          if (!followupEditorDirty) return savedDocument;
          savedDocument = await persistFollowupEditsSilently({ keepalive });
          if (!savedDocument) return null;
        }
      };

      const persistPendingEditorsBeforeWorkspaceSwitch = async () => {
        if (!(await flushTranscriptDraft())) return false;
        if (transcriptTurnsEditor?.dirty) {
          const savedTranscript = await transcriptTurnsEditor.flush({ keepalive: false });
          if (!savedTranscript && transcriptTurnsEditor.dirty) return false;
        }
        if (noteEditorDirty || noteAutosave.pending || workingNoteSaveAttempts.pending || workingNoteClearAttempts.pending) {
          const savedNote = await persistNoteEditsUntilDrained({ keepalive: false });
          if (!savedNote && (noteEditorDirty || workingNoteSaveAttempts.pending || workingNoteClearAttempts.pending)) return false;
        }
        if (followupEditorDirty || followupSaveInFlight) {
          const savedFollowup = await persistFollowupEditsUntilDrained({ keepalive: false });
          if (!savedFollowup && followupEditorDirty) return false;
        }
        return true;
      };

      function scheduleNoteAutosave({ immediate = false } = {}) {
        noteAutosave.schedule({ immediate });
      }

      function scheduleFollowupAutosave({ immediate = false } = {}) {
        if (followupSaveTimer) {
          window.clearTimeout(followupSaveTimer);
          followupSaveTimer = null;
        }
        if (!followupEditorDirty) {
          return;
        }
        followupSaveTimer = window.setTimeout(() => {
          followupSaveTimer = null;
          void persistFollowupEditsSilently();
        }, immediate ? 0 : 700);
      }

      const statusPriority = {
        'Transcription failed': 10,
        'Generation failed': 20,
        'Mic not detected': 30,
        'Mic blocked': 40,
        'Mic unavailable': 50,
        'Recording blocked': 60,
        'Speech issue': 70,
        'Generation unavailable': 80,
        'Redaction issue': 90,
        'Clinical NLP issue': 100,
        'Finalizing': 110,
        'Uploading': 120,
        'Sending chunk': 130,
        'Speech detected': 140,
        'Listening': 150,
        'Generating': 160,
        'Transcribing': 170,
        'Ready': 180,
        'Idle': 190,
      };

      const statusPillKind = (label) => {
        if (['Transcription failed', 'Generation failed'].includes(label)) return 'error';
        if (['Mic not detected', 'Mic blocked', 'Mic unavailable', 'Recording blocked'].includes(label)) return 'error';
        if (['Speech issue', 'Generation unavailable', 'Redaction issue', 'Clinical NLP issue'].includes(label)) return 'warning';
        if (['Finalizing', 'Uploading', 'Sending chunk', 'Speech detected', 'Listening', 'Generating', 'Transcribing'].includes(label)) return 'active';
        if (label === 'Ready') return 'ready';
        return 'idle';
      };

      const sentenceCaseStatus = (label) => {
        const value = String(label || 'idle').trim();
        if (!value) return 'Idle';
        return value.charAt(0).toUpperCase() + value.slice(1);
      };

      const ensureStatusDetailsUi = () => {
        if (!activeStatusPill) return null;
        activeStatusPill.tabIndex = 0;
        activeStatusPill.setAttribute('role', 'button');
        activeStatusPill.setAttribute('aria-haspopup', 'dialog');
        let badge = activeStatusPill.querySelector('[data-active-status-count]');
        if (!badge) {
          badge = document.createElement('span');
          badge.className = 'status-pill-count';
          badge.dataset.activeStatusCount = '';
          badge.hidden = true;
          activeStatusPill.appendChild(badge);
        }
        let details = activeStatusPill.querySelector('[data-active-status-details]');
        if (!details) {
          details = document.createElement('div');
          details.className = 'status-pill-details';
          details.dataset.activeStatusDetails = '';
          details.hidden = true;
    activeStatusPill.appendChild(details);
    details.addEventListener('mouseenter', () => { clearTimeout(statusDetailsHideTimer); showStatusDetails(true); });
    details.addEventListener('mouseleave', () => { statusDetailsHideTimer = setTimeout(() => showStatusDetails(false), 150); });
    activeStatusPill.addEventListener('mouseenter', () => { clearTimeout(statusDetailsHideTimer); showStatusDetails(true); });
    activeStatusPill.addEventListener('mouseleave', () => { statusDetailsHideTimer = setTimeout(() => showStatusDetails(false), 150); });
    activeStatusPill.addEventListener('focusin', () => { clearTimeout(statusDetailsHideTimer); showStatusDetails(true); });
    activeStatusPill.addEventListener('focusout', (event) => {
      if (!activeStatusPill.contains(event.relatedTarget)) {
        statusDetailsHideTimer = setTimeout(() => showStatusDetails(false), 150);
      }
    });
    activeStatusPill.addEventListener('click', (event) => {
      if (event.target instanceof HTMLElement && event.target.hasAttribute('data-stt-health-recheck')) return;
      clearTimeout(statusDetailsHideTimer);
      statusDetailsVisible = !statusDetailsVisible;
      showStatusDetails(statusDetailsVisible);
    });
    activeStatusPill.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      clearTimeout(statusDetailsHideTimer);
      statusDetailsVisible = !statusDetailsVisible;
      showStatusDetails(statusDetailsVisible);
    });
          document.addEventListener('click', (event) => {
            if (!statusDetailsVisible || !(event.target instanceof Node) || activeStatusPill.contains(event.target)) return;
            statusDetailsVisible = false;
            showStatusDetails(false);
          });
          details.addEventListener('click', (event) => {
            const trigger = event.target instanceof HTMLElement ? event.target.closest('[data-stt-health-recheck]') : null;
            if (!trigger) return;
            event.preventDefault();
            void recheckSttHealth(trigger);
          });
        }
        return { badge, details };
      };

      function showStatusDetails(show) {
        const details = activeStatusPill?.querySelector('[data-active-status-details]');
        if (!details) return;
        details.hidden = !show;
        activeStatusPill?.setAttribute('aria-expanded', show ? 'true' : 'false');
        statusDetailsVisible = show;
      }

      const pushStatusItem = (items, label, detail, severity = null) => {
        if (!label) return;
        items.push({
          label,
          detail: detail || label,
          severity: severity || statusPillKind(label),
          priority: statusPriority[label] || 500,
        });
      };

      const sttHealthNeedsAttention = () => {
        const status = String(sttHealth?.status || '').toLowerCase();
        if (status === 'unknown') return sttHealth?.checked === true;
        return ['warning', 'unavailable'].includes(status);
      };

      const buildStatusItems = () => {
        const items = [];
        if (latestIngestionJobStatus === 'failed' || currentTranscriptStatus === 'failed') {
          pushStatusItem(items, 'Transcription failed', latestIngestionErrorMessage || 'The last transcription attempt failed.');
        }
        if (workspaceNoteDocuments.some((document) => document.status === 'failed') || workspaceFollowupDocuments.some((document) => document.status === 'failed')) {
          pushStatusItem(items, 'Generation failed', 'Latest note or follow-up generation failed.');
        }
        if (micIssue) {
          pushStatusItem(items, micIssue.label, micIssue.detail);
        }
        if (transcriptId && activeIngestionMode && (!hasSttSelection || !sttAvailable)) {
          pushStatusItem(items, 'Recording blocked', sttStatusMessage || 'Speech service is not configured.');
        }
        if (transcriptId && hasSttSelection && sttAvailable && sttHealthNeedsAttention()) {
          pushStatusItem(items, 'Speech issue', sttHealth?.message || 'Speech service health is not reported.');
        }
        if (transcriptId && !hasLlmSelection && (readActiveDraftText().trim() || lastSavedDictationText.trim())) {
          pushStatusItem(items, 'Generation unavailable', 'Note generation is not configured.');
        }
        if (workspaceRedactionStatus?.status === 'failed') {
          const code = workspaceRedactionStatus?.error_code;
          pushStatusItem(items, 'Redaction issue', `Redaction check failed${code ? `: ${code}` : ''}.`);
        }
        if (workspaceClinicalNlpStatus?.status === 'failed') {
          const code = workspaceClinicalNlpStatus?.error_code;
          pushStatusItem(items, 'Clinical NLP issue', `Clinical NLP failed${code ? `: ${code}` : ''}.`);
        }
        const normalizedLocal = String(localStatusLabel || '').toLowerCase();
        const recordingActive = captureController?.isLiveCaptureUiActive?.() || captureController?.isCaptureUiActive?.();
        if (recordingActive === true || ['finalizing', 'stopping', 'uploading', 'sending chunk', 'speech detected', 'listening', 'recording'].includes(normalizedLocal)) {
          if (normalizedLocal.includes('final') || normalizedLocal.includes('stopping')) pushStatusItem(items, 'Finalizing', 'Live capture is finalizing.');
          else if (normalizedLocal.includes('uploading')) pushStatusItem(items, 'Uploading', 'Uploading audio.');
          else if (normalizedLocal.includes('sending')) pushStatusItem(items, 'Sending chunk', 'Sending live audio chunk.');
          else if (normalizedLocal.includes('speech')) pushStatusItem(items, 'Speech detected', 'Speech detected locally.');
          else pushStatusItem(items, 'Listening', 'Listening for speech.');
        }
        if (workspaceNoteDocuments.some((document) => document.status === 'queued' || document.status === 'processing') || workspaceFollowupDocuments.some((document) => document.status === 'queued' || document.status === 'processing')) {
          pushStatusItem(items, 'Generating', 'Generating note or follow-up.');
        }
        if (['queued', 'processing'].includes(latestIngestionJobStatus || '') || ['queued', 'transcribing', 'processing', 'uploading'].includes(currentTranscriptStatus || '')) {
          pushStatusItem(items, currentTranscriptStatus === 'uploading' ? 'Sending chunk' : 'Transcribing', 'Backend is processing audio.');
        }
        if (items.length === 0) {
          if (currentTranscriptStatus === 'ready') {
            pushStatusItem(items, 'Ready', 'All systems healthy.');
          } else {
            pushStatusItem(items, 'Idle', 'Ready when you are.');
          }
        }
        return items.sort((left, right) => left.priority - right.priority);
      };

      const renderStatusDetails = (items) => {
        const ui = ensureStatusDetailsUi();
        if (!ui) return;
        const extraCount = Math.max(0, items.length - 1);
        ui.badge.hidden = extraCount === 0;
        ui.badge.textContent = extraCount > 0 ? `+${extraCount}` : '';
        ui.details.innerHTML = '';
        const list = document.createElement('div');
        list.className = 'status-pill-details__list';
        items.forEach((item) => {
          const row = document.createElement('div');
          row.className = `status-pill-details__item status-pill-details__item--${item.severity}`;
          row.textContent = item.detail;
          list.appendChild(row);
        });
        ui.details.appendChild(list);
        if (sttHealthNeedsAttention()) {
          const button = document.createElement('button');
          button.type = 'button';
          button.className = 'status-pill-details__recheck';
          button.dataset.sttHealthRecheck = '';
          button.textContent = 'Recheck speech service';
          ui.details.appendChild(button);
        }
      };

      const renderStatusPill = () => {
        const items = buildStatusItems();
        const top = items[0] || { label: 'Idle', severity: 'idle' };
        if (activeStatus) activeStatus.textContent = top.label;
        syncStatusPillStyle(top.label);
        renderStatusDetails(items);
        if (transcriptId) {
          const sidebarStatus = document.querySelector(`[data-sidebar-status="${transcriptId}"]`);
          if (sidebarStatus) setSidebarStatus(sidebarStatus, top.label, activeIngestionMode, activeTranscriptHasContent);
        }
      };

      const recheckSttHealth = async (trigger) => {
        if (trigger) trigger.disabled = true;
        try {
          const response = await csrfFetch('/api/v1/transcribe/stt-health/recheck', {
            method: 'POST',
            credentials: 'include',
          });
          if (!response.ok) {
            throw new Error(await parseErrorMessage(response, 'Could not recheck speech service.'));
          }
          sttHealth = await response.json();
          renderStatusPill();
        } catch (error) {
          showFlash(error instanceof Error ? error.message : 'Could not recheck speech service.', 'error');
        } finally {
          if (trigger) trigger.disabled = false;
        }
      };

      const syncStatusPillStyle = (label) => {
        if (!activeStatusPill || !activeStatus) return;
        const dot = activeStatusPill.querySelector('span:first-child');
        activeStatusPill.classList.remove('bg-teal-pale', 'bg-coral/15', 'bg-amber-100', 'bg-white', 'border', 'border-stone', 'bg-recording-red');
        activeStatus.classList.remove('text-teal-deep', 'text-coral', 'text-slate', 'text-amber-800', 'text-recording-red');
        dot?.classList.remove('bg-teal-deep', 'bg-coral', 'bg-slate', 'bg-amber-600', 'bg-dot-recording', 'status-pulse', 'status-pulse-recording', 'dot-recording');
        const isRecording = captureController?.isCaptureUiActive?.() && (label === 'Listening' || label === 'Speech detected');
        if (isRecording) {
          activeStatusPill.classList.add('bg-recording-red');
          activeStatus.classList.add('text-recording-red');
          dot?.classList.remove('w-2', 'h-2');
          dot?.classList.add('bg-dot-recording', 'status-pulse-recording', 'dot-recording');
        } else {
          dot?.classList.add('w-2', 'h-2');
          const kind = statusPillKind(label);
          if (kind === 'error') {
            activeStatusPill.classList.add('bg-coral/15');
            activeStatus.classList.add('text-coral');
            dot?.classList.add('bg-coral');
          } else if (kind === 'warning') {
            activeStatusPill.classList.add('bg-amber-100');
            activeStatus.classList.add('text-amber-800');
            dot?.classList.add('bg-amber-600');
          } else if (kind === 'active') {
            activeStatusPill.classList.add('bg-teal-pale');
            activeStatus.classList.add('text-teal-deep');
            dot?.classList.add('bg-teal-deep', 'status-pulse');
          } else if (kind === 'ready') {
            activeStatusPill.classList.add('bg-teal-pale');
            activeStatus.classList.add('text-teal-deep');
            dot?.classList.add('bg-teal-deep');
          } else {
            activeStatusPill.classList.add('bg-white', 'border', 'border-stone');
            activeStatus.classList.add('text-slate');
            dot?.classList.add('bg-slate');
          }
        }
      };

      const setVisibleStatus = (label) => {
        const nextLabel = label || 'idle';
        localStatusLabel = nextLabel;
        syncTranscriptSurface(nextLabel);
        renderStatusPill();
      };

      const statusLabelForRecordingProgress = (message) => {
        const normalized = String(message || '').toLowerCase();
        if (!normalized) return null;
        if (normalized.includes('speech detected')) return 'speech detected';
        if (normalized.includes('listening')) return 'listening';
        if (normalized.includes('thirty second') || normalized.includes('sending live audio') || normalized.includes('live audio part sent') || normalized.includes('live chunk queued')) {
          return 'sending chunk';
        }
        if (normalized.includes('finishing') || normalized.includes('stopping')) return 'stopping';
        if (normalized.includes('uploading')) return 'uploading';
        return null;
      };

      const setSessionProgress = (message) => {
        if (activeProgress) {
          activeProgress.textContent = message;
        }
        const recordingStatus = statusLabelForRecordingProgress(message);
        if (recordingStatus && (captureController?.isLiveCaptureUiActive?.() || activeIngestionMode === 'live_chunked')) {
          setVisibleStatus(recordingStatus);
        }
      };

      const setMicStatus = (message, kind = '') => {
        if (!micStatus) return;
        micStatus.textContent = message;
        micStatus.classList.remove('text-coral', 'text-success');
        if (kind === 'error') {
          micStatus.classList.add('text-coral');
        } else if (kind === 'success') {
          micStatus.classList.add('text-success');
        }
      };

      const reportMicIssue = (error) => {
        const name = String(error?.name || '').toLowerCase();
        if (name === 'notfounderror' || name === 'devicesnotfounderror') {
          micIssue = { label: 'Mic not detected', detail: 'No microphone was detected.' };
        } else if (name === 'notallowederror' || name === 'permissiondeniederror') {
          micIssue = { label: 'Mic blocked', detail: 'Microphone permission is blocked.' };
        } else if (error === null) {
          micIssue = null;
        } else {
          micIssue = { label: 'Mic unavailable', detail: 'Microphone capture could not start.' };
        }
        renderStatusPill();
      };

      const setDictationMicStatus = (message, kind = '') => {
        if (!dictationMicStatus) return;
        dictationMicStatus.textContent = message;
        dictationMicStatus.classList.remove('text-coral', 'text-success');
        if (kind === 'error') {
          dictationMicStatus.classList.add('text-coral');
        } else if (kind === 'success') {
          dictationMicStatus.classList.add('text-success');
        }
      };

      const setDictationSessionProgress = (message) => {
        if (!dictationSessionProgress) return;
        dictationSessionProgress.textContent = message || '';
        dictationSessionProgress.hidden = !message;
      };

      const defaultDictationMicStatusState = () => {
        if (!transcriptId) {
          return { message: 'Create a dictation session to record, or type dictation manually.', kind: '' };
        }
        if (!hasDictationSttSelection) {
          return { message: dictationSttStatusMessage || 'Recording unavailable. Ask your team lead to enable post-consultation dictation.', kind: 'error' };
        }
        if (!dictationSttAvailable) {
          return { message: dictationSttStatusMessage || 'Recording unavailable. Ask your team lead to enable post-consultation dictation.', kind: 'error' };
        }
        return { message: 'Ready for dictation.', kind: '' };
      };

      const dictationUnavailableCopy = () => (dictationSttStatusMessage || 'Recording unavailable. Ask your team lead to enable post-consultation dictation.');

      const isConsultationCaptureActive = () => {
        const label = String(recordToggleLabel?.textContent || '').toLowerCase();
        return Boolean(telehealthUi?.isUnresolved?.() || captureController?.isCaptureUiActive?.() || label.includes('stop') || label.includes('stopping') || label.includes('uploading'));
      };

      const hasDictationContent = (dictation = null) => {
        if (dictation) {
          return Boolean(String(dictation.effective_text || '').trim() || Number(dictation.segment_count || 0) > 0 || dictation.is_combined_text_user_edited);
        }
        return Boolean(String(dictationCombinedInput?.value || lastSavedDictationText || '').trim());
      };

      const hasUnsavedDictationDraft = () => (
        Boolean(dictationDirty)
        || Boolean(dictationPendingAudioBlob)
        || dictationRecordingState === 'starting'
        || dictationRecordingState === 'recording'
        || dictationRecordingState === 'paused'
        || dictationRecordingState === 'transcribing'
        || dictationLiveFailurePending
      );

      const syncDictationCtaState = () => {
        if (!dictationCta) return;
        const consultationBusy = isConsultationCaptureActive();
        const canUse = !consultationBusy;
        dictationCta.disabled = !canUse;
        if (consultationBusy) {
          dictationCta.title = 'Stop the consultation recording before adding post-consultation dictation.';
        } else if (transcriptId && (!hasDictationSttSelection || !dictationSttAvailable)) {
          dictationCta.title = 'Recording unavailable. You can type dictation manually.';
        } else if (!transcriptId) {
          dictationCta.title = 'Create a dictation-only session.';
        } else {
          dictationCta.title = 'Add post-consultation dictation.';
        }
        if (dictationCtaStatus) {
          dictationCtaStatus.hidden = true;
          dictationCtaStatus.textContent = '';
        }
      };

      const maybeShowDictationNudge = ({ previousStatus, transcript, noteDocuments, dictation }) => {
        if (!transcript?.id || hasDictationContent(dictation) || noteDocuments.length > 0) return;
        if (!['recording', 'uploading', 'queued', 'transcribing', 'processing'].includes(previousStatus || '')) return;
        if (transcript.status !== 'ready') return;
        const storageKey = `${dictationNudgeStoragePrefix}${transcript.id}`;
        try {
          if (window.localStorage.getItem(storageKey) === 'shown') return;
          window.localStorage.setItem(storageKey, 'shown');
        } catch (_) {}
        showFlash('Add a short dictation now to capture your summary and plan.', 'info');
        if (dictationCta) {
          dictationCta.classList.add('dictation-nudge');
          window.setTimeout(() => dictationCta.classList.remove('dictation-nudge'), 3800);
        }
      };

      const syncDictationCompactOverflow = () => {
        if (!dictationCompactBody || !dictationCompactMore) return;
        window.requestAnimationFrame(() => {
          const overflow = dictationCompactBody.scrollHeight > dictationCompactBody.clientHeight + 4;
          dictationCompactBody.classList.toggle('has-overflow', overflow);
          dictationCompactMore.hidden = !overflow;
        });
      };

      const isRestorableDictationFocusTarget = (element) => Boolean(
        element
        && element.isConnected
        && !element.hidden
        && !element.disabled
        && element.getAttribute('aria-disabled') !== 'true'
        && !element.closest('[hidden], [inert]')
        && element.getClientRects().length
      );

      const setDictationModalOpen = (isOpen, { restoreFocus = true } = {}) => {
        if (!dictationModal) return;
        dictationModalGeneration += 1;
        dictationModal.hidden = !isOpen;
        document.body.classList.toggle('modal-open', isOpen);
        if (isOpen) {
          document.dispatchEvent(new CustomEvent('openscribe:dictation-modal-opening'));
          dictationCombinedInput?.focus({ preventScroll: true });
          refreshIcons(dictationModal);
        } else {
          const opener = dictationModalOpener;
          dictationModalOpener = null;
          if (restoreFocus && document.visibilityState === 'visible' && isRestorableDictationFocusTarget(opener)) {
            window.requestAnimationFrame(() => opener.focus({ preventScroll: true }));
          }
        }
      };

      const isCurrentDictationContext = (targetTranscriptId, modalGeneration, captureGeneration = null) => (
        transcriptId === targetTranscriptId
        && dictationModalGeneration === modalGeneration
        && Boolean(dictationModal && !dictationModal.hidden)
        && (captureGeneration === null || dictationCaptureGeneration === captureGeneration)
      );

      const createDictationOnlySession = async () => {
        if (!await waitForGenerationSubmission()) return null;
        const response = await csrfFetch('/api/v1/transcripts/start', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'Dictation-only session', ingestion_mode: 'whole_file' }),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not create a dictation session.'));
        }
        const transcript = await response.json();
        transcriptId = transcript.id;
        const url = new URL(window.location.href);
        url.searchParams.set('transcript_id', transcript.id);
        window.history.pushState({}, '', url.toString());
        await fetchWorkspace(transcript.id, { allowTranscriptSwitch: true });
        return transcript;
      };

      const openDictationModal = async ({ highlightRecord = false } = {}) => {
        if (isConsultationCaptureActive()) {
          showFlash('Stop the consultation recording before adding post-consultation dictation.', 'error');
          syncDictationCtaState();
          return;
        }
        try {
          const activeElement = document.activeElement;
          dictationModalOpener = isRestorableDictationFocusTarget(activeElement) ? activeElement : null;
          if (!transcriptId) {
            await createDictationOnlySession();
          }
          dictationDirty = false;
          dictationPendingAudioBlob = null;
          dictationPendingAudioFilename = 'dictation.webm';
          dictationNeedsExplicitRetry = false;
          dictationLiveMode = false;
          dictationLiveFailurePending = false;
          dictationLiveCommittedText = [];
          clearDictationLivePreview();
          setDictationModalOpen(true);
          syncDictationControls();
          if (highlightRecord && dictationRecordToggleButton && !dictationRecordToggleButton.disabled) {
            dictationRecordToggleButton.focus({ preventScroll: false });
            dictationRecordToggleButton.classList.add('dictation-record-highlight');
            window.clearTimeout(openDictationModal._highlightTimer);
            openDictationModal._highlightTimer = window.setTimeout(() => {
              dictationRecordToggleButton.classList.remove('dictation-record-highlight');
            }, 1600);
          }
        } catch (error) {
          showFlash(error instanceof Error ? error.message : 'Could not open dictation.', 'error');
        }
      };

      const closeDictationModal = async ({ force = false } = {}) => {
        if (!dictationModal || dictationModal.hidden) return true;
        if (!force && hasUnsavedDictationDraft()) {
          if (!window.confirm('Discard unsaved dictation? This will delete the draft text and any unsaved recording.')) {
            return false;
          }
        }
        if (dictationLiveCapture || dictationLiveStartup || dictationRecordingState === 'recording' || dictationRecordingState === 'paused' || dictationRecordingState === 'starting') {
          await stopDictationRecording({ keepAudio: false });
        }
        dictationCaptureGeneration += 1;
        dictationPendingAudioBlob = null;
        dictationPendingAudioFilename = 'dictation.webm';
        dictationNeedsExplicitRetry = false;
        dictationLiveMode = false;
        dictationLiveFailurePending = false;
        dictationLiveCommittedText = [];
        dictationLiveCommittedWindows = new Set();
        clearDictationLivePreview();
        if (dictationCombinedInput) {
          dictationCombinedInput.value = lastSavedDictationText || '';
          updateDictationWordCount();
        }
        dictationDirty = false;
        dictationRecordingState = 'idle';
        dictationPreviewPromise = null;
        dictationActionPromise = null;
        dictationUiBusy = false;
        setDictationModalOpen(false, { restoreFocus: !force });
        syncDictationControls();
        return true;
      };

      const canUseDictationInput = () => Boolean(transcriptId && hasDictationSttSelection && dictationSttAvailable);

      const setDictationMicButtons = (isRecording) => {
        if (dictationFileInput) {
          dictationFileInput.disabled = !canUseDictationInput() || isRecording;
          dictationFileInput.title = (!canUseDictationInput() && dictationSttStatusMessage) ? dictationSttStatusMessage : '';
        }
        if (dictationAudioActionTrigger) {
          dictationAudioActionTrigger.disabled = !canUseDictationInput() || isRecording;
          dictationAudioActionTrigger.title = (!canUseDictationInput() && dictationSttStatusMessage) ? dictationSttStatusMessage : '';
        }
        if (dictationRecordToggleButton) {
          const busyState = dictationRecordingState === 'starting' || Boolean(dictationCaptureStartPromise) || dictationRecordingState === 'transcribing' || dictationPendingAudioBlob || dictationUiBusy || dictationSaveInFlight !== null;
          const stopAvailable = dictationRecordingState === 'recording' || dictationRecordingState === 'paused';
          dictationRecordToggleButton.disabled = (!canUseDictationInput() && !stopAvailable) || busyState;
          dictationRecordToggleButton.title = (!canUseDictationInput() && dictationSttStatusMessage) ? dictationSttStatusMessage : '';
        }
        syncDictationCtaState();
      };

      const formatDictationDuration = (durationMs) => {
        const seconds = Math.max(0, Math.floor(durationMs / 1000));
        return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
      };

      const currentDictationDurationMs = () => (
        dictationRecordedMs + (
          dictationRecordingState === 'recording' && dictationRecordingStartedAt
            ? Math.max(0, Date.now() - dictationRecordingStartedAt)
            : 0
        )
      );

      const renderDictationTimer = () => {
        if (dictationMicTimer) {
          dictationMicTimer.textContent = formatDictationDuration(currentDictationDurationMs());
        }
      };

      const stopDictationVisualizer = () => {
        dictationVisualizer.stop();
      };

      const startDictationVisualizer = (stream) => {
        dictationVisualizer.startStream(stream);
      };

      const stopDictationStream = () => {
        dictationMediaStream?.getTracks?.().forEach((track) => track.stop());
        dictationMediaStream = null;
        stopDictationVisualizer();
      };

      function syncDictationControls() {
        const isRecording = dictationRecordingState === 'recording';
        const isPaused = dictationRecordingState === 'paused';
        const isStarting = dictationRecordingState === 'starting';
        const isTranscribing = dictationRecordingState === 'transcribing';
        const isBusy = dictationUiBusy || dictationSaveInFlight !== null || noteGenerationBusy;
        const activeCapture = isRecording || isPaused || isStarting;
        const hasRetryableAudio = Boolean(dictationPendingAudioBlob) && !activeCapture && !isTranscribing;
        const canRecord = canUseDictationInput() && !isBusy && !isTranscribing && !dictationCaptureStartPromise && !hasRetryableAudio && !dictationLiveFailurePending;
        if (dictationRecordToggleButton) {
          dictationRecordToggleButton.disabled = (!canRecord && !activeCapture) || isTranscribing;
          dictationRecordToggleButton.dataset.state = isTranscribing ? 'transcribing' : (activeCapture ? 'recording' : 'idle');
        }
        if (dictationRecordToggleLabel) {
          dictationRecordToggleLabel.textContent = isTranscribing ? 'Transcribing...' : (activeCapture ? 'Stop' : 'Record');
        }
        if (dictationRecordToggleIcon) {
          dictationRecordToggleIcon.dataset.lucide = isTranscribing ? 'loader-2' : (activeCapture ? 'square' : 'mic');
        }
        if (dictationPauseRecordingButton) {
          dictationPauseRecordingButton.hidden = (!isRecording && !isPaused);
          dictationPauseRecordingButton.disabled = isBusy || isTranscribing;
          dictationPauseRecordingButton.setAttribute('aria-label', isPaused ? 'Resume dictation' : 'Pause dictation');
          dictationPauseRecordingButton.title = isPaused ? 'Resume' : 'Pause';
        }
        if (dictationPauseRecordingIcon) {
          dictationPauseRecordingIcon.dataset.lucide = isPaused ? 'play' : 'pause';
        }
        if (dictationAudioActionTrigger) {
          dictationAudioActionTrigger.disabled = !canRecord || activeCapture || isTranscribing;
        }
        if (dictationRetryTranscriptionButton) {
          dictationRetryTranscriptionButton.hidden = !hasRetryableAudio;
          dictationRetryTranscriptionButton.disabled = !canUseDictationInput() || isBusy || isTranscribing;
        }
        if (dictationFileInput) {
          dictationFileInput.disabled = !canRecord || activeCapture || isTranscribing;
        }
        if (dictationCombinedInput) {
          dictationCombinedInput.disabled = isBusy || isTranscribing;
        }
        if (dictationSaveButton) {
          dictationSaveButton.disabled = isBusy || !transcriptId;
        }
        if (dictationSaveGenerateButton) {
          dictationSaveGenerateButton.disabled = isBusy || templatePickerSelectionInFlight || multipleProblemsSavePending || !transcriptId || !hasLlmSelection || !hasSelectableOptions(generateOutputTemplateSelect);
        }
        if (dictationTemplateSelect) {
          dictationTemplateSelect.disabled = isBusy || isTranscribing || templatePickerSelectionInFlight || !hasLlmSelection || !hasSelectableOptions(dictationTemplateSelect);
        }
        if (dictationLiveToggleButton) {
          dictationLiveToggleButton.hidden = !dictationLiveStreamingAvailable && !activeCapture;
          dictationLiveToggleButton.disabled = !dictationLiveStreamingAvailable || activeCapture || isTranscribing || isBusy || Boolean(dictationLiveCapture || dictationLiveStartup || dictationCaptureStartPromise) || dictationLiveFailurePending;
          dictationLiveToggleButton.setAttribute('aria-pressed', dictationLiveMode ? 'true' : 'false');
        }
        if (dictationLiveFailure) dictationLiveFailure.hidden = !dictationLiveFailurePending;
        if (dictationLiveUseConfirmedButton) dictationLiveUseConfirmedButton.disabled = !dictationLivePreview.confirmedText;
        if (dictationSaveButton) dictationSaveButton.disabled = isBusy || !transcriptId || dictationLiveFailurePending;
        if (dictationSaveGenerateButton) dictationSaveGenerateButton.disabled = isBusy || templatePickerSelectionInFlight || dictationLiveFailurePending || multipleProblemsSavePending || !transcriptId || !hasLlmSelection || !hasSelectableOptions(generateOutputTemplateSelect);
        setDictationMicButtons(activeCapture || isTranscribing);
        refreshIcons?.(dictationModal || document);
        renderDictationTimer();
      }

      const renderDictationLivePreview = () => {
        const confirmed = dictationLivePreview.confirmedText;
        const interim = dictationLivePreview.interimText;
        if (dictationLiveConfirmed) dictationLiveConfirmed.textContent = confirmed;
        if (dictationLiveInterim) dictationLiveInterim.textContent = interim;
        if (dictationLiveTail) dictationLiveTail.hidden = !confirmed && !interim;
        updateDictationWordCount();
      };

      const clearDictationLivePreview = () => {
        dictationLivePreview = { windowNo: null, confirmedText: '', interimText: '' };
        renderDictationLivePreview();
      };

      const appendDictationLiveWindow = (text) => {
        const next = String(text || '').trim();
        if (!next || !dictationCombinedInput) return false;
        const existing = dictationCombinedInput.value.trimEnd();
        dictationCombinedInput.value = existing ? `${existing}\n\n${next}` : next;
        updateDictationWordCount();
        dictationDirty = dictationCombinedInput.value !== lastSavedDictationText;
        return true;
      };

      const cleanupDictationLiveCapture = async (capture, { cancel = false } = {}) => {
        if (!capture) return;
        try { await capture.vad?.pause(); } catch (_) {}
        try { await Promise.resolve(capture.vad?.destroy?.()).catch(() => {}); } catch (_) {}
        if (cancel) capture.stream?.cancelPending?.();
        await capture.micOwner?.pauseStream?.();
        stopDictationVisualizer();
        if (dictationLiveCapture === capture) dictationLiveCapture = null;
      };

      const finishDictationLiveCapture = async ({ keepAudio = true } = {}) => {
        const capture = dictationLiveCapture;
        if (!capture) {
          if (dictationLiveStartup) {
            const startup = dictationLiveStartup;
            dictationLiveStartup = null;
            dictationCaptureGeneration += 1;
            startup.stream.cancelPending();
            void startup.vadPromise.then(async (vad) => {
              try { await vad?.pause?.(); } catch (_) {}
              try { await Promise.resolve(vad?.destroy?.()).catch(() => {}); } catch (_) {}
            }, () => {});
            await startup.micOwner.pauseStream();
          }
          if (!keepAudio) {
            dictationCaptureGeneration += 1;
            clearDictationLivePreview();
            dictationLiveFailurePending = false;
            dictationRecordingState = 'idle';
            syncDictationControls();
          } else if (dictationRecordingState === 'starting') {
            dictationRecordingState = 'idle';
            setDictationMicStatus('Microphone request canceled before recording started.');
            syncDictationControls();
          }
          return null;
        }
        if (!keepAudio) {
          capture.discardOnStop = true;
          dictationCaptureGeneration += 1;
          await cleanupDictationLiveCapture(capture, { cancel: true });
          dictationLiveFailurePending = false;
          dictationLiveCommittedText = [];
          clearDictationLivePreview();
          dictationRecordingStartedAt = null;
          if (dictationTimerId) window.clearInterval(dictationTimerId);
          dictationTimerId = null;
          dictationRecordingState = 'idle';
          setDictationMicStatus('Live dictation discarded.');
          syncDictationControls();
          capture.resolveStopped?.(null);
          return null;
        }
        if (capture.stopPromise) return capture.stopPromise;
        capture.stopRequested = true;
        dictationRecordingState = 'transcribing';
        dictationRecordedMs = currentDictationDurationMs();
        dictationRecordingStartedAt = null;
        setDictationMicStatus('Finalizing live dictation...');
        if (dictationTimerId) window.clearInterval(dictationTimerId);
        dictationTimerId = null;
        syncDictationControls();
        capture.stopPromise = (async () => {
          try {
            await capture.vad?.pause();
            const result = await capture.stream.finish();
            if (!isCurrentDictationContext(capture.transcriptId, capture.modalGeneration, capture.generation)) return null;
            dictationLiveCapture = null;
            await cleanupDictationLiveCapture(capture);
            dictationRecordingState = 'idle';
            dictationLiveFailurePending = false;
            if (!dictationLiveStreamingAvailable) dictationLiveMode = false;
            clearDictationLivePreview();
            setDictationMicStatus('Live dictation ready.', 'success');
            const text = dictationLiveCommittedText.join('\n\n');
            dictationLiveCommittedText = [];
            syncDictationControls();
            const output = text ? { text } : null;
            capture.resolveStopped?.(output);
            return output;
          } catch (_) {
            capture.stream?.interrupt?.();
            return null;
          }
        })();
        return capture.stopPromise;
      };

      const startDictationLiveRecording = async () => {
        if (!dictationLiveStreamingAvailable || !canUseDictationInput() || !window.vad?.MicVAD || !navigator.mediaDevices?.getUserMedia) {
          setDictationMicStatus('Live dictation is unavailable with the current speech-service settings.', 'error');
          return;
        }
        if (dictationCaptureStartPromise || dictationLiveCapture || dictationRecordingState !== 'idle') return;
        const generation = ++dictationCaptureGeneration;
        const modalGeneration = dictationModalGeneration;
        const targetTranscriptId = transcriptId;
        dictationRecordingState = 'starting';
        dictationLiveFailurePending = false;
        dictationLiveCommittedText = [];
        dictationLiveCommittedWindows = new Set();
        clearDictationLivePreview();
        setDictationMicStatus('Connecting live dictation...');
        syncDictationControls();
        const current = () => isCurrentDictationContext(targetTranscriptId, modalGeneration, generation);
        let frameProcessor = null;
        let capture = null;
        const micOwner = createOwnedMicStream({
          acquire: () => navigator.mediaDevices.getUserMedia({ audio: true }),
          canAcquire: current,
          onAcquire: (stream) => { dictationMediaStream = stream; },
          onRelease: (stream) => { if (dictationMediaStream === stream) dictationMediaStream = null; },
        });
        const liveStream = new DeepgramLiveStream({
          onDictationPreview: (message) => {
            if (!current() || !dictationLiveCapture || dictationLiveCapture.stream !== liveStream) return;
            dictationLivePreview = {
              windowNo: message.window_no,
              confirmedText: message.confirmed_text.trim(),
              interimText: message.interim_text.trim(),
            };
            renderDictationLivePreview();
          },
          onWindowCommitted: (message) => {
            if (!current() || !dictationLiveCapture || dictationLiveCapture.stream !== liveStream) return;
            if (!Number.isSafeInteger(message.window_no) || dictationLiveCommittedWindows.has(message.window_no)) return;
            dictationLiveCommittedWindows.add(message.window_no);
            const committed = String(message.text || '').trim();
            if (dictationLivePreview.windowNo === message.window_no) clearDictationLivePreview();
            if (committed) {
              appendDictationLiveWindow(committed);
              dictationLiveCommittedText.push(committed);
            }
          },
          onState: (state) => {
            if (!current()) return;
            if (state === 'listening') setDictationMicStatus('Listening...');
            else if (state === 'streaming') setDictationMicStatus('Recording dictation...', 'success');
          },
          onError: (error) => {
            if (!current()) return;
            const hadActiveCapture = Boolean(dictationLiveCapture || capture);
            const pendingStartup = dictationLiveStartup?.stream === liveStream;
            if (pendingStartup) {
              dictationCaptureGeneration += 1;
              dictationLiveStartup = null;
              liveStream.cancelPending();
            }
            dictationLivePreview.interimText = '';
            dictationLiveFailurePending = hadActiveCapture;
            dictationLiveCommittedText = [];
            dictationRecordingStartedAt = null;
            if (dictationTimerId) window.clearInterval(dictationTimerId);
            dictationTimerId = null;
            dictationRecordingState = 'idle';
            dictationLiveCapture = null;
            if (!dictationLiveStreamingAvailable) dictationLiveMode = false;
            if (capture) void cleanupDictationLiveCapture(capture, { cancel: true });
            renderDictationLivePreview();
            const failureMessage = error?.code === 'quota_exceeded'
              ? 'Live transcription stopped because your team has no transcription quota available. Contact your team administrator.'
              : ['unauthorized', 'forbidden', 'not_found', 'stream_csrf_invalid', 'stream_session_expired'].includes(error?.code)
                ? 'Your session expired or access changed. Sign in again, then reopen this consultation.'
                : ['stt_config_secret_missing', 'stream_provider_ineligible'].includes(error?.code)
                  ? 'Live transcription is unavailable with the selected speech-service settings. Ask your team administrator to review them.'
                  : 'Live transcription stopped. Check the connection and try again.';
            setDictationMicStatus(failureMessage, 'error');
            if (dictationLiveFailurePending) setDictationSessionProgress('Choose whether to use confirmed words or discard unfinished audio.');
            syncDictationControls();
          },
        });
        const vadOptions = createVadCaptureOptions({
          model: liveVadModel,
          startOnLoad: false,
          positiveSpeechThreshold: 0.3,
          preSpeechPadMs: livePreRollMs,
          redemptionMs: liveSilenceThresholdMs,
          minSpeechMs: liveMinChunkMs,
          baseAssetPath: liveVadAssetBasePath,
          onnxWASMBasePath: liveVadOnnxBasePath,
          getStream: micOwner.getStream,
          resumeStream: micOwner.resumeStream,
          pauseStream: micOwner.pauseStream,
          isCurrent: current,
          isCurrentSpeechEnd: () => current() || Boolean(capture?.stopRequested),
          onFrameProcessed: (probabilities, frame) => {
            dictationVisualizer.updateFrame(frame);
            dictationVisualizer.setVadActive(Number(probabilities?.isSpeech) >= 0.3);
            if (!trimPinnedVadSpeechBuffer(frameProcessor, frame, liveVadSampleRate, 5)) {
              liveStream.interrupt();
              return;
            }
            liveStream.pushFrame(frame, Number(probabilities?.isSpeech) >= 0.3);
          },
          onSpeechStart: () => liveStream.speechStarted(),
          onSpeechEnd: () => {
            dictationVisualizer.setVadActive(false);
            if (capture?.stopRequested) return;
          },
          onVADMisfire: () => dictationVisualizer.setVadActive(false),
        });
        const vadPreparation = window.vad.MicVAD.new(vadOptions);
        dictationLiveStartup = { stream: liveStream, micOwner, vadPromise: vadPreparation };
        const startPromise = (async () => {
          try {
            const [_, vad] = await Promise.all([
              liveStream.connect({
                transcriptId: targetTranscriptId,
                csrfToken: csrfToken(),
                url: `/api/v1/transcripts/${encodeURIComponent(targetTranscriptId)}/post-consultation-dictation/deepgram-stream`,
              }),
              vadPreparation,
            ]);
            if (liveStream.stopped) throw new Error('Live dictation ended during startup.');
            frameProcessor = vad?.frameProcessor;
            if (!Array.isArray(frameProcessor?.audioBuffer)) throw new Error('Live audio detector buffer is unavailable.');
            if (!current()) {
              await vad.pause?.();
              vad.destroy?.();
              liveStream.cancelPending();
              await micOwner.pauseStream();
              return;
            }
            capture = { generation, modalGeneration, transcriptId: targetTranscriptId, stream: liveStream, vad, micOwner, stopPromise: null, stopRequested: false };
            dictationLiveStartup = null;
            dictationLiveCapture = capture;
            dictationMediaStream = micOwner.current;
            await vad.start();
            if (!current() || dictationLiveCapture !== capture) {
              await cleanupDictationLiveCapture(capture, { cancel: true });
              return;
            }
            dictationRecordingState = 'recording';
            dictationRecordingStartedAt = Date.now();
            dictationRecordedMs = 0;
            dictationTimerId = window.setInterval(renderDictationTimer, 250);
            setDictationMicStatus('Recording dictation...', 'success');
            syncDictationControls();
          } catch (_) {
            if (dictationLiveStartup?.stream === liveStream) dictationLiveStartup = null;
            liveStream.cancelPending();
            await micOwner.pauseStream();
            void vadPreparation.then(async (lateVad) => {
              if (capture?.vad === lateVad) return;
              try { await lateVad?.pause?.(); } catch (_) {}
              try { await Promise.resolve(lateVad?.destroy?.()).catch(() => {}); } catch (_) {}
            }, () => {});
            if (!current()) return;
            dictationRecordingState = 'idle';
            if (!dictationLiveStreamingAvailable) dictationLiveMode = false;
            setDictationMicStatus('Live dictation could not start.', 'error');
            syncDictationControls();
          }
        })();
        dictationCaptureStartPromise = startPromise;
        try { await startPromise; }
        finally {
          if (dictationCaptureStartPromise === startPromise) {
            dictationCaptureStartPromise = null;
            syncDictationControls();
          }
        }
      };

      const startDictationRecording = async () => {
        if (dictationLiveMode) return startDictationLiveRecording();
        if (!canUseDictationInput()) {
          setDictationMicStatus(dictationUnavailableCopy(), 'error');
          return;
        }
        if (dictationCaptureStartPromise || dictationCapture || dictationRecordingState !== 'idle') return;
        if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
          setDictationMicStatus('Dictation recording is not supported in this browser.', 'error');
          return;
        }
        const captureGeneration = ++dictationCaptureGeneration;
        const modalGeneration = dictationModalGeneration;
        const targetTranscriptId = transcriptId;
        dictationRecordingState = 'starting';
        setDictationMicStatus('Requesting microphone access...', '');
        syncDictationControls();
        const startPromise = (async () => {
          let stream = null;
          let captureLeaseId = null;
          try {
            captureLeaseId = await beginDictationCaptureLease(targetTranscriptId);
            if (!isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)
              || dictationCaptureLeaseId !== captureLeaseId) {
              await releaseDictationCaptureLease(captureLeaseId);
              return;
            }
            stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            if (!isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)
              || dictationCaptureLeaseId !== captureLeaseId) {
              stream.getTracks?.().forEach((track) => track.stop());
              await releaseDictationCaptureLease(captureLeaseId);
              return;
            }
            dictationPendingAudioBlob = null;
            dictationPendingAudioFilename = 'dictation.webm';
            dictationNeedsExplicitRetry = false;
            const recorder = new MediaRecorder(stream);
            const chunks = [];
            let resolveStopped;
            const stoppedPromise = new Promise((resolve) => { resolveStopped = resolve; });
            const capture = {
              generation: captureGeneration,
              modalGeneration,
              transcriptId: targetTranscriptId,
              captureLeaseId,
              stream,
              recorder,
              chunks,
              discardOnStop: false,
              stopPromise: stoppedPromise,
              resolveStopped,
            };
            dictationCapture = capture;
            dictationMediaStream = stream;
            dictationMediaRecorder = recorder;
            recorder.addEventListener('dataavailable', (event) => {
              if (event.data && event.data.size > 0 && !capture.discardOnStop) {
                capture.chunks.push(event.data);
              }
            });
            recorder.addEventListener('stop', async () => {
              const current = isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)
                && dictationCapture === capture;
              const type = recorder.mimeType || 'audio/webm';
              const blob = (!capture.discardOnStop && capture.chunks.length > 0)
                ? new Blob(capture.chunks, { type })
                : null;
              stream.getTracks?.().forEach((track) => track.stop());
              if (dictationCapture === capture) {
                if (dictationTimerId) {
                  window.clearInterval(dictationTimerId);
                  dictationTimerId = null;
                }
                dictationCapture = null;
                dictationMediaRecorder = null;
                dictationMediaStream = null;
                dictationRecordingStartedAt = null;
                stopDictationVisualizer();
              }
              if (!current) {
                await releaseDictationCaptureLease(capture.captureLeaseId);
                resolveStopped(null);
                return;
              }
              dictationPendingAudioBlob = blob;
              dictationPendingAudioFilename = blob?.type === 'audio/wav' ? 'dictation.wav' : 'dictation.webm';
              if (!blob) {
                dictationRecordingState = 'idle';
                setDictationMicStatus('No audio was captured.', 'error');
                syncDictationControls();
                await releaseDictationCaptureLease(capture.captureLeaseId);
                resolveStopped(null);
                return;
              }
              dictationRecordingState = 'transcribing';
              syncDictationControls();
              try {
                const preview = await transcribePendingDictationAudio({
                  targetTranscriptId,
                  modalGeneration,
                  captureGeneration,
                });
                resolveStopped(preview);
              } finally {
                await releaseDictationCaptureLease(capture.captureLeaseId);
              }
            });
            dictationRecordingState = 'recording';
            dictationRecordingStartedAt = Date.now();
            dictationRecordedMs = 0;
            recorder.start();
            startDictationVisualizer(stream);
            dictationTimerId = window.setInterval(renderDictationTimer, 250);
            setDictationMicStatus('Recording dictation...', 'success');
            syncDictationControls();
          } catch (_) {
            await releaseDictationCaptureLease(captureLeaseId);
            stream?.getTracks?.().forEach((track) => track.stop());
            if (dictationCaptureGeneration !== captureGeneration) return;
            if (dictationCapture?.generation === captureGeneration) {
              dictationCapture = null;
              dictationMediaRecorder = null;
              dictationMediaStream = null;
            }
            dictationRecordingState = 'idle';
            setDictationMicStatus('Microphone access was denied or unavailable.', 'error');
            syncDictationControls();
          }
        })();
        dictationCaptureStartPromise = startPromise;
        try {
          await startPromise;
        } finally {
          if (dictationCaptureStartPromise === startPromise) {
            dictationCaptureStartPromise = null;
            syncDictationControls();
          }
        }
      };

      const pauseDictationRecording = async () => {
        if (dictationRecordingState !== 'recording') return;
        dictationRecordedMs = currentDictationDurationMs();
        dictationRecordingStartedAt = null;
        if (dictationLiveCapture) {
          const capture = dictationLiveCapture;
          dictationRecordingState = 'paused';
          if (dictationTimerId) window.clearInterval(dictationTimerId);
          dictationTimerId = null;
          try { await capture.vad.pause(); } catch (_) {}
          dictationVisualizer.pause();
          setDictationMicStatus('Dictation paused.', '');
          syncDictationControls();
          return;
        }
        if (!dictationMediaRecorder) return;
        try {
          dictationMediaRecorder.pause();
        } catch (_) {}
        dictationRecordingState = 'paused';
        setDictationMicStatus('Dictation paused.', '');
        dictationVisualizer.pause();
        syncDictationControls();
      };

      const resumeDictationRecording = async () => {
        if (dictationRecordingState !== 'paused') return;
        if (dictationLiveCapture) {
          const capture = dictationLiveCapture;
          dictationRecordingState = 'starting';
          syncDictationControls();
          try {
            await capture.vad.start();
            if (dictationLiveCapture !== capture) return;
            if (dictationMediaStream) dictationVisualizer.startStream(dictationMediaStream);
            dictationRecordingState = 'recording';
            dictationRecordingStartedAt = Date.now();
            dictationTimerId = window.setInterval(renderDictationTimer, 250);
            setDictationMicStatus('Recording dictation...', 'success');
            syncDictationControls();
          } catch (_) {
            capture.stream.interrupt();
          }
          return;
        }
        if (!dictationMediaRecorder) return;
        dictationRecordingStartedAt = Date.now();
        try {
          dictationMediaRecorder.resume();
        } catch (_) {}
        dictationVisualizer.resume();
        dictationRecordingState = 'recording';
        setDictationMicStatus('Recording dictation...', 'success');
        syncDictationControls();
      };

      function stopDictationRecording({ keepAudio = true } = {}) {
        if (dictationLiveCapture || dictationLiveStartup || (dictationLiveMode && dictationRecordingState === 'starting')) {
          return finishDictationLiveCapture({ keepAudio });
        }
        if (dictationTimerId) {
          window.clearInterval(dictationTimerId);
          dictationTimerId = null;
        }
        if (dictationRecordingState === 'recording') {
          dictationRecordedMs = currentDictationDurationMs();
        }
        dictationRecordingStartedAt = null;
        if (dictationRecordingState === 'starting') {
          dictationCaptureGeneration += 1;
          void releaseDictationCaptureLease();
          dictationRecordingState = 'idle';
          setDictationMicStatus('Microphone request canceled before recording started.');
          syncDictationControls();
          return Promise.resolve(null);
        }
        if (!keepAudio) {
          dictationPendingAudioBlob = null;
          dictationPendingAudioFilename = 'dictation.webm';
        }
        const capture = dictationCapture;
        if (capture && !capture.stopRequested) {
          capture.discardOnStop = !keepAudio;
          capture.stopRequested = true;
          if (!keepAudio) capture.chunks.length = 0;
          dictationRecordingState = keepAudio ? 'transcribing' : 'idle';
          syncDictationControls();
          try {
            if (capture.recorder.state !== 'inactive') {
              capture.recorder.stop();
            }
          } catch (_) {
            capture.discardOnStop = true;
            dictationCaptureGeneration += 1;
            if (capture.chunks.length > 0 && keepAudio) {
              dictationPendingAudioBlob = new Blob(capture.chunks, { type: capture.recorder.mimeType || 'audio/webm' });
              dictationPendingAudioFilename = dictationPendingAudioBlob.type === 'audio/wav' ? 'dictation.wav' : 'dictation.webm';
              dictationNeedsExplicitRetry = true;
            }
            capture.stream.getTracks?.().forEach((track) => track.stop());
            if (dictationCapture === capture) {
              dictationCapture = null;
              dictationMediaRecorder = null;
              dictationMediaStream = null;
            }
            if (keepAudio) {
              dictationRecordingState = 'idle';
              setDictationMicStatus(dictationPendingAudioBlob
                ? 'Could not stop cleanly. Captured audio is kept locally for explicit retry.'
                : 'Could not stop dictation cleanly. Please try again.', 'error');
              setDictationSessionProgress(dictationPendingAudioBlob
                ? 'Captured audio is kept locally. Use Retry transcription to preview it.'
                : 'No preview was created.');
              syncDictationControls();
            }
            capture.resolveStopped(null);
          }
          return capture.stopPromise;
        }
        if (!capture) {
          stopDictationStream();
        }
        if (!keepAudio && capture?.stopPromise) return capture.stopPromise;
        if (dictationPreviewPromise) return dictationPreviewPromise;
        if (keepAudio && dictationPendingAudioBlob) return transcribePendingDictationAudio();
        dictationRecordingState = 'idle';
        syncDictationControls();
        return Promise.resolve(null);
      }

      const appendDictationPreviewText = (text) => {
        if (!dictationCombinedInput) return false;
        const existing = dictationCombinedInput.value.trimEnd();
        const next = String(text || '').trim();
        if (!next) return false;
        dictationCombinedInput.value = existing ? `${existing}\n\n${next}` : next;
        updateDictationWordCount();
        dictationDirty = dictationCombinedInput.value !== lastSavedDictationText;
        dictationCombinedInput.focus();
        return true;
      };

      const previewDictationAudio = async (blob, filename = 'dictation.webm', context = {}) => {
        const targetTranscriptId = context.targetTranscriptId || transcriptId;
        const modalGeneration = context.modalGeneration ?? dictationModalGeneration;
        const captureGeneration = context.captureGeneration ?? null;
        if (!targetTranscriptId || !blob || !isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)) return null;
        const formData = new FormData();
        formData.append('audio', blob, filename);
        setDictationMicStatus('Transcribing dictation preview...');
        setDictationSessionProgress('Sending audio for preview. Nothing is saved until you press Save.');
        syncDictationControls();
        const response = await csrfFetch(`/api/v1/transcripts/${targetTranscriptId}/post-consultation-dictation/preview-audio-file`, {
          method: 'POST',
          body: formData,
          credentials: 'include',
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not transcribe dictation.'));
        }
        const payload = await response.json();
        if (!isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)) return null;
        if (!appendDictationPreviewText(payload.text || '')) {
          dictationRecordingState = 'idle';
          dictationNeedsExplicitRetry = true;
          setDictationMicStatus('No text was returned. The recorded audio is kept for retry.', 'error');
          setDictationSessionProgress('Recorded audio kept locally. Retry transcription or close to discard it.');
          syncDictationControls();
          return null;
        }
        if (dictationPendingAudioBlob === blob) {
          dictationPendingAudioBlob = null;
          dictationPendingAudioFilename = 'dictation.webm';
          dictationNeedsExplicitRetry = false;
        }
        if (dictationFileInput) {
          dictationFileInput.value = '';
        }
        dictationRecordingState = 'idle';
        setDictationMicStatus('Dictation text ready to review.', 'success');
        setDictationSessionProgress('');
        syncDictationControls();
        return payload;
      };

      const transcribePendingDictationAudio = async (context = {}) => {
        if (dictationPreviewPromise) return dictationPreviewPromise;
        if (!dictationPendingAudioBlob) return null;
        const targetTranscriptId = context.targetTranscriptId || transcriptId;
        const modalGeneration = context.modalGeneration ?? dictationModalGeneration;
        const captureGeneration = context.captureGeneration ?? null;
        const audioBlob = dictationPendingAudioBlob;
        const filename = dictationPendingAudioFilename || 'dictation.webm';
        if (!isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)) return null;
        dictationRecordingState = 'transcribing';
        setDictationMicStatus('Transcribing dictation preview...');
        syncDictationControls();
        const previewPromise = (async () => {
        try {
          return await previewDictationAudio(audioBlob, filename, { targetTranscriptId, modalGeneration, captureGeneration });
        } catch (error) {
          if (!isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)) return null;
          const message = error instanceof Error ? error.message : 'Could not transcribe dictation.';
          dictationRecordingState = 'idle';
          dictationNeedsExplicitRetry = true;
          showFlash(message, 'error');
          setDictationMicStatus(message, 'error');
          setDictationSessionProgress('Recorded audio kept locally. Retry transcription or close to discard it.');
          syncDictationControls();
          return null;
        } finally {
          if (dictationPreviewPromise === previewPromise) {
            dictationPreviewPromise = null;
            if (isCurrentDictationContext(targetTranscriptId, modalGeneration, captureGeneration)) syncDictationControls();
          }
        }
        })();
        dictationPreviewPromise = previewPromise;
        return previewPromise;
      };

      const setDictationBusy = (isBusy, label = 'Save & generate note') => {
        dictationUiBusy = isBusy;
        if (dictationSaveGenerateLabel) {
          dictationSaveGenerateLabel.textContent = isBusy ? label : 'Save & generate note';
        }
        syncDictationControls();
      };

      const saveDictationAndMaybeGenerate = async ({ generate = false } = {}) => {
        if (!transcriptId) return null;
        if (dictationActionPromise) return dictationActionPromise;
        if (dictationNeedsExplicitRetry) {
          showFlash('Retry dictation transcription before saving.', 'warning');
          setDictationSessionProgress('Recorded audio is still available locally. Use Retry transcription to preview it before saving.');
          return null;
        }
        const dictationTranscriptId = transcriptId;
        const modalGeneration = dictationModalGeneration;
        chooseTemplateFromDictationModal();
        const templateId = generateOutputTemplateSelect?.value || '';
        if (generate && !templateId) {
          showFlash('Choose a template before generating.', 'error');
          return null;
        }
        let actionPromise;
        actionPromise = (async () => {
          setDictationBusy(true, dictationRecordingState === 'recording' || dictationRecordingState === 'paused' || dictationRecordingState === 'starting'
            ? 'Transcribing...' : (generate ? 'Queueing...' : 'Saving...'));
          try {
            let preview = null;
            let needsPreview = false;
            if (dictationRecordingState === 'starting') {
              if (dictationLiveMode || dictationLiveStartup) {
                await stopDictationRecording({ keepAudio: true });
              } else {
                // getUserMedia cannot be aborted; invalidate this request so a late
                // permission grant only stops its tracks and never starts recording.
                dictationCaptureGeneration += 1;
                dictationRecordingState = 'idle';
                setDictationMicStatus('Microphone request canceled before recording started.');
              }
            } else if (dictationRecordingState === 'recording' || dictationRecordingState === 'paused') {
              needsPreview = true;
              preview = await stopDictationRecording({ keepAudio: true });
            } else if (dictationCapture?.stopPromise && dictationCapture.stopRequested) {
              needsPreview = true;
              preview = await dictationCapture.stopPromise;
            } else if (dictationRecordingState === 'transcribing') {
              needsPreview = true;
              preview = await (dictationPreviewPromise || dictationCapture?.stopPromise || Promise.resolve(null));
            } else if (dictationPendingAudioBlob) {
              needsPreview = true;
              preview = await transcribePendingDictationAudio({
                targetTranscriptId: dictationTranscriptId,
                modalGeneration,
              });
            }
            if (!isCurrentDictationContext(dictationTranscriptId, modalGeneration)) return null;
            if (needsPreview && !(typeof preview?.text === 'string' && preview.text.trim())) {
              return null;
            }
            if (dictationPendingAudioBlob) {
              return null;
            }
            setDictationBusy(true, generate ? 'Queueing...' : 'Saving...');
            if (generate) {
              return await enqueueTemplateGeneration({
                transcriptId: dictationTranscriptId,
                templateId,
                closeDictationModal: true,
              });
            }
            const saved = await persistDictationExplicitly({ targetTranscriptId: dictationTranscriptId });
            if (!saved) return null;
            if (isCurrentDictationContext(dictationTranscriptId, modalGeneration)) {
              showFlash('Dictation saved.', 'success');
              await fetchWorkspace(dictationTranscriptId, { guardTranscriptId: dictationTranscriptId });
              if (isCurrentDictationContext(dictationTranscriptId, modalGeneration)) setDictationModalOpen(false);
            }
            return saved;
          } catch (error) {
            showFlash(error instanceof Error ? error.message : (generate ? 'Could not enqueue note generation.' : 'Could not save dictation.'), 'error');
            return null;
          } finally {
            if (dictationActionPromise === actionPromise) {
              setDictationBusy(false);
              dictationActionPromise = null;
            }
          }
        })();
        dictationActionPromise = actionPromise;
        return actionPromise;
      };

      const saveDictationBeforeGeneration = async (targetTranscriptId = transcriptId) => {
        if (!targetTranscriptId || transcriptId !== targetTranscriptId) {
          throw new Error('Open a consultation before regenerating.');
        }
        if (dictationPendingAudioBlob || dictationRecordingState === 'transcribing' || dictationRecordingState === 'starting') {
          throw new Error('Wait for dictation transcription before regenerating.');
        }
        if (dictationRecordingState === 'recording' || dictationRecordingState === 'paused') {
          throw new Error('Stop dictation before regenerating.');
        }
        if (dictationSaveInFlight) {
          const saved = await dictationSaveInFlight;
          if (!saved) throw new Error('Save dictation before regenerating.');
        }
        if (!dictationDirty) return;
        const saved = await persistDictationExplicitly({ targetTranscriptId });
        if (!saved) throw new Error('Save dictation before regenerating.');
      };

      const renderDictation = (dictation) => {
        const nextText = dictation?.effective_text || '';
        if (dictationCombinedInput && document.activeElement !== dictationCombinedInput && !dictationDirty) {
          dictationCombinedInput.value = nextText;
          updateDictationWordCount();
        }
        if (!dictationDirty) {
          lastSavedDictationText = nextText;
        }
        if (dictationProvenance) {
          if (nextText.trim()) {
            dictationProvenance.textContent = 'Saved dictation used for generation.';
          } else {
            dictationProvenance.textContent = 'No dictation yet. Record, upload audio, or type a summary directly.';
          }
        }
        if (dictationCompactBody) {
          dictationCompactBody.textContent = nextText.trim() || 'No post-consultation dictation yet.';
          dictationCompactBody.classList.toggle('has-content', Boolean(nextText.trim()));
          dictationCompactBody.classList.remove('is-expanded');
          syncDictationCompactOverflow();
        }
        if (dictationCta?.querySelector('[data-dictation-cta-label]')) {
          dictationCta.querySelector('[data-dictation-cta-label]').textContent = nextText.trim() ? 'Edit dictation' : 'Add dictation';
        }
        if (dictationCompactEdit) {
          dictationCompactEdit.textContent = nextText.trim() ? 'Edit' : 'Add dictation';
        }
        syncGenerationAvailability(readActiveDraftText().trim());
        syncDictationControls();
      };

      const displayStatusLabel = (statusLabel, ingestionMode) => {
        if (statusLabel === 'recording') {
          if (ingestionMode === 'live_chunked' && captureController?.isLiveCaptureUiActive?.()) {
            return 'listening';
          }
          return 'idle';
        }
        return statusLabel || 'idle';
      };

      const transcriptEditingBlocked = () => Boolean(
        isConsultationCaptureActive()
        || activeTranscriptStreamGap
        || isTranscriptWaitingForText()
        || (transcriptId && hasBoundTranscriptDraftSource && currentTranscriptStatus !== 'ready')
        || ['recording', 'listening', 'speech detected', 'sending chunk', 'uploading', 'finalizing', 'stopping', 'queued', 'processing', 'transcribing']
          .includes(String(localStatusLabel || currentTranscriptStatus || '').toLowerCase())
      );

      const showPlainTranscriptInput = () => Boolean(
        transcriptSourceInput && (!transcriptId || hasBoundTranscriptDraftSource)
        && !Array.isArray(workspaceStructuredTurns) && !piiMasked
      );

      const syncTranscriptSurface = (statusLabel = localStatusLabel || currentTranscriptStatus) => {
        const visibleStatus = displayStatusLabel(statusLabel, activeIngestionMode);
        const isTranscribing = String(visibleStatus || '').toLowerCase() === 'transcribing';
        const hasStructuredReview = Array.isArray(workspaceStructuredTurns);
        const hasDraft = Boolean((currentDraftText && currentDraftText.trim()) || hasStructuredReview);
        const normalizedStatus = String(statusLabel || '').toLowerCase();
        const animateEmpty = Boolean(
          captureController?.isCaptureUiActive?.()
          || ['recording', 'listening', 'speech detected', 'sending chunk', 'uploading', 'finalizing', 'stopping', 'queued', 'processing'].includes(normalizedStatus)
        );
        const showInput = showPlainTranscriptInput() && !isTranscribing;
        const hasEditorFocus = showInput && document.activeElement === transcriptSourceInput;
        if (transcriptionLoading) transcriptionLoading.hidden = !isTranscribing;
        if (transcriptEmpty) {
          transcriptEmpty.hidden = isTranscribing || hasDraft || hasEditorFocus || piiMasked;
          transcriptEmpty.classList.toggle('note-generation-loading--idle', !animateEmpty);
        }
        if (activeDraft) activeDraft.hidden = isTranscribing || showInput || !hasDraft;
        if (transcriptSourceInput) {
          transcriptSourceInput.hidden = !showInput;
          transcriptSourceInput.readOnly = !showInput || transcriptEditingBlocked();
          if (!showInput && transcriptSourceInput.value) transcriptSourceInput.value = '';
        }
      };

      const reflectBackendStatus = (statusLabel, errorMessage = null) => {
        currentTranscriptStatus = statusLabel || null;
        const visibleStatus = displayStatusLabel(statusLabel, activeIngestionMode);
        syncTranscriptSurface(visibleStatus);
        if (!captureController?.isCaptureUiActive?.() && !['queued', 'transcribing', 'processing', 'uploading'].includes(visibleStatus || '')) {
          localStatusLabel = null;
        }
        renderStatusPill();
        if (visibleStatus === 'queued') {
          setSessionProgress('Waiting to be turned into text.');
        } else if (visibleStatus === 'transcribing') {
          setSessionProgress('Turning your recording into text.');
        } else if (visibleStatus === 'ready') {
          setSessionProgress('Ready to review.');
        } else if (visibleStatus === 'failed') {
          setSessionProgress(`The last attempt to turn the recording into text failed${errorMessage ? `: ${errorMessage}` : ''}.`);
        } else if (visibleStatus === 'recording') {
          setSessionProgress('Recording on this device. Nothing has been sent yet.');
        } else if (visibleStatus === 'uploading') {
          setSessionProgress('Uploading your recording...');
        } else {
          setSessionProgress('Ready when you are.');
        }
        renderStatusPill();
      };

      const clearWorkspaceRefreshBurst = () => {
        workspaceRefreshBurstTimeoutIds.forEach((timeoutId) => window.clearTimeout(timeoutId));
        workspaceRefreshBurstTimeoutIds = [];
      };

      const isWorkspaceRealtimeConnected = () => {
        return Boolean(
          window.EventSource
          && workspaceEventSource
          && workspaceEventSource.readyState === window.EventSource.OPEN
          && !workspaceStreamFallbackPolling
        );
      };

      const shouldSuspendHiddenWorkspaceRealtime = () => (
        document.visibilityState === 'hidden'
        && !captureController?.isCaptureUiActive?.()
        && !telehealthUi?.isUnresolved?.()
        && !dictationLiveCapture
        && !dictationLiveStartup
        && !['starting', 'recording', 'paused', 'transcribing'].includes(dictationRecordingState)
      );

      const shouldUseWorkspacePollingFallback = () => {
        return !shouldSuspendHiddenWorkspaceRealtime() && !isWorkspaceRealtimeConnected();
      };

      const scheduleWorkspaceRefreshBurst = ({ attempts = 25, intervalMs = 1500 } = {}) => {
        clearWorkspaceRefreshBurst();
        if (!shouldUseWorkspacePollingFallback()) return;
        for (let index = 1; index <= attempts; index += 1) {
          const timeoutId = window.setTimeout(() => {
            workspaceRefreshBurstTimeoutIds = workspaceRefreshBurstTimeoutIds.filter((value) => value !== timeoutId);
            if (!shouldUseWorkspacePollingFallback()) return;
            void fetchWorkspace();
          }, intervalMs * index);
          workspaceRefreshBurstTimeoutIds.push(timeoutId);
        }
      };

      const renderTranscriptStats = (text) => {
        if (!transcriptStats) return;
        if (!text || !text.trim()) {
          transcriptStats.textContent = '0 blocks - 0 words';
          return;
        }
        const blocks = text.split('\n').filter((line) => line.trim().length > 0).length || 1;
        const words = text.trim().split(/\s+/).filter(Boolean).length;
        transcriptStats.textContent = `${blocks} blocks - ${words} words`;
      };

      const readActiveDraftText = () => {
        if (transcriptTurnsEditor && Array.isArray(workspaceStructuredTurns)) return transcriptTurnsEditor.getCanonicalText();
        if (showPlainTranscriptInput() || piiMasked || currentDraftText) return currentDraftText;
        if (!activeDraft) return '';
        if (activeDraft instanceof HTMLTextAreaElement || activeDraft instanceof HTMLInputElement) {
          return activeDraft.value || '';
        }
        return activeDraft.textContent || '';
      };

      const uniquePiiEntities = (entities = []) => {
        const seen = new Set();
        return (Array.isArray(entities) ? entities : [])
          .map((entity) => ({
            entity_type: String(entity?.entity_type || 'PII').trim() || 'PII',
            value: String(entity?.value || '').trim(),
            placeholder: String(entity?.placeholder || '').trim(),
            occurrence_count: Number.parseInt(entity?.occurrence_count ?? 1, 10) || 1,
            source: entity?.source || 'detected',
            id: entity?.id || null,
            dismissed: Boolean(entity?.dismissed),
            has_value: Boolean(entity?.has_value),
            start_index: Number.isInteger(entity?.start_index) ? entity.start_index : null,
            end_index: Number.isInteger(entity?.end_index) ? entity.end_index : null,
          }))
          .filter((entity) => entity.value.length > 0 || entity.placeholder.length > 0)
          .filter((entity) => {
            // Without an actionable ID, each detected or clinical row still
            // represents a separate occurrence.  Never collapse its count.
            if (entity.source === 'clinical' || (entity.source === 'detected' && !entity.id)) return true;
            const valueKey = `${entity.entity_type.toLowerCase()}\u0000${(entity.value || entity.placeholder).toLowerCase()}`;
            const key = entity.source === 'detected' && entity.id
              ? `${entity.source}\u0000${entity.id}`
              : `${entity.source}\u0000${valueKey}`;
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
          });
      };

      const escapeRegExp = (value) => String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

      const maskedPiiText = (value) => value.replace(/\S/g, '•');

      let lastDraftRenderSignature = null;
      let deferredDraftRenderText = null;

      const draftRenderSignature = (text, entities = [], options = {}) => {
        const highlightSignature = uniquePiiEntities(entities)
          .map((entity) => [
            entity.source || 'detected',
            String(entity.entity_type || 'PII').toLowerCase(),
            entity.value || '',
            entity.id || '',
            entity.dismissed ? 'dismissed' : 'active',
            entity.start_index ?? '',
            entity.end_index ?? '',
          ].join('\u0000'))
          .sort()
          .join('\u0001');
        return JSON.stringify({
          transcriptId: transcriptId || '',
          text: text || '',
          maskPii: Boolean(options.maskPii),
          highlights: highlightSignature,
        });
      };

      const selectionTouchesActiveDraft = () => {
        if (!activeDraft || activeDraft instanceof HTMLTextAreaElement || activeDraft instanceof HTMLInputElement) return false;
        const selection = window.getSelection?.();
        if (!selection || selection.isCollapsed) return false;
        const { anchorNode, focusNode } = selection;
        return Boolean(
          (anchorNode && activeDraft.contains(anchorNode))
          || (focusNode && activeDraft.contains(focusNode))
        );
      };

      const flushDeferredDraftRender = () => {
        if (deferredDraftRenderText === null || selectionTouchesActiveDraft()) return;
        const text = deferredDraftRenderText;
        deferredDraftRenderText = null;
        renderDraft(text, { force: true });
      };

      const renderHighlightedTranscript = (text, entities = [], options = {}) => {
        if (!activeDraft) return;
        const maskPii = Boolean(options.maskPii);
        if (!text.trim()) {
          activeDraft.textContent = '';
          return;
        }
        const candidates = [];
        const codepoints = Array.from(text);
        const displayedEntities = uniquePiiEntities(entities);
        displayedEntities.forEach((entity) => {
          if (!entity.value || entity.dismissed) return;
          if (entity.source === 'detected') {
            const start = entity.start_index;
            const end = entity.end_index;
            if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start || end > codepoints.length
              || codepoints.slice(start, end).join('') !== entity.value) return;
            candidates.push({
              start: codepoints.slice(0, start).join('').length,
              end: codepoints.slice(0, end).join('').length,
              entity,
            });
          } else if (entity.source === 'manual') {
            const pattern = new RegExp(escapeRegExp(entity.value), 'gi');
            for (const match of text.matchAll(pattern)) {
              if (entity.value.length === 1 && (
                /[\p{L}\p{M}\p{N}_]/u.test(text[match.index - 1] || '')
                || /[\p{L}\p{M}\p{N}_]/u.test(text[match.index + match[0].length] || '')
              )) continue;
              candidates.push({ start: match.index, end: match.index + match[0].length, entity });
            }
          }
        });
        if (maskPii && candidates.filter(({ entity }) => entity.source === 'detected').length
          !== displayedEntities.filter((entity) => entity.source === 'detected' && !entity.dismissed).length) {
          activeDraft.textContent = 'Masked transcript unavailable because a detected occurrence could not be located.';
          return;
        }
        candidates.sort((left, right) => left.start - right.start || right.end - left.end);
        const visibleCandidates = maskPii ? [] : candidates;
        if (maskPii) {
          for (const candidate of candidates) {
            const previous = visibleCandidates.at(-1);
            if (previous && candidate.start < previous.end) {
              previous.end = Math.max(previous.end, candidate.end);
            } else {
              visibleCandidates.push(candidate);
            }
          }
        }
        let offset = 0;
        const parts = [];
        visibleCandidates.forEach(({ start, end, entity }) => {
          if (start < offset) return;
          parts.push(escapeHtml(text.slice(offset, start)));
          const value = text.slice(start, end);
          const visibleText = maskPii ? maskedPiiText(value) : value;
          parts.push(`<mark class="pii-highlight"${maskPii ? '' : ` data-real-value="${escapeHtml(value)}"`}${entity.id ? ` data-pii-highlight-id="${escapeHtml(entity.id)}"` : ''}>${escapeHtml(visibleText)}</mark>`);
          offset = end;
        });
        parts.push(escapeHtml(text.slice(offset)));
        activeDraft.innerHTML = parts.join('');
      };

      const renderDraft = (text, options = {}) => {
        if (!activeDraft) return;
        const nextText = text || '';
        const force = Boolean(options.force);
        currentDraftText = nextText;
        syncTranscriptSurface();
        if (transcriptTurnsEditor && Array.isArray(workspaceStructuredTurns)) {
          transcriptTurnsEditor.render({
            transcript_id: transcriptId,
            revision_id: workspaceStructuredRevisionId,
            turns: workspaceStructuredTurns,
            editable: workspaceStructuredEditable,
            masked: piiMasked,
            entities: workspaceTranscriptPiiEntities,
            pii_revision_id: workspaceRedactionStatus.transcript_version_id || null,
          });
          renderTranscriptStats(transcriptTurnsEditor.getCanonicalText());
          return;
        }
        if (showPlainTranscriptInput()) {
          activeDraft.replaceChildren();
          lastDraftRenderSignature = null;
          const textareaText = nextText.replace(/\r\n?/g, '\n');
          if (!transcriptSourceInput.hidden && transcriptSourceInput.value !== textareaText) {
            transcriptSourceInput.value = textareaText;
          }
          renderTranscriptStats(nextText);
          return;
        }

        if (piiMasked && !hasCurrentDraftPreview()) {
          activeDraft.textContent = nextText.trim() ? 'Show PII to view or edit the transcript while its redaction check is unavailable.' : '';
          lastDraftRenderSignature = null;
          renderTranscriptStats(nextText);
          return;
        }

        const nextSignature = draftRenderSignature(nextText, workspaceTranscriptPiiEntities, { maskPii: piiMasked });
        if (!force && nextSignature === lastDraftRenderSignature) {
          renderTranscriptStats(nextText);
          return;
        }
        if (!force && selectionTouchesActiveDraft()) {
          deferredDraftRenderText = nextText;
          renderTranscriptStats(nextText);
          return;
        }
        deferredDraftRenderText = null;
        renderHighlightedTranscript(piiMasked ? transcriptDraftEditor.savedSourceText : nextText, workspaceTranscriptPiiEntities, { maskPii: piiMasked });
        lastDraftRenderSignature = nextSignature;
        renderTranscriptStats(nextText);
      };

      const transcriptTurnsEditor = activeDraft ? createTranscriptTurnsEditor({
        root: activeDraft,
        getTranscriptId: () => transcriptId,
        onCanonicalText: (value) => {
          currentDraftText = value;
          renderTranscriptStats(value);
          syncGenerationAvailability(value);
        },
        onEdited: () => {
          workspaceTranscriptPiiEntities = [];
          currentPiiEntities = [];
          workspaceRedactionStatus = { status: 'not_run', entity_count: 0, error_code: null };
          renderPiiEntities([], { updateTranscriptHighlights: false });
        },
        onSourceSaved: (source) => {
          workspaceStructuredRevisionId = source.structured_revision_id;
          workspaceStructuredTurns = source.structured_turns;
          workspaceStructuredEditable = Boolean(source.structured_editable);
          workspaceTranscriptPiiEntities = [];
          currentPiiEntities = [];
          workspaceRedactionStatus = { status: 'not_run', entity_count: 0, error_code: null };
        },
        onToast: (message, kind = 'error') => window.showToast?.(message, kind),
      }) : null;

      const showDraftSaveStatus = (state, message) => {
        if (!transcriptDraftStatus) return;
        transcriptDraftStatus.hidden = !message;
        transcriptDraftStatus.dataset.state = state;
        transcriptDraftMessage.textContent = message;
        transcriptDraftRetry.hidden = state !== 'error';
      };

      const requestTranscriptDraft = async (endpoint, options) => {
        const response = await csrfFetch(endpoint, {
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          ...options,
        });
        if (!response.ok) {
          const details = await parseErrorResponse(response, 'Transcript could not be saved.');
          const error = new Error(details.message);
          error.conflict = ['transcript_revision_conflict', 'transcript_operation_conflict'].includes(details.code)
            || details.details?.code === 'structured_transcript_requires_turn_edits';
          error.definitive = response.status >= 400 && response.status < 500 && ![408, 425, 429].includes(response.status);
          throw error;
        }
        return response.json();
      };

      const allocateTranscriptDraft = async (attempt, { keepalive }) => {
        attempt.allocationMode ??= selectedRecordingMode();
        const data = await requestTranscriptDraft('/api/v1/transcripts/start', {
          method: 'POST',
          body: JSON.stringify({ title: 'Untitled session', ingestion_mode: attempt.allocationMode, operation_id: attempt.operationId }),
          keepalive,
        });
        if (!data.id || !Number.isSafeInteger(data.source_revision)) {
          throw new Error('Consultation allocation acknowledgment was incomplete.');
        }
        if (data.source_revision !== 0 || data.current_draft_text || Array.isArray(data.structured_turns)) {
          const error = new Error('The new consultation changed before its save could be confirmed.');
          error.conflict = true;
          error.definitive = true;
          throw error;
        }
        return { transcriptId: data.id, revision: data.source_revision };
      };

      const sendTranscriptDraft = async (attempt, { keepalive }) => {
        const data = await requestTranscriptDraft(`/api/v1/transcripts/${attempt.transcriptId}/draft`, {
          method: 'PATCH',
          body: JSON.stringify({ text: attempt.text, expected_revision: attempt.revision, operation_id: attempt.operationId }),
          keepalive,
        });
        if (!Number.isSafeInteger(data.revision) || data.text !== attempt.text) {
          throw new Error('Transcript acknowledgment was incomplete.');
        }
        return { transcriptId: attempt.transcriptId, revision: data.revision, versionId: data.version_id, text: data.text };
      };

      const openSavedTranscriptDraft = async (savedTranscriptId) => {
        const workspace = await fetchWorkspace(savedTranscriptId, { allowTranscriptSwitch: true });
        if (!workspace || transcriptId !== savedTranscriptId) return false;
        const url = new URL(window.location.href);
        url.searchParams.set('transcript_id', savedTranscriptId);
        window.history.replaceState({}, '', url.toString());
        return true;
      };

      let openingTranscriptDraft = null;
      const transcriptDraftEditor = createTranscriptDraftEditor({
        allocate: allocateTranscriptDraft,
        send: sendTranscriptDraft,
        setStatus: showDraftSaveStatus,
        onSaved: (saved) => {
          if (!saved.previousId) {
            transcriptSelectionGeneration += 1;
            openingTranscriptDraft = openSavedTranscriptDraft(saved.transcriptId).finally(() => {
              openingTranscriptDraft = null;
            });
          }
          if (saved.transcriptId !== transcriptId) return;
          activeTranscriptHasContent = Boolean(saved.text.trim());
          renderDraft(transcriptDraftEditor.text);
          syncGenerationAvailability(transcriptDraftEditor.text);
          void templateSuggestionController.requestIfEligible();
          syncTranscriptDraftPreview();
        },
      });

      const flushTranscriptDraft = async (options) => {
        if (!(await transcriptDraftEditor.flush(options))) return false;
        if (options?.keepalive || !transcriptDraftEditor.transcriptId || transcriptDraftEditor.transcriptId === transcriptId) return true;
        if (openingTranscriptDraft && await openingTranscriptDraft) return true;
        if (await openSavedTranscriptDraft(transcriptDraftEditor.transcriptId)) return true;
        showDraftSaveStatus('error', 'Transcript saved. Retry opening the consultation.');
        return false;
      };

      const getExpectedSourceRevision = () => {
        if (Array.isArray(workspaceStructuredTurns)) return null;
        if (transcriptDraftEditor.dirty) throw new Error('Save the transcript changes before generating.');
        if (transcriptEditingBlocked() || transcriptDraftEditor.transcriptId !== transcriptId) return null;
        return transcriptDraftEditor.revision;
      };

      const hasCurrentDraftPreview = () => Boolean(
        !transcriptDraftEditor.dirty && transcriptDraftEditor.versionId
        && workspaceRedactionStatus.status === 'succeeded'
        && workspaceRedactionStatus.transcript_version_id === transcriptDraftEditor.versionId
      );

      let draftPreview = null;
      const syncTranscriptDraftPreview = () => {
        const { revision, dirty, savedText } = transcriptDraftEditor;
        if (!transcriptId || transcriptDraftEditor.transcriptId !== transcriptId
          || Array.isArray(workspaceStructuredTurns) || dirty || revision === null || !savedText.trim()
          || transcriptEditingBlocked() || hasCurrentDraftPreview()) {
          if (draftPreview?.timer) window.clearTimeout(draftPreview.timer);
          draftPreview = null;
          return;
        }
        if (draftPreview?.id === transcriptId && draftPreview.revision === revision) return;
        if (draftPreview?.timer) window.clearTimeout(draftPreview.timer);
        const request = { id: transcriptId, revision, timer: null };
        draftPreview = request;
        const run = async (attempt = 1) => {
          request.timer = null;
          if (draftPreview !== request || transcriptEditingBlocked()) return;
          try {
            const response = await csrfFetch(`/api/v1/transcripts/${request.id}/redaction-preview`, {
              method: 'POST',
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ expected_revision: request.revision }),
            });
            if (draftPreview !== request) return;
            const workspace = await fetchWorkspace(request.id, { guardTranscriptId: request.id });
            if (response.ok && workspace && hasCurrentDraftPreview()) return;
          } catch (_) {
            // Retry the same saved revision after a transient request error.
          }
          if (draftPreview === request && attempt < 3) {
            request.timer = window.setTimeout(() => void run(attempt + 1), 12000 * attempt);
          }
        };
        request.timer = window.setTimeout(() => void run(), 12000);
      };

      transcriptSourceInput?.addEventListener('beforeinput', (event) => {
        if (!transcriptEditingBlocked()) return;
        event.preventDefault();
        syncTranscriptSurface();
      });
      transcriptSourceInput?.addEventListener('input', () => {
        if (transcriptSourceInput.readOnly) return;
        const wasDirty = transcriptDraftEditor.dirty;
        transcriptDraftEditor.edit(transcriptSourceInput.value);
        if (transcriptDraftEditor.dirty && !wasDirty) {
          workspaceTranscriptPiiEntities = workspaceTranscriptPiiEntities.filter((entity) => entity.source === 'manual');
          workspaceRedactionStatus = { status: 'not_run' };
          workspaceClinicalNlpStatus = { status: 'not_run' };
          lastPiiRegionSignature = null;
          renderPiiEntities(workspaceTranscriptPiiEntities, { updateTranscriptHighlights: false });
        } else if (wasDirty && !transcriptDraftEditor.dirty && transcriptId) {
          void fetchWorkspace(transcriptId, { guardTranscriptId: transcriptId });
        }
        renderDraft(transcriptDraftEditor.text);
        syncGenerationAvailability(transcriptDraftEditor.text);
        syncTranscriptDraftPreview();
      });
      transcriptSourceInput?.addEventListener('focus', () => syncTranscriptSurface());
      transcriptSourceInput?.addEventListener('blur', () => {
        syncTranscriptSurface();
        void flushTranscriptDraft();
      });
      transcriptDraftRetry?.addEventListener('click', () => void flushTranscriptDraft());

      document.addEventListener('selectionchange', flushDeferredDraftRender);
      document.addEventListener('mouseup', () => window.setTimeout(flushDeferredDraftRender, 0));
      document.addEventListener('keyup', flushDeferredDraftRender);
      activeDraft?.addEventListener?.('blur', flushDeferredDraftRender);

      const canUseWholeFileInput = () => Boolean(transcriptId && hasSttSelection && sttAvailable && activeIngestionMode === 'whole_file');

      const selectedTemplateOption = () => generateOutputTemplateSelect?.selectedOptions?.[0] || null;

      const syncTemplatePickerUi = () => {
        const option = selectedTemplateOption();
        const isEnabled = templatePickerOptions.length > 0;
        if (templatePickerButton) {
          templatePickerButton.disabled = noteGenerationBusy || !isEnabled;
          templatePickerButton.title = !isEnabled ? 'Choose a template for this consultation.' : '';
        }
        if (templatePickerLabel) {
          templatePickerLabel.textContent = option?.dataset?.templateName || option?.textContent?.trim() || 'Choose a template';
        }
        if (templatePickerMode) {
          templatePickerMode.textContent = option?.dataset?.templateMode === 'structured' ? 'Sectioned note' : 'Free text note';
        }
        templatePickerOptions.forEach((button) => {
          const selected = button.dataset.templateId === option?.value;
          button.classList.toggle('active', selected);
          button.closest('[data-template-picker-row]')?.classList.toggle('active', selected);
          button.setAttribute('aria-pressed', selected ? 'true' : 'false');
        });
        syncDictationTemplateSelect();
      };

      const updateTemplatePickerResults = () => {
        const query = (templatePickerSearch?.value || '').trim().toLowerCase();
        if (templatePickerClear) templatePickerClear.hidden = !(templatePickerSearch?.value || '').length;
        let visibleCount = 0;
        templatePickerOptions.forEach((button) => {
          const title = (button.dataset.templateName || '').toLowerCase();
          const description = (button.dataset.templateDescription || '').toLowerCase();
          const matches = !query || title.includes(query) || description.includes(query);
          button.closest('[data-template-picker-row]')?.toggleAttribute('hidden', !matches);
          button.hidden = !matches;
          if (matches) visibleCount += 1;
        });
        if (templatePickerResults && templatePickerOptions.length) {
          templatePickerResults.textContent = visibleCount === 0
            ? 'No templates match your search.'
            : `${visibleCount} ${visibleCount === 1 ? 'template' : 'templates'} available.`;
        }
      };

      const setTemplatePickerBackgroundInert = (inert) => {
        if (inert) {
          templatePickerInertState = [];
          let branch = templatePickerModal;
          while (branch?.parentElement) {
            const parent = branch.parentElement;
            [...parent.children].forEach((sibling) => {
              if (sibling === branch || sibling.contains(templatePickerModal)) return;
              templatePickerInertState.push([sibling, sibling.inert]);
              sibling.inert = true;
            });
            branch = parent;
            if (branch === document.body) break;
          }
          return;
        }
        templatePickerInertState.forEach(([element, wasInert]) => { element.inert = wasInert; });
        templatePickerInertState = [];
      };

      const closeTemplatePicker = () => {
        if (!templatePickerModal) return;
        if (templatePickerModal.hidden || templatePickerModal.dataset.state === 'closing') return;
        const animationToken = ++templatePickerAnimationToken;
        if (templatePickerCloseTimer) {
          window.clearTimeout(templatePickerCloseTimer);
          templatePickerCloseTimer = null;
        }
        templatePickerModal.dataset.state = 'closing';
        templatePickerModal.inert = true;
        templatePickerModal.setAttribute('aria-hidden', 'true');
        templatePickerButton?.setAttribute('aria-expanded', 'false');
        setTemplatePickerBackgroundInert(false);
        const focusTarget = templatePickerOpener?.isConnected && !templatePickerOpener.disabled
          ? templatePickerOpener
          : (!templatePickerButton?.disabled ? templatePickerButton : document.querySelector('[data-workspace-scribe-main]'));
        focusTarget?.focus?.({ preventScroll: true });
        templatePickerOpener = null;
        const finishClose = () => {
          if (animationToken !== templatePickerAnimationToken || templatePickerModal.dataset.state !== 'closing') return;
          templatePickerModal.hidden = true;
          templatePickerModal.dataset.state = '';
          templatePickerModal.inert = false;
          templatePickerModal.removeAttribute('aria-hidden');
          templatePickerCloseTimer = null;
        };
        if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
          finishClose();
          return;
        }
        templatePickerCloseTimer = window.setTimeout(finishClose, 160);
      };

      const openTemplatePicker = () => {
        if (!templatePickerModal || templatePickerButton?.disabled) return;
        ++templatePickerAnimationToken;
        if (templatePickerCloseTimer) {
          window.clearTimeout(templatePickerCloseTimer);
          templatePickerCloseTimer = null;
        }
        templatePickerOpener = document.activeElement instanceof HTMLElement ? document.activeElement : templatePickerButton;
        if (templatePickerSearch) templatePickerSearch.value = '';
        updateTemplatePickerResults();
        templatePickerModal.hidden = false;
        templatePickerModal.inert = false;
        templatePickerModal.removeAttribute('aria-hidden');
        templatePickerModal.dataset.state = 'opening';
        templatePickerButton?.setAttribute('aria-expanded', 'true');
        setTemplatePickerBackgroundInert(true);
        const animationToken = templatePickerAnimationToken;
        if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
          templatePickerModal.dataset.state = 'open';
          if (templatePickerSearch && !templatePickerSearch.closest('[hidden], [inert]')) templatePickerSearch.focus();
          return;
        }
        const dialog = templatePickerModal.querySelector('.template-picker-modal__dialog');
        if (dialog) void window.getComputedStyle(dialog).opacity;
        window.requestAnimationFrame(() => {
          if (animationToken !== templatePickerAnimationToken || templatePickerModal.hidden || templatePickerModal.dataset.state !== 'opening') return;
          templatePickerModal.dataset.state = 'open';
          if (templatePickerSearch && !templatePickerSearch.closest('[hidden], [inert]')) {
            templatePickerSearch.focus();
          }
        });
      };

      const chooseTemplateFromPicker = (templateId) => {
        if (noteGenerationBusy || templatePickerActionInFlight || templatePickerSelectionInFlight || !generateOutputTemplateSelect || !templateId) return;
        if (generateOutputTemplateSelect.value === templateId) {
          closeTemplatePicker();
          return;
        }
        generateOutputTemplateSelect.value = templateId;
        generateOutputTemplateSelect.dispatchEvent(new Event('change', { bubbles: true }));
        void handleOutputTemplateChange();
        closeTemplatePicker();
      };

      const generateTemplateFromPicker = async (button) => {
        const row = button?.closest('[data-template-picker-row]');
        const option = row?.querySelector('[data-template-picker-option]');
        const submitButton = generateOutputForm?.querySelector('button[type="submit"]');
        const templateId = option?.dataset.templateId || '';
        const sourceTranscriptId = transcriptId;
        if (!templateId || !sourceTranscriptId || !generateOutputTemplateSelect || button.disabled || templatePickerActionInFlight || noteGenerationBusy || !isTemplatePickerDirectGenerationAvailable()) return;
        if (templatePickerSelectionInFlight && generateOutputTemplateSelect.value !== templateId) return;
        templatePickerActionInFlight = true;
        syncGenerationAvailability(readActiveDraftText());
        try {
          if (generateOutputTemplateSelect.value !== templateId && !templateChangeInFlight) {
            generateOutputTemplateSelect.value = templateId;
            generateOutputTemplateSelect.dispatchEvent(new Event('change', { bubbles: true }));
          }
          const canContinue = templateChangeInFlight
            ? await handleOutputTemplateChange()
            : true;
          if (canContinue === false) return;
          if (
            transcriptId !== sourceTranscriptId
            || generateOutputTemplateSelect.value !== templateId
            || !generateOutputForm
            || !submitButton
            || submitButton.disabled
            || !isTemplatePickerDirectGenerationAvailable()
            || noteGenerationBusy
          ) return;
          closeTemplatePicker();
          generateOutputForm.requestSubmit();
        } finally {
          templatePickerActionInFlight = false;
          syncGenerationAvailability(readActiveDraftText());
        }
      };

      const navigateFromTemplatePicker = async (event) => {
        const link = event.currentTarget;
        event.preventDefault();
        if (templatePickerActionInFlight || !link?.href) return;
        templatePickerActionInFlight = true;
        link.setAttribute('aria-busy', 'true');
        try {
          if (!(await persistPendingEditorsBeforeWorkspaceSwitch())) return;
          closeTemplatePicker();
          window.location.assign(link.href);
        } finally {
          templatePickerActionInFlight = false;
          link.removeAttribute('aria-busy');
        }
      };

      const templateSuggestionController = createTemplateSuggestionController({
        getTranscriptCharCount: () => Array.isArray(workspaceStructuredTurns)
          ? (transcriptTurnsEditor?.dirty ? 0 : readActiveDraftText().length)
          : (hasBoundTranscriptDraftSource ? transcriptDraftEditor.savedText.length : activeDraft?.textContent?.trim().length || 0),
        templateSelect: generateOutputTemplateSelect,
        suggestionRegion: templateSuggestionRegion,
        suggestionMessage: templateSuggestionMessage,
        useButton: templateSuggestionUse,
        dismissButton: templateSuggestionDismiss,
        getTranscriptId: () => transcriptId,
        isEnabled: () => userAppPreferences.template_suggestions_enabled !== false,
        chooseTemplate: chooseTemplateFromPicker,
      });
      templateSuggestionController.attach();

      const syncDictationTemplateSelect = () => {
        if (!dictationTemplateSelect || !generateOutputTemplateSelect) return;
        if (dictationTemplateSelect.value !== generateOutputTemplateSelect.value) {
          dictationTemplateSelect.value = generateOutputTemplateSelect.value;
        }
      };

      const chooseTemplateFromDictationModal = () => {
        if (!dictationTemplateSelect || !generateOutputTemplateSelect) return;
        if (noteGenerationBusy || templatePickerActionInFlight || templatePickerSelectionInFlight || templateChangeInFlight) {
          syncDictationTemplateSelect();
          return;
        }
        if (generateOutputTemplateSelect.value === dictationTemplateSelect.value) return;
        generateOutputTemplateSelect.value = dictationTemplateSelect.value;
        generateOutputTemplateSelect.dispatchEvent(new Event('change', { bubbles: true }));
      };

      const revertOutputTemplateSelection = () => {
        if (!generateOutputTemplateSelect) return;
        generateOutputTemplateSelect.value = lastSelectedOutputTemplateId || '';
        syncTemplatePickerUi();
        structuredEditor.syncTemplateModeBadge?.();
      };

      const handleOutputTemplateChange = () => {
        if (!generateOutputTemplateSelect) return Promise.resolve(true);
        const requestedTemplateId = generateOutputTemplateSelect.value || '';
        if (templateChangeInFlight) {
          if (requestedTemplateId !== templateChangeTargetId) {
            generateOutputTemplateSelect.value = templateChangeTargetId || '';
            syncTemplatePickerUi();
            structuredEditor.syncTemplateModeBadge?.();
          }
          return templateChangeInFlight;
        }
        templateChangeTargetId = requestedTemplateId;
        templatePickerSelectionInFlight = true;
        syncGenerationAvailability(readActiveDraftText());
        syncDictationControls();
        const pendingOperation = (async () => {
        const currentTemplateId = requestedTemplateId;
        if (isWorkingNoteTargetId(currentRenderedNoteTargetId())) {
          if (discardEmptyWorkingNoteDraft()) {
            structuredEditor.syncStructuredTemplateUi();
            syncTemplatePickerUi();
            lastSelectedOutputTemplateId = currentTemplateId;
            return true;
          }
          if (noteEditorDirty) {
            const saved = await persistNoteEditsUntilDrained({ keepalive: false });
            if (!saved) {
              showFlash('Save or clear the working note before changing template.', 'error');
              revertOutputTemplateSelection();
              return false;
            }
          }
          if (activeWorkingNote?.mode) {
            structuredEditor.syncTemplateModeBadge?.();
            syncTemplatePickerUi();
            lastSelectedOutputTemplateId = currentTemplateId;
            return true;
          }
        }
        structuredEditor.syncStructuredTemplateUi();
        syncTemplatePickerUi();
        lastSelectedOutputTemplateId = currentTemplateId;
        return true;
        })();
        const wrappedOperation = pendingOperation.finally(() => {
          if (templateChangeInFlight === wrappedOperation) {
            templateChangeInFlight = null;
            templateChangeTargetId = null;
            templatePickerSelectionInFlight = false;
            syncGenerationAvailability(readActiveDraftText());
            syncDictationControls();
          }
        });
        templateChangeInFlight = wrappedOperation;
        return wrappedOperation;
      };

      const setRetryAvailability = (canRetry, retryExpired = false, retryJobId = null) => {
        if (retryIngestionForm) {
          retryIngestionForm.hidden = !canRetry;
        }
        if (retryIngestionTrigger) {
          retryIngestionTrigger.dataset.retryAvailable = canRetry ? 'true' : 'false';
          retryIngestionTrigger.hidden = !canRetry;
          retryIngestionTrigger.disabled = !canRetry;
        }
        if (retryTranscriptIdInput) {
          retryTranscriptIdInput.value = transcriptId || '';
        }
        if (retryIngestionJobIdInput) retryIngestionJobIdInput.value = retryJobId || '';
        if (retryIngestionExpired) {
          retryIngestionExpired.hidden = !retryExpired;
        }
      };

      const renderDeepgramStreamGap = (gap, transcript) => {
        activeTranscriptStreamGap = gap && typeof gap.stream_id === 'string' ? gap : null;
        activeTranscriptStreamGapRetryAvailable = Boolean(gap?.recovery_job_retry_available);
        if (!deepgramGapRegion) return;
        const currentGap = activeTranscriptStreamGap;
        deepgramGapRegion.hidden = !currentGap;
        if (!currentGap) return;
        const ingestionRetryAvailable = activeTranscriptStreamGapRetryAvailable;
        const recoveryInProgress = Boolean(currentGap.recovery_in_progress);
        if (deepgramGapMessage) {
          if (recoveryInProgress) {
            deepgramGapMessage.textContent = 'A live transcription recovery is queued or processing. This interval remains blocked until it is applied.';
          } else if (currentGap.recovery_available) {
            deepgramGapMessage.textContent = `A live audio interval was not committed. Retained audio is available${currentGap.recovery_expires_at ? ` until ${new Date(currentGap.recovery_expires_at).toLocaleString()}` : ''}.`;
          } else if (ingestionRetryAvailable) {
            deepgramGapMessage.textContent = 'The stream recovery has a failed transcription job. Use the failed-audio retry action above for its retained source.';
          } else {
            deepgramGapMessage.textContent = 'A live audio interval was not committed and no server recovery audio is available. You can discard the unresolved interval.';
          }
        }
        if (deepgramGapRetryButton) {
          deepgramGapRetryButton.hidden = !currentGap.recovery_available || recoveryInProgress;
          deepgramGapRetryButton.disabled = streamGapActionBusy;
        }
        if (deepgramGapDiscardButton) {
          deepgramGapDiscardButton.hidden = recoveryInProgress || ingestionRetryAvailable;
          deepgramGapDiscardButton.disabled = streamGapActionBusy;
        }
      };

      const canUseLiveInput = () => Boolean(transcriptId && hasSttSelection && sttAvailable && activeIngestionMode === 'live_chunked');

      const defaultMicStatusState = () => {
        if (!transcriptId) return { message: 'Create or open a consultation to begin.', kind: '' };
        if (activeIngestionMode === 'live_chunked') {
          if (latestIngestionJobStatus === 'failed' && latestIngestionErrorMessage) {
            return { message: latestIngestionErrorMessage, kind: 'error' };
          }
          if (!hasSttSelection) {
            return { message: 'Live capture is not ready for your team yet.', kind: 'error' };
          }
          if (!sttAvailable) {
            return { message: sttStatusMessage || 'Live capture is not available right now.', kind: 'error' };
          }
          return { message: 'Ready for live capture. Press Start live capture when you are ready.', kind: '' };
        }
        if (activeIngestionMode !== 'whole_file') return { message: `This consultation is in ${friendlyModeLabel(activeIngestionMode)}.`, kind: '' };
        if (!hasSttSelection) {
          return { message: 'Uploading recordings is not ready for your team yet.', kind: 'error' };
        }
        if (!sttAvailable) {
          return { message: sttStatusMessage || 'Uploading recordings is not available right now.', kind: 'error' };
        }
        return { message: 'Ready to upload a recording or capture voice-only audio from your microphone.', kind: '' };
      };

      const hasSelectableOptions = (select) => {
        if (!select) return false;
        return [...select.options].some((option) => option.value);
      };

      const selectedWorkingNoteMode = () => {
        const lockedMode = activeWorkingNote?.mode || '';
        if (lockedMode) return lockedMode;
        return selectedTemplateOption()?.dataset?.templateMode === 'structured' ? 'structured' : 'freeform';
      };

      const buildWorkingNotePayload = (serializedEditor, expectedUpdatedAt = null) => {
        if (serializedEditor?.mode === 'structured') {
          const sections = {};
          (serializedEditor.sections || []).forEach((section) => {
            const sectionKey = section.section_key || '';
            const lines = String(section.text || '')
              .split('\n')
              .map((line) => line.trim())
              .filter(Boolean);
            if (sectionKey && lines.length > 0) {
              sections[sectionKey] = lines;
            }
          });
          return {
            mode: 'structured',
            expected_updated_at: expectedUpdatedAt,
            structured_note: { profile: 'emis', sections },
          };
        }
        return {
          mode: 'freeform',
          expected_updated_at: expectedUpdatedAt,
          freeform_text: serializedEditor?.edited_output_text || '',
        };
      };

      const workingNoteContentLineCount = (workingNote) => {
        if (workingNote?.mode === 'structured') {
          return Object.values(workingNote.structured_note?.sections || {}).reduce((count, lines) => (
            count + (Array.isArray(lines) ? lines.filter((line) => String(line || '').trim().length > 0).length : 0)
          ), 0);
        }
        return String(workingNote?.freeform_text || '')
          .split('\n')
          .filter((line) => line.trim().length > 0)
          .length;
      };

      const createWorkingNoteEditorContentTracker = (initialCount = 0) => {
        let contentCount = Math.max(0, Number(initialCount) || 0);
        const lineContent = new WeakMap();
        return {
          seed(input) {
            lineContent.set(input, Boolean(input.value.trim()));
          },
          track(input) {
            const hasContent = Boolean(input.value.trim());
            const previouslyHadContent = lineContent.get(input);
            lineContent.set(input, hasContent);
            if (previouslyHadContent === undefined || previouslyHadContent === hasContent) return;
            contentCount += hasContent ? 1 : -1;
          },
          hasContent() {
            return contentCount > 0;
          },
          count() {
            return contentCount;
          },
        };
      };

      let workingNoteEditorContentTracker = createWorkingNoteEditorContentTracker(workingNoteContentLineCount(activeWorkingNote));

      const resetWorkingNoteEditorContent = (workingNote = activeWorkingNote) => {
        workingNoteEditorContentTracker = createWorkingNoteEditorContentTracker(workingNoteContentLineCount(workingNote));
      };

      const isWorkingNoteEditorInput = (input) => (
        input instanceof HTMLTextAreaElement
        && (input.hasAttribute('data-structured-line-input') || input.hasAttribute('data-freeform-note-input'))
      );

      const seedWorkingNoteEditorLineContent = (input) => {
        if (!isWorkingNoteEditorInput(input) || !isWorkingNoteTargetId(currentRenderedNoteTargetId())) return;
        workingNoteEditorContentTracker.seed(input);
      };

      const trackWorkingNoteEditorLineContent = (input) => {
        if (!isWorkingNoteEditorInput(input) || !isWorkingNoteTargetId(currentRenderedNoteTargetId())) return;
        workingNoteEditorContentTracker.track(input);
      };

      const collectWorkingNote = () => {
        const mode = dirtyNoteMode || currentRenderedNoteMode();
        const renderedUpdatedAt = currentNoteUpdatedAt();
        const expectedUpdatedAt = renderedUpdatedAt === null
          ? activeWorkingNote?.updated_at || null
          : renderedUpdatedAt || null;
        const serializedEditor = structuredEditor?.serializeCurrentNoteEditor?.({
          mode,
        }) || { mode };
        return buildWorkingNotePayload(serializedEditor, expectedUpdatedAt);
      };

      const workingNoteHasContent = () => {
        if (isWorkingNoteTargetId(currentRenderedNoteTargetId())) {
          return workingNoteEditorContentTracker.hasContent();
        }
        return workingNoteContentLineCount(activeWorkingNote) > 0;
      };

      const isDiscardableEmptyWorkingNoteDraft = () => (
        isWorkingNoteTargetId(currentRenderedNoteTargetId())
        && noteEditorDirty
        && !workingNoteHasContent()
        && !activeWorkingNote?.mode
      );

      const setWorkingNoteStatus = (message = '') => {
        if (structuredCopyStatus && isWorkingNoteTargetId(currentRenderedNoteTargetId())) {
          structuredCopyStatus.textContent = message || 'Working note. Your own notes used as context for generation.';
        }
      };

      const discardEmptyWorkingNoteDraft = () => {
        if (!isDiscardableEmptyWorkingNoteDraft()) return false;
        clearNoteEditorDirty();
        setWorkingNoteStatus();
        return true;
      };

      const splitTopicsForPlaceholders = (draft) => (Array.isArray(draft?.topics) ? draft.topics : [])
        .filter((topic) => topic?.disposition === 'separate_note' && String(topic?.title || '').trim())
        .map((topic, index) => ({
          topicUuid: String(topic.topic_uuid || `topic-${index}`),
          title: String(topic.title).trim().replace(/\s+/g, ' '),
          isPrimary: Boolean(topic.is_primary),
          order: index,
        }));

      const splitPlaceholderId = (topic) => `split-placeholder:${transcriptId}:${topic.topicUuid}`;
      const splitSlotKey = (topic) => `split-slot:${transcriptId}:${topic.topicUuid}`;
      const splitPlaceholderStatus = (phase, failurePresentation = null) => {
        if (phase === 'generation_queued') return { status: 'queued', label: 'Queued' };
        if (phase === 'failed' || splitBatchTerminalStatuses.has(phase)) {
          return {
            status: 'failed',
            label: generationFailureMessage(failurePresentation),
          };
        }
        return { status: 'processing', label: phase === 'verifying' ? 'Checking' : 'Processing' };
      };

      const buildSplitDisplayDocuments = (noteDocuments = []) => {
        if (!splitPlaceholderState?.topics?.length) return noteDocuments;
        const visibleTopics = splitPlaceholderState.topics.filter(
          (topic) => !splitPlaceholderState.deletedTopicUuids?.has(topic.topicUuid),
        );
        const materializedDocumentIdsByTopicUuid = splitPlaceholderState.materializedDocumentIdsByTopicUuid || {};
        const phase = splitPlaceholderState.phase || latestSplitBatch?.status || 'generation_queued';
        const displayTopics = visibleTopics.map((topic) => {
          const materializedDocumentId = materializedDocumentIdsByTopicUuid[topic.topicUuid];
          const candidate = materializedDocumentId
            ? noteDocuments.find((document) => document?.id === materializedDocumentId)
            : null;
          if (candidate) {
            return { ...candidate, split_slot_key: splitSlotKey(topic), split_topic_uuid: topic.topicUuid };
          }
          const failurePresentation = latestSplitBatch?.failure_presentation || splitPlaceholderState.failurePresentation;
          const placeholderState = splitPlaceholderStatus(phase, failurePresentation);
          return {
            id: splitPlaceholderId(topic),
            kind: 'split_placeholder',
            split_placeholder: true,
            split_slot_key: splitSlotKey(topic),
            split_topic_uuid: topic.topicUuid,
            title: topic.title,
            status: placeholderState.status,
            split_generation_phase: phase,
            split_generation_started_at: latestSplitBatch?.active_since || splitPlaceholderState.activeSince,
            split_generation_status_label: placeholderState.label,
            failure_presentation: failurePresentation,
            document_mode: 'freeform',
            generator_type: 'template',
            order: topic.order,
          };
        });
        const splitDocumentIds = new Set(displayTopics
          .filter((document) => !document?.split_placeholder)
          .map((document) => document.id));
        const otherDocuments = noteDocuments.filter((document) => {
          return !splitDocumentIds.has(document.id);
        });
        return [...otherDocuments, ...displayTopics];
      };

      const startSplitPlaceholderBatch = ({ draft, batchId = null, phase = 'generation_queued', pendingBatchId = false, materializedDocumentIdsByTopicUuid = null, deletedTopicUuids = null, activeSince = null, failurePresentation = null } = {}) => {
        const topics = splitTopicsForPlaceholders(draft);
        if (!transcriptId || !topics.length) return;
        splitBatchFallbackState = null;
        const topicSignature = topics.map((topic) => `${topic.topicUuid}:${topic.title}`).join('|');
        const sameBatchTopics = splitPlaceholderState
          && splitPlaceholderState.transcriptId === transcriptId
          && splitPlaceholderState.batchId === batchId
          && splitPlaceholderState.topicSignature === topicSignature;
        const primaryTopic = topics.find((topic) => topic.isPrimary) || topics[0];
        splitPlaceholderState = {
          transcriptId,
          batchId: batchId || splitPlaceholderState?.batchId || null,
          phase,
          activeSince,
          failurePresentation,
          pendingBatchId,
          topicSignature,
          topics,
          deletedTopicUuids: new Set(Array.isArray(deletedTopicUuids) ? deletedTopicUuids.map(String) : []),
          materializedDocumentIdsByTopicUuid: materializedDocumentIdsByTopicUuid || (sameBatchTopics ? splitPlaceholderState.materializedDocumentIdsByTopicUuid : {}),
          selectedSlotKey: selectedNoteSlotKey || (primaryTopic ? splitSlotKey(primaryTopic) : null),
        };
        workspaceNoteDocuments = buildSplitDisplayDocuments(workspaceNoteHistoryDocuments);
        const selectedSlot = workspaceNoteDocuments.find((document) => document.split_slot_key === splitPlaceholderState.selectedSlotKey);
        if (selectedSlot) {
          selectedNoteSlotKey = selectedSlot.split_slot_key;
          selectedNoteDocumentId = selectedSlot.id;
        }
        setTab('output');
        renderSelectedNote?.();
        syncGenerationAvailability(readActiveDraftText());
      };

      const reconcileSplitPlaceholderState = ({ draft, batch, noteDocuments } = {}) => {
        if (!transcriptId) {
          splitPlaceholderState = null;
          return noteDocuments;
        }
        const draftIsConfirmed = draft?.status === 'confirmed';
        const batchId = batch?.batch_id || null;
        const batchIsRelevant = Boolean(batchId && (splitBatchInFlightStatuses.has(batch?.status) || splitBatchTerminalStatuses.has(batch?.status)));
        if (batchIsRelevant && Array.isArray(batch.submitted_tiles)) {
          const frozenDraft = {
            status: 'confirmed',
            topics: batch.submitted_tiles.map((tile) => ({
              topic_uuid: String(tile.topic_uuid),
              title: String(tile.title || 'Note'),
              is_primary: Boolean(tile.is_primary),
              disposition: 'separate_note',
            })),
          };
          if (!splitPlaceholderState || splitPlaceholderState.transcriptId !== transcriptId || splitPlaceholderState.batchId !== batchId) {
            startSplitPlaceholderBatch({
              draft: frozenDraft,
              batchId,
              phase: batch.status,
              materializedDocumentIdsByTopicUuid: batch.materialized_document_ids_by_topic_uuid || {},
              deletedTopicUuids: batch.deleted_topic_uuids,
              activeSince: batch.active_since,
              failurePresentation: batch.failure_presentation,
            });
          } else {
            splitPlaceholderState.phase = batch.status;
            splitPlaceholderState.materializedDocumentIdsByTopicUuid = batch.materialized_document_ids_by_topic_uuid || {};
            splitPlaceholderState.deletedTopicUuids = new Set(Array.isArray(batch.deleted_topic_uuids) ? batch.deleted_topic_uuids.map(String) : []);
            splitPlaceholderState.activeSince = batch.active_since || splitPlaceholderState.activeSince;
            splitPlaceholderState.failurePresentation = batch.failure_presentation || splitPlaceholderState.failurePresentation;
          }
          splitBatchFallbackState = null;
          return buildSplitDisplayDocuments(noteDocuments);
        }
        if (draft?.status === 'active' && splitPlaceholderState) {
          splitPlaceholderState = null;
          splitBatchFallbackState = null;
          return noteDocuments;
        }
        if (batchIsRelevant && !draftIsConfirmed) {
          splitBatchFallbackState = { batchId, phase: batch.status, activeSince: batch.active_since, failurePresentation: batch.failure_presentation };
          return noteDocuments;
        }
        splitBatchFallbackState = null;
        if ((!splitPlaceholderState || (batchId && splitPlaceholderState.batchId !== batchId)) && draftIsConfirmed && batchIsRelevant) {
          startSplitPlaceholderBatch({
            draft,
            batchId,
            phase: batch.status,
            materializedDocumentIdsByTopicUuid: batch.materialized_document_ids_by_topic_uuid || {},
            deletedTopicUuids: batch.deleted_topic_uuids,
            activeSince: batch.active_since,
            failurePresentation: batch.failure_presentation,
          });
        }
        if (!splitPlaceholderState || splitPlaceholderState.transcriptId !== transcriptId) return noteDocuments;
        if (batchId && (!splitPlaceholderState.batchId || batchId === splitPlaceholderState.batchId)) {
          splitPlaceholderState.batchId = batchId;
          splitPlaceholderState.phase = batch?.status || splitPlaceholderState.phase;
          splitPlaceholderState.activeSince = batch?.active_since || splitPlaceholderState.activeSince;
          splitPlaceholderState.failurePresentation = batch?.failure_presentation || splitPlaceholderState.failurePresentation;
          splitPlaceholderState.materializedDocumentIdsByTopicUuid = batch?.materialized_document_ids_by_topic_uuid || {};
          splitPlaceholderState.pendingBatchId = false;
          splitPlaceholderState.deletedTopicUuids = new Set(
            Array.isArray(batch?.deleted_topic_uuids) ? batch.deleted_topic_uuids.map(String) : [],
          );
        }
        return buildSplitDisplayDocuments(noteDocuments);
      };

      const splitGenerationBatchActive = () => Boolean(
        (splitPlaceholderState && splitBatchInFlightStatuses.has(splitPlaceholderState.phase))
        || (splitBatchFallbackState && splitBatchInFlightStatuses.has(splitBatchFallbackState.phase)),
      );

      const renderSplitBatchFallback = () => {
        if (!splitBatchFallbackState || !latestGeneratedOutput) return;
        clearDelayedGenerationStatus(latestGeneratedOutput);
        const phase = splitBatchFallbackState.phase || 'generation_queued';
        if (phase === 'failed') {
          latestGeneratedOutput.innerHTML = `<span class="text-slate">${generationFailureMessage(splitBatchFallbackState.failurePresentation)}</span>${generationFailureDetailsHtml(splitBatchFallbackState.failurePresentation, { formatTime: formatWorkspaceCreatedAt })}`;
          return;
        }
        const message = phase === 'generation_queued'
          ? 'Preparing your split notes...'
          : phase === 'verifying'
            ? 'Checking your split notes...'
            : 'Generating your split notes...';
        latestGeneratedOutput.innerHTML = generationLoadingHtml({ label: 'split notes', message });
        scheduleDelayedGenerationStatus(latestGeneratedOutput, {
          since: splitBatchFallbackState.activeSince,
          message: 'This is taking a little longer than usual. We’re still working on your note.',
        });
      };

      const syncGenerationAvailability = (draftText = '') => {
        const hasDraft = Boolean(draftText && draftText.trim());
        const hasDictation = Boolean(lastSavedDictationText && lastSavedDictationText.trim());
        const hasWorkingNote = workingNoteHasContent();
        const generationBusy = noteGenerationBusy;
        const splitBatchActive = splitGenerationBatchActive();
        const transcriptWaitingForText = ['queued', 'processing'].includes(latestIngestionJobStatus || '')
          || ['queued', 'transcribing', 'processing', 'uploading'].includes(currentTranscriptStatus || '');
        const selectedTemplateId = generateOutputTemplateSelect?.value || '';
        const selectedQuickActionId = runQuickActionSelect?.value || '';
        const hasSteeringText = Boolean(quickActionContextInput?.value?.trim());
        const hasGenerationSource = hasDraft || hasWorkingNote || hasDictation || transcriptWaitingForText;
        const canChooseTemplate = Boolean(transcriptId && hasLlmSelection && hasSelectableOptions(generateOutputTemplateSelect));
        const canGenerateNote = Boolean(transcriptId && hasLlmSelection && selectedTemplateId && hasGenerationSource);
        const canGenerateTemplateFromPicker = Boolean(canGenerateNote && isTemplatePickerDirectGenerationAvailable());
        const followupComposerBlocked = followupWorkspace?.dataset.followupComposerBlocked === 'true';
        const canUseFollowupRequest = Boolean(transcriptId && hasLlmSelection && hasGenerationSource && !followupComposerBlocked);
        const canChooseQuickAction = Boolean(canUseFollowupRequest && hasSelectableOptions(runQuickActionSelect));
        const canGenerateFollowup = Boolean(canUseFollowupRequest && hasSteeringText);
        const canUsePrimaryFollowupAction = Boolean(canUseFollowupRequest && (selectedQuickActionId || hasSteeringText));

        if (generateOutputTemplateSelect) {
          generateOutputTemplateSelect.disabled = generationBusy || splitBatchActive || !canChooseTemplate || templatePickerSelectionInFlight;
        }
        if (templatePickerButton) {
          templatePickerButton.disabled = generationBusy || splitBatchActive || !canChooseTemplate || templatePickerSelectionInFlight;
        }
        templatePickerOptions.forEach((button) => {
          button.disabled = generationBusy || splitBatchActive || !canChooseTemplate || templatePickerActionInFlight || templatePickerSelectionInFlight;
        });
        syncTemplatePickerDirectGenerationVisibility();
        templatePickerActionButtons.forEach((button) => {
          button.disabled = generationBusy || splitBatchActive || !canGenerateTemplateFromPicker || templatePickerActionInFlight || templatePickerSelectionInFlight;
        });
        if (generationBusy) closeTemplatePicker();
        const generateOutputButton = generateOutputForm?.querySelector('button[type="submit"]');
        if (generateOutputButton) {
          generateOutputButton.disabled = generationBusy || splitBatchActive || multipleProblemsSavePending || !canGenerateNote || templatePickerSelectionInFlight;
          const hasGeneratedNotes = workspaceNoteDocuments.some((document) => (
            document?.kind !== 'working_note' && !document?.split_placeholder
          ));
          const label = generateOutputButton.querySelector('[data-generate-output-label]');
          if (label) label.textContent = hasGeneratedNotes ? 'Regenerate' : 'Create';
          else generateOutputButton.dataset.generationAction = hasGeneratedNotes ? 'regenerate' : 'create';
          const icon = generateOutputButton.querySelector('[data-lucide]');
          if (icon) {
            icon.setAttribute('data-lucide', hasGeneratedNotes ? 'rotate-ccw' : 'zap');
            refreshIcons(generateOutputButton);
          }
        }

        if (runQuickActionSelect) {
          runQuickActionSelect.disabled = generationBusy || !canChooseQuickAction;
        }
        if (quickActionComboboxToggle) {
          quickActionComboboxToggle.disabled = generationBusy || !canChooseQuickAction;
        }
        if (runQuickActionTrigger) {
          runQuickActionTrigger.disabled = !canUsePrimaryFollowupAction;
        }
        if (quickActionContextInput) {
          quickActionContextInput.disabled = !canUseFollowupRequest;
        }
        if (quickActionContextRecordButton) {
          const voiceUnavailable = quickActionContextRecordButton.dataset.voiceUnavailable === 'true';
          quickActionContextRecordButton.disabled = !canUseFollowupRequest || voiceUnavailable;
        }

        if (generateFollowupTrigger) {
          generateFollowupTrigger.disabled = !canGenerateFollowup;
        }
        syncSplitSuggestionReadiness();
      };

      const isTranscriptWaitingForText = () => ['queued', 'processing'].includes(latestIngestionJobStatus || '')
        || ['queued', 'transcribing', 'processing', 'uploading'].includes(currentTranscriptStatus || '');

      const setMicButtons = (isRecording) => {
        const liveMode = activeIngestionMode === 'live_chunked';
        const canUseRecorder = liveMode ? canUseLiveInput() : canUseWholeFileInput();
        localBusyProtected.forEach((button) => {
          if (newSessionControls.includes(button)) {
            return;
          }
          const initiallyDisabled = protectedInitialDisabled.get(button) ?? false;
          if (button === retryIngestionTrigger) {
            const retryAvailable = button.dataset.retryAvailable === 'true';
            button.disabled = isRecording || !retryAvailable;
            return;
          }
          button.disabled = isRecording || initiallyDisabled;
        });
        if (audioActionTrigger) {
          audioActionTrigger.hidden = liveMode;
          audioActionTrigger.disabled = isRecording || liveMode || !canUseWholeFileInput();
        }
        if (recordingModeSelect) {
          recordingModeSelect.disabled = isRecording || !transcriptId;
          recordingModeSelect.title = !transcriptId ? 'Create or open a consultation to choose the recording mode.' : '';
          syncRecordingModeControl();
        }
        if (recordingModeDropdown) recordingModeDropdown.disabled = isRecording || !transcriptId;
        recordingModeOptions.forEach((option) => { option.disabled = isRecording || !transcriptId; });
        if (fileInput) {
          fileInput.disabled = isRecording || liveMode || !canUseWholeFileInput();
        }
        if (recordToggleButton) {
          recordToggleButton.disabled = !isRecording && !canUseRecorder;
          recordToggleButton.title = (!isRecording && !canUseRecorder && !sttAvailable && sttStatusMessage) ? sttStatusMessage : '';
        }
        if (recordToggleLabel) {
          if (isRecording) {
            recordToggleLabel.textContent = 'Stop';
          } else {
            recordToggleLabel.textContent = liveMode ? 'Start live capture' : 'Start recording';
          }
        }
        const recordToggleIcon = getRecordToggleIcon();
        if (recordToggleIcon) {
          recordToggleIcon.dataset.lucide = isRecording
            ? 'square'
            : (liveMode ? 'circle-plus' : 'disc');
          refreshIcons(recordToggleIcon.parentElement || recordToggleIcon);
        }
        if (audioActionTrigger) {
          audioActionTrigger.title = (!isRecording && !canUseWholeFileInput() && !sttAvailable && sttStatusMessage) ? sttStatusMessage : '';
        }
        if (fileInput) {
          fileInput.title = (!isRecording && !canUseWholeFileInput() && !sttAvailable && sttStatusMessage) ? sttStatusMessage : '';
        }
        captureController?.syncDisplayedDuration?.();
        telehealthUi?.sync?.();
        syncTranscriptSurface();
      };

      const setNewSessionAvailability = (canCreate, message) => {
        newSessionControls.forEach((button) => {
          button.disabled = false;
          if (canCreate || !message) {
            delete button.dataset.newSessionBlockMessage;
          } else {
            button.dataset.newSessionBlockMessage = message;
          }
        });
      };

      const selectedRecordingMode = () => (
        recordingModeSelect?.value
        || activeIngestionMode
        || userAppPreferences.preferred_recording_mode
        || 'whole_file'
      );

      const shouldWarnBeforeRecordingCurrentConsult = () => {
        if (currentTranscriptStatus !== 'ready') return false;
        if (!activeTranscriptHasContent) return false;
        if (!latestSuccessfulIngestionCompletedAt) return false;
        const completedAtMs = Date.parse(latestSuccessfulIngestionCompletedAt);
        if (!Number.isFinite(completedAtMs)) return false;
        return Date.now() - completedAtMs > STALE_CONSULT_RECORDING_WARNING_MS;
      };

      const promptConsultBoundaryChoice = () => new Promise((resolve) => {
        if (!consultBoundaryModal) {
          resolve(window.confirm('Start recording or make a new consult?') ? 'start' : 'cancel');
          return;
        }
        let settled = false;
        const finish = (choice) => {
          if (settled) return;
          settled = true;
          consultBoundaryModal.hidden = true;
          consultBoundaryStartButton?.removeEventListener('click', startHandler);
          consultBoundaryNewButton?.removeEventListener('click', newHandler);
          consultBoundaryCancelButtons.forEach((button) => button.removeEventListener('click', cancelHandler));
          document.removeEventListener('keydown', keyHandler);
          resolve(choice);
        };
        const startHandler = () => finish('start');
        const newHandler = () => finish('new');
        const cancelHandler = () => finish('cancel');
        const keyHandler = (event) => {
          if (event.key === 'Escape') finish('cancel');
        };
        consultBoundaryStartButton?.addEventListener('click', startHandler);
        consultBoundaryNewButton?.addEventListener('click', newHandler);
        consultBoundaryCancelButtons.forEach((button) => button.addEventListener('click', cancelHandler));
        document.addEventListener('keydown', keyHandler);
        consultBoundaryModal.hidden = false;
        consultBoundaryStartButton?.focus();
      });

      const createNewConsultForRecording = async ({ message = 'New consultation started. Recording will begin here.' } = {}) => {
        const sourceTranscriptId = transcriptId;
        const sourceSelectionGeneration = transcriptSelectionGeneration;
        const sourceIsExample = activeTranscriptIsExample;
        if (!await waitForGenerationSubmission()) return false;
        if (!(await persistPendingEditorsBeforeWorkspaceSwitch())) return false;
        if (transcriptId !== sourceTranscriptId
          || transcriptSelectionGeneration !== sourceSelectionGeneration
          || (sourceIsExample && !activeTranscriptIsExample)) return false;
        const mode = selectedRecordingMode();
        const response = await csrfFetch('/api/v1/transcripts/start', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'Untitled session', ingestion_mode: mode }),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not create a new consultation.'));
        }
        const transcript = await response.json();
        const newTranscriptId = transcript?.id;
        if (!newTranscriptId) {
          throw new Error('Could not open the new consultation.');
        }
        if (transcriptId !== sourceTranscriptId
          || transcriptSelectionGeneration !== sourceSelectionGeneration
          || (sourceIsExample && !activeTranscriptIsExample)) return false;
        const workspace = await fetchWorkspace(newTranscriptId, { allowTranscriptSwitch: true });
        if (!workspace) {
          throw new Error('Could not open the new consultation.');
        }
        const url = new URL(window.location.href);
        url.searchParams.set('transcript_id', newTranscriptId);
        window.history.pushState({}, '', url.toString());
        showFlash(message, 'success');
        return true;
      };

      const ensureNormalConsultation = createExampleConsultationBoundary({
        isExample: () => activeTranscriptIsExample,
        createConsultation: () => createNewConsultForRecording({ message: 'New consultation started.' }),
      });
      const initializeExampleConsultation = createExampleConsultationInitializer({
        pending: exampleConsultationPending,
        hasSelectedTranscript: () => Boolean(transcriptId)
          || transcriptDraftEditor.dirty
          || transcriptSelectionGeneration !== initialTranscriptSelectionGeneration,
        createExample: async () => {
          const response = await csrfFetch('/api/v1/transcribe/example-consultation', {
            method: 'POST',
            credentials: 'include',
          });
          if (!response.ok) throw new Error('Could not open the example consultation.');
          return (await response.json())?.id || null;
        },
        canOpenTranscript: () => !transcriptId
          && !transcriptDraftEditor.dirty
          && transcriptSelectionGeneration === initialTranscriptSelectionGeneration,
        openTranscript: async (exampleTranscriptId) => {
          const workspace = await fetchWorkspace(exampleTranscriptId, { allowTranscriptSwitch: true });
          if (!workspace) throw new Error('Could not open the example consultation.');
          const url = new URL(window.location.href);
          url.searchParams.set('transcript_id', exampleTranscriptId);
          window.history.replaceState({}, '', url.toString());
        },
        refreshWorkspace: async () => { await fetchWorkspace(); },
        onError: () => showFlash('Could not open the example consultation. Refresh the page to try again.', 'error'),
      });

      const confirmBeforeStartRecording = async () => {
        if (!(await persistPendingEditorsBeforeWorkspaceSwitch())) {
          showFlash('Save pending editor changes before starting another recording.', 'error');
          return false;
        }
        if (activeTranscriptIsExample) {
          try {
            return await ensureNormalConsultation();
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
            return false;
          }
        }
        if (!shouldWarnBeforeRecordingCurrentConsult()) return true;
        const choice = await promptConsultBoundaryChoice();
        if (choice === 'start') return flushTranscriptDraft();
        if (choice !== 'new') return false;
        try {
          return await createNewConsultForRecording();
        } catch (error) {
          showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
          return false;
        }
      };

      const syncTranscriptTitleIfNeeded = async () => {
        if (!transcriptId || !renameTitleInput) return;
        const nextTitle = renameTitleInput.value.trim();
        if (nextTitle === currentTranscriptTitle) return;
        const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}`, {
          method: 'PATCH',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: nextTitle || null }),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not update the session title.'));
        }
        currentTranscriptTitle = nextTitle;
      };

        captureController = createAudioCaptureController({
        dom: {
          audioActionTrigger,
          fileInput,
          micTimer,
          micVisualizer,
          recordToggleButton,
          silencePrompt,
          silencePromptDismiss,
          uploadForm,
          pendingAudioRetryRegion,
          pendingAudioRetryMessage,
          pendingAudioRetryButton,
          pendingAudioDiscardButton,
          deepgramInterim,
        },
        config: {
          batchUploadSuccessMessage: 'Recording sent to be turned into text.',
          batchVadPreRollMs,
          batchRolloverConflictRetryMs,
          batchRolloverMaxBytes,
          batchRolloverMaxDurationMs,
          batchVadSilenceThresholdMs,
          batchVadTrailingBufferMs,
          liveChunkOverlapMs,
          liveMaxChunkMs,
          liveMinChunkMs,
          liveChunkRateLimitRetryMs,
          liveChunkUploadMinIntervalMs,
          liveOnnxBasePath: liveVadOnnxBasePath,
          livePostRollTrimMs,
          livePreRollMs,
          liveRestartDelayMs,
          liveSilenceThresholdMs,
          liveVadAssetBasePath,
          liveVadModel,
          liveVadOnnxBasePath,
          liveVadSampleRate,
          vadSilencePromptMs: 30000,
        },
        canUseLiveInput,
        canUseWholeFileInput,
        beforeUploadFileSelected: async () => {
          try {
            if (!(await ensureNormalConsultation())) return false;
            if (await flushTranscriptDraft()) return true;
            showFlash('Save the transcript edits before uploading a recording.', 'error');
            return false;
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
            return false;
          }
        },
        getState: () => ({
          transcriptId,
          activeIngestionMode,
          nextLiveChunkSequenceNo,
          latestIngestionJobStatus,
          deepgramLiveStreamingAvailable,
        }),
        setNextLiveChunkSequenceNo: (value, uploadTranscriptId) => {
          if (uploadTranscriptId !== transcriptId) return;
          nextLiveChunkSequenceNo = Math.max(nextLiveChunkSequenceNo, value);
        },
        getDefaultMicStatusState: defaultMicStatusState,
        syncTranscriptTitleIfNeeded,
        confirmBeforeStartRecording,
        onCaptureStopped: () => {
          if (!recordingDiarizationEnabledSnapshot) return;
          recordingDiarizationEnabledSnapshot = false;
          if (userAppPreferences.diarization_warning_acknowledged === true || diarizationStopWarningShownThisPage) return;
          diarizationStopWarningShownThisPage = true;
          window.showToast?.('Speaker labels may change when recording resumes or reconnects.', 'info', 6000);
          void persistUserAppPreferences({ diarization_warning_acknowledged: true }).catch(() => {});
        },
        finalizeLiveCapture: async ({ keepalive = false, transcriptId: targetTranscriptId = transcriptId } = {}) => {
          if (!targetTranscriptId) return null;
          const response = await csrfFetch(`/api/v1/transcripts/${targetTranscriptId}/finalize-live-capture`, {
            method: 'POST',
            credentials: 'include',
            keepalive,
          });
          if (!response.ok) {
            throw new Error(await parseErrorMessage(response, 'Could not finalize live capture.'));
          }
          await fetchWorkspace(targetTranscriptId, { guardTranscriptId: targetTranscriptId });
          return response.json();
        },
        fetchWorkspace,
        pollWorkspace,
        scheduleWorkspaceRefreshBurst,
        parseErrorResponse,
        parseErrorMessage,
        setMicButtons,
        setMicStatus,
        setVisibleStatus,
        setSessionProgress,
        setRetryAvailability,
        showFlash,
        reflectBackendStatus,
        reportMicIssue,
      });
      document.addEventListener('openscribe:recording-started', (event) => {
        const captureDiarizationEnabled = event.detail?.diarisation_enabled;
        recordingDiarizationEnabledSnapshot = typeof captureDiarizationEnabled === 'boolean'
          ? captureDiarizationEnabled
          : userAppPreferences.diarization_enabled === true && workspaceDiarizationAvailable;
        if (userAppPreferences.diarization_enabled === true && captureDiarizationEnabled === false
          && workspaceDiarizationAvailable && !unsupportedDiarizationToastKeys.has('server-effective-batch')) {
          unsupportedDiarizationToastKeys.add('server-effective-batch');
          window.showToast?.('Diarisation is no longer available for this recording. It remains enabled in your preferences.', 'info', 4500);
        }
        missingSpeakerWarningShownThisCapture = false;
      });

      const syncDeleteState = () => {
        if (!deleteButton) return;
        const boxes = currentSelectionBoxes();
        deleteButton.disabled = !boxes.some((checkbox) => checkbox.checked);
        boxes.forEach((checkbox) => {
          checkbox.closest('.session-item')?.classList.toggle('selected', checkbox.checked);
        });
      };

      sessionList?.addEventListener('change', (event) => {
        if (event.target instanceof HTMLInputElement && event.target.matches('[data-session-select]')) {
          syncDeleteState();
        }
      });
      syncDeleteState();

      const sidebarStatusDescriptor = (statusLabel, ingestionMode, hasTranscriptContent = false) => {
        const visibleStatus = String(displayStatusLabel(statusLabel, ingestionMode) || 'idle').toLowerCase();
        if (visibleStatus === 'generating') return { tone: 'generating', icon: 'diamond', label: 'Generating with LLM' };
        if (['transcribing', 'finalizing', 'uploading', 'sending chunk', 'listening', 'speech detected'].includes(visibleStatus)) return { tone: 'transcribing', icon: 'audio-waveform', label: sentenceCaseStatus(visibleStatus) };
        if (visibleStatus === 'ready') return hasTranscriptContent ? { tone: 'complete', icon: 'check', label: 'Complete' } : { tone: 'waiting', icon: 'minus', label: 'Waiting' };
        if (['failed', 'transcription failed', 'generation failed', 'mic not detected', 'mic blocked', 'mic unavailable', 'recording blocked', 'speech issue', 'generation unavailable', 'redaction issue', 'clinical nlp issue'].includes(visibleStatus)) return { tone: 'failed', icon: 'x', label: sentenceCaseStatus(visibleStatus) };
        return { tone: 'waiting', icon: 'minus', label: 'Waiting' };
      };

      const setSidebarStatus = (node, statusLabel, ingestionMode, hasTranscriptContent = false) => {
        const descriptor = sidebarStatusDescriptor(statusLabel, ingestionMode, hasTranscriptContent);
        if (
          node.dataset.statusTone === descriptor.tone
          && node.dataset.statusIcon === descriptor.icon
          && node.dataset.statusLabel === descriptor.label
        ) return;
        node.dataset.statusTone = descriptor.tone;
        node.dataset.statusIcon = descriptor.icon;
        node.dataset.statusLabel = descriptor.label;
        node.className = `session-status-icon session-status-icon--${descriptor.tone}`;
        node.setAttribute('aria-label', descriptor.label);
        node.title = descriptor.label;
        const icon = document.createElement('i');
        icon.dataset.lucide = descriptor.icon;
        icon.setAttribute('aria-hidden', 'true');
        const accessibleLabel = document.createElement('span');
        accessibleLabel.className = 'sr-only';
        accessibleLabel.textContent = descriptor.label;
        node.replaceChildren(icon, accessibleLabel);
        window.refreshLucideIcons?.(node);
      };

      const createSidebarDateDivider = (label) => {
        const divider = document.createElement('div');
        divider.className = 'session-date-divider';
        const text = document.createElement('span');
        text.className = 'session-date-divider__text';
        text.textContent = label;
        divider.append(text);
        return divider;
      };

      const createSidebarPeriodDivider = (period) => {
        const divider = document.createElement('div');
        divider.className = 'session-time-divider';
        const icon = document.createElement('i');
        icon.className = 'session-time-divider__icon';
        icon.dataset.lucide = period === 'morning' ? 'sunrise' : 'sun';
        const label = document.createElement('span');
        label.className = 'session-time-divider__label';
        label.textContent = period === 'morning' ? 'Morning' : 'Afternoon';
        divider.append(icon, label);
        return divider;
      };

      const createSidebarSessionItem = (item) => {
        const wrapper = document.createElement('div');
        wrapper.className = 'session-item rounded-lg px-3 py-2.5';

        const row = document.createElement('div');
        row.className = 'flex items-start gap-2';

        const checkbox = document.createElement('input');
        checkbox.className = 'mt-1';
        checkbox.type = 'checkbox';
        checkbox.name = 'transcript_ids';
        checkbox.setAttribute('form', 'bulk-delete-sessions');
        checkbox.value = item.id;
        checkbox.dataset.hasSavedContent = item.has_saved_content ? 'true' : 'false';
        checkbox.setAttribute('data-session-select', '');

        const link = document.createElement('a');
        link.className = 'flex-1 min-w-0';
        link.href = `${routeBase}?transcript_id=${encodeURIComponent(item.id)}`;
        link.dataset.sessionLink = '';
        link.dataset.recordingNavigation = '';
        link.dataset.transcriptId = item.id;

        const titleRow = document.createElement('div');
        titleRow.className = 'flex items-start justify-between gap-2';

        const titleWrap = document.createElement('div');
        titleWrap.className = 'flex-1 min-w-0';

        const title = document.createElement('div');
        title.className = 'font-medium text-sm text-ink truncate session-title';
        title.textContent = item.title || 'Untitled session';

        const createdAt = document.createElement('span');
        createdAt.className = 'text-xs text-slate';
        const consultationAt = sessionRailTimestamp(item);
        createdAt.dataset.sessionCreatedAt = consultationAt;
        createdAt.setAttribute('aria-hidden', 'true');
        createdAt.textContent = formatSessionRailCreatedAt(consultationAt);

        const status = document.createElement('span');
        status.dataset.sidebarStatus = item.id;
        setSidebarStatus(status, item.status, item.ingestion_mode, Boolean(item.has_transcript_content));

        const metadata = document.createElement('div');
        metadata.className = 'flex items-center gap-2 mt-1';
        metadata.append(createdAt);

        titleWrap.append(title);
        titleRow.append(titleWrap, status);
        link.append(titleRow, metadata);
        row.append(checkbox, link);
        wrapper.append(row);
        document.dispatchEvent(new CustomEvent('openscribe:recording-navigation-added', { detail: { element: link } }));
        return wrapper;
      };

      const workspaceRegionSignature = (value) => JSON.stringify(value);

      const generatedDocumentRegionData = (document) => ({
        id: document?.id || '',
        status: document?.status || '',
        updatedAt: document?.updated_at || '',
        mode: document?.document_mode || '',
        generatorType: document?.generator_type || '',
        contentHydrated: document?.content_hydrated !== false,
        hallucinationCheckBucket: document?.hallucination_check_bucket || '',
        sectionCount: Array.isArray(document?.sections) ? document.sections.length : 0,
      });

      const piiEntityRegionData = (entity) => ({
        id: entity?.id || '',
        type: entity?.entity_type || '',
        placeholder: entity?.placeholder || '',
        occurrenceCount: entity?.occurrence_count ?? 0,
        source: entity?.source || '',
        hasValue: entity?.has_value !== false,
      });

      const scheduleSessionRailScrollAfterLayout = (callback) => {
        if (!window.requestAnimationFrame) {
          callback();
          return;
        }
        window.requestAnimationFrame(() => window.requestAnimationFrame(callback));
      };

      const revealSessionRailTranscript = (transcriptIdToReveal, scrollContainer) => {
        if (!transcriptIdToReveal || !scrollContainer || !sessionList) return;
        const link = currentSessionLinks().find((candidate) => candidate.dataset.transcriptId === transcriptIdToReveal);
        const item = link?.closest('.session-item');
        const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth';
        keepSessionRailItemVisible({ scrollContainer, item, behavior });
      };

      const scheduleSessionRailReveal = (transcriptIdToReveal) => {
        if (!transcriptIdToReveal || !sessionList) return;
        const scrollContainer = sessionListSentinel?.parentElement || sessionList.parentElement;
        sessionRailTranscriptToReveal = transcriptIdToReveal;
        const renderVersion = ++sessionRailRenderVersion;
        scheduleSessionRailScrollAfterLayout(() => {
          if (renderVersion !== sessionRailRenderVersion) return;
          revealSessionRailTranscript(transcriptIdToReveal, scrollContainer);
          if (sessionRailTranscriptToReveal === transcriptIdToReveal) sessionRailTranscriptToReveal = null;
        });
      };

      const syncSessionRailSentinel = () => {
        if (!sessionListSentinel) return;
        sessionListSentinel.hidden = !sessionRailHasMore && !sessionRailLoading;
        sessionListSentinel.textContent = sessionRailLoading ? 'Loading...' : '';
      };

      const renderSidebarTranscripts = ({ revealTranscriptId = null } = {}) => {
        if (!sessionList) return;
        const scrollContainer = sessionListSentinel?.parentElement || sessionList.parentElement;
        const previousScrollTop = scrollContainer?.scrollTop || 0;
        if (revealTranscriptId) sessionRailTranscriptToReveal = revealTranscriptId;
        const transcriptIdToReveal = sessionRailTranscriptToReveal;
        const renderVersion = ++sessionRailRenderVersion;
        const previousListHeight = sessionList.offsetHeight;
        if (previousListHeight > 0) sessionList.style.minHeight = `${previousListHeight}px`;
        const linksById = new Map(currentSessionLinks().map((link) => [link.dataset.transcriptId, link]));
        const seenIds = new Set();
        const fragment = document.createDocumentFragment();
        let previousDateKey = '';
        let previousPeriod = '';
        sessionRailItems.forEach((item) => {
          if (!item?.id) return;
          seenIds.add(String(item.id));
          const consultationAt = sessionRailTimestamp(item);
          const group = sessionRailGroup(consultationAt);
          if (group.dateKey !== previousDateKey) {
            fragment.append(createSidebarDateDivider(group.dateLabel));
            previousDateKey = group.dateKey;
            previousPeriod = '';
          }
          if (group.period !== previousPeriod) {
            fragment.append(createSidebarPeriodDivider(group.period));
            previousPeriod = group.period;
          }
          let link = linksById.get(String(item.id));
          let node = link?.closest('.session-item') || null;
          if (!node) {
            node = createSidebarSessionItem(item);
            link = node.querySelector('[data-session-link]');
          }
          syncSessionRailCreatedAt(node, consultationAt);
          fragment.append(node);
        });
        if (seenIds.size === 0) {
          const empty = document.createElement('div');
          empty.className = 'text-sm text-slate px-4 py-3';
          empty.dataset.sidebarEmpty = '';
          empty.textContent = 'No consultations yet.';
          fragment.append(empty);
        }
        sessionList.replaceChildren(fragment);
        window.refreshLucideIcons?.(sessionList);
        if (transcriptIdToReveal || previousScrollTop > 0) {
          scheduleSessionRailScrollAfterLayout(() => {
            if (renderVersion !== sessionRailRenderVersion) return;
            sessionList.style.minHeight = '';
            if (transcriptIdToReveal) {
              revealSessionRailTranscript(transcriptIdToReveal, scrollContainer);
              if (sessionRailTranscriptToReveal === transcriptIdToReveal) sessionRailTranscriptToReveal = null;
              return;
            }
            scrollContainer?.scrollTo({ top: previousScrollTop, behavior: 'auto' });
          });
        } else {
          sessionList.style.minHeight = '';
        }
        syncDeleteState();
        syncSessionRailSentinel();
      };

      const syncSidebarTranscripts = (items, options = {}) => {
        if (!sessionList || !Array.isArray(items)) return false;
        const previousStructureSignature = workspaceRegionSignature(sessionRailItems.map((item) => ({
          id: item?.id || '',
          timestamp: sessionRailTimestamp(item),
        })));
        const incoming = items.filter((item) => item?.id);
        if (options.replaceTop) {
          sessionRailItems = reconcileSessionRailItems({
            currentItems: sessionRailItems,
            workspaceItems: incoming,
            pageSize: sessionRailPageSize,
            topPageHasMore: options.topPageHasMore,
            preserveLoaded: options.preserveLoaded,
          });
        } else {
          const existingById = new Map(sessionRailItems.map((item) => [String(item.id), item]));
          incoming.forEach((item) => {
            const id = String(item.id);
            existingById.set(id, mergeSessionRailItem(existingById.get(id), item));
          });
          sessionRailItems = sortSessionRailItems([...existingById.values()]);
        }
        const nextStructureSignature = workspaceRegionSignature(sessionRailItems.map((item) => ({
          id: item?.id || '',
          timestamp: sessionRailTimestamp(item),
        })));
        const structureChanged = previousStructureSignature !== nextStructureSignature;
        if (structureChanged) renderSidebarTranscripts(options);
        return structureChanged;
      };

      const loadMoreSidebarTranscripts = async () => {
        if (!sessionRailHasMore || sessionRailLoading || !sessionRailNextCursor) return;
        sessionRailLoading = true;
        syncSessionRailSentinel();
        try {
          const url = new URL('/api/v1/transcripts', window.location.origin);
          url.searchParams.set('limit', String(sessionRailPageSize));
          url.searchParams.set('cursor', sessionRailNextCursor);
          const response = await fetch(url.toString(), { credentials: 'include' });
          if (!response.ok) throw new Error('Could not load consultations.');
          const page = await response.json();
          sessionRailPaginationStarted = true;
          syncSidebarTranscripts(Array.isArray(page.items) ? page.items : []);
          sessionRailNextCursor = page.next_cursor || null;
          sessionRailHasMore = Boolean(page.has_more && sessionRailNextCursor);
        } catch (_) {
          sessionRailHasMore = true;
        } finally {
          sessionRailLoading = false;
          syncSessionRailSentinel();
        }
      };

      const setupSidebarInfiniteScroll = () => {
        if (!sessionListSentinel) return;
        const scrollContainer = sessionListSentinel.parentElement;
        const loadWhenNearBottom = () => {
          if (!scrollContainer) return;
          const remaining = scrollContainer.scrollHeight - scrollContainer.scrollTop - scrollContainer.clientHeight;
          if (remaining <= 120) void loadMoreSidebarTranscripts();
        };
        scrollContainer?.addEventListener('scroll', loadWhenNearBottom, { passive: true });
        if (!('IntersectionObserver' in window)) return;
        const observer = new IntersectionObserver((entries) => {
          if (entries.some((entry) => entry.isIntersecting)) {
            void loadMoreSidebarTranscripts();
          }
        }, { root: scrollContainer, rootMargin: '120px 0px' });
        observer.observe(sessionListSentinel);
      };
      structuredEditor = createStructuredEditor({
        dom: {
          generateOutputTemplateSelect,
          generatedFreeformPanel,
          generatedFreeformRows,
          generatedStructuredPanel,
          generatedStructuredSections,
          copyStructuredLinesButton,
          latestGeneratedOutput,
          noteEditorToolbar,
          structuredCopyStatus,
          templateModeBadge,
        },
        structuredSectionDefinitions,
        getTranscriptId: () => transcriptId,
        getDraftText: () => readActiveDraftText().trim(),
        getTranscriptWaitingForText: isTranscriptWaitingForText,
        syncGenerationAvailability,
        onNoteEditorChanged: markNoteEditorDirty,
      });
      structuredEditor.bootstrapFromDom();
      const bindWorkingNoteEditorContentTracking = (panel) => {
        panel?.addEventListener('focusin', (event) => {
          seedWorkingNoteEditorLineContent(event.target);
        }, true);
        panel?.addEventListener('input', (event) => {
          trackWorkingNoteEditorLineContent(event.target);
        }, true);
      };
      bindWorkingNoteEditorContentTracking(generatedStructuredPanel);
      bindWorkingNoteEditorContentTracking(generatedFreeformPanel);
      attachSmartPhraseExpander({
        smartPhrases: bootstrap.smartPhrases || [],
        onExpanded: ({ phrase }) => {
          if (!phrase?.id) return;
          void csrfFetch(`/api/v1/smart-phrases/personal/${phrase.id}/used`, {
            method: 'POST',
            credentials: 'include',
          }).catch(() => {});
        },
      });
      attachNoteReordering({
        structuredEditor,
        showFlash,
      });
      generatedStructuredPanel?.addEventListener('focusout', (event) => {
        if (event.target instanceof HTMLTextAreaElement && event.target.hasAttribute('data-structured-line-input')) {
          scheduleNoteAutosave({ immediate: true });
        }
      });
      generatedFreeformPanel?.addEventListener('focusout', (event) => {
        if (event.target instanceof HTMLTextAreaElement && event.target.hasAttribute('data-freeform-note-input')) {
          scheduleNoteAutosave({ immediate: true });
        }
      });
      if (followupOutputTitle instanceof HTMLInputElement || followupOutputTitle instanceof HTMLTextAreaElement) {
        followupOutputTitle.addEventListener('input', markFollowupEditorDirty);
        followupOutputTitle.addEventListener('focusout', () => {
          scheduleFollowupAutosave({ immediate: true });
        });
      }
      latestFollowupOutput?.addEventListener('input', (event) => {
        if (event.target instanceof HTMLTextAreaElement && event.target.hasAttribute('data-followup-body-input')) {
          markFollowupEditorDirty();
        }
      });
      latestFollowupOutput?.addEventListener('focusout', (event) => {
        if (event.target instanceof HTMLTextAreaElement && event.target.hasAttribute('data-followup-body-input')) {
          scheduleFollowupAutosave({ immediate: true });
        }
      });

      if (templatePickerButton) {
        templatePickerButton.addEventListener('click', () => {
          openTemplatePicker();
        });
      }
      templatePickerCloseButtons.forEach((button) => {
        button.addEventListener('click', closeTemplatePicker);
      });
      templatePickerSearch?.addEventListener('input', updateTemplatePickerResults);
      templatePickerSearch?.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') event.preventDefault();
      });
      templatePickerClear?.addEventListener('click', () => {
        if (!templatePickerSearch) return;
        templatePickerSearch.value = '';
        updateTemplatePickerResults();
        templatePickerSearch.focus();
      });
      templatePickerOptions.forEach((button) => {
        button.addEventListener('click', () => {
          chooseTemplateFromPicker(button.dataset.templateId || '');
        });
      });
      templatePickerActionButtons.forEach((button) => {
        button.addEventListener('click', () => { void generateTemplateFromPicker(button); });
      });
      templatePickerEditLinks.forEach((link) => {
        link.addEventListener('click', (event) => { void navigateFromTemplatePicker(event); });
      });
      templatePickerModal?.addEventListener('click', (event) => {
        if (event.target instanceof HTMLElement && event.target.hasAttribute('data-template-picker-close')) {
          closeTemplatePicker();
        }
      });
      document.addEventListener('keydown', (event) => {
        if (!templatePickerModal || templatePickerModal.hidden) return;
        if (templatePickerModal.inert || templatePickerModal.dataset.state === 'closing') {
          if (event.key === 'Escape') {
            event.preventDefault();
            event.stopImmediatePropagation();
          }
          return;
        }
        if (event.key === 'Escape') {
          closeTemplatePicker();
          return;
        }
        if (event.key !== 'Tab') return;
        const focusable = [...templatePickerModal.querySelectorAll('button:not([disabled]), input:not([disabled]), [href], [tabindex]:not([tabindex="-1"])')]
          .filter((element) => !element.hidden && !element.closest('[hidden], [inert]'));
        if (!focusable.length) {
          event.preventDefault();
          templatePickerModal.querySelector('[role="dialog"]')?.focus();
          return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && (document.activeElement === first || !templatePickerModal.contains(document.activeElement))) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && (document.activeElement === last || !templatePickerModal.contains(document.activeElement))) {
          event.preventDefault();
          first.focus();
        }
      });
      syncTemplatePickerUi();

      const renderFollowupOutput = (document) => {
        if (!latestFollowupOutput) return;
        clearDelayedGenerationStatus(latestFollowupOutput);
        const status = document?.status || '';
        const isReady = status === 'ready';
        const isTerminal = isReady || status === 'failed';
        latestFollowupOutput.setAttribute('aria-busy', ['queued', 'processing'].includes(status) ? 'true' : 'false');
        if (copyLatestFollowupButton) copyLatestFollowupButton.disabled = !isReady;
        if (deleteLatestFollowupButton) deleteLatestFollowupButton.disabled = !isTerminal;
        const setTitleInput = (value, disabled = false) => {
          if (!followupOutputTitle) return;
          if (followupOutputTitle instanceof HTMLInputElement || followupOutputTitle instanceof HTMLTextAreaElement) {
            followupOutputTitle.value = value;
            followupOutputTitle.disabled = disabled;
          } else {
            followupOutputTitle.textContent = value;
          }
        };
        if (!document) {
          latestFollowupOutput.dataset.latestFollowupStatus = '';
          latestFollowupOutput.dataset.latestFollowupId = '';
          latestFollowupOutput.dataset.latestFollowupUpdatedAt = '';
          setTitleInput('Custom follow-up', true);
          if (followupOutputSubtitle) followupOutputSubtitle.textContent = 'No follow-up selected';
          latestFollowupOutput.innerHTML = '<div class="empty-state"><div class="empty-state__text">Choose a quick action or add context, then select Generate.</div></div>';
          return;
        }
        if (document.content_hydrated === false) {
          latestFollowupOutput.dataset.latestFollowupUpdatedAt = document.updated_at || '';
          latestFollowupOutput.setAttribute('aria-busy', 'true');
          if (copyLatestFollowupButton) copyLatestFollowupButton.disabled = true;
          if (deleteLatestFollowupButton) deleteLatestFollowupButton.disabled = true;
          if (regenerateLatestFollowupButton) regenerateLatestFollowupButton.disabled = true;
          setTitleInput('Loading saved follow-up…', true);
          if (followupOutputSubtitle) followupOutputSubtitle.textContent = 'Loading saved follow-up';
          latestFollowupOutput.innerHTML = generationLoadingHtml({
            label: 'follow-up',
            message: 'Loading this saved follow-up…',
          });
          return;
        }
        latestFollowupOutput.dataset.latestFollowupUpdatedAt = document.updated_at || '';
        const savedTitle = String(document.title || '');
        const safeTitle = document.generator_type === 'followup' && savedTitle.startsWith('Follow-up:')
          ? 'Custom follow-up'
          : (document.generator_type === 'quick_action' && savedTitle.startsWith('Quick action:') && document.source_quick_action_name
            ? document.source_quick_action_name
            : (savedTitle || document.source_quick_action_name || 'Custom follow-up'));
        setTitleInput(safeTitle, document.status !== 'ready');
        if (followupOutputSubtitle) {
          followupOutputSubtitle.textContent = document.created_at ? `Created ${formatWorkspaceCreatedAt(document.created_at)}` : 'Created';
        }
        if (document.status === 'ready') {
          latestFollowupOutput.innerHTML = `
            <textarea class="followup-output-card-v2__content followup-output-body-input-v2" rows="3" aria-label="Follow-up text" data-followup-copy-body data-followup-body-input>${escapeHtml(document.edited_output_text || '')}</textarea>
          `;
          return;
        }
        if (document.status === 'queued') {
          latestFollowupOutput.innerHTML = generationLoadingHtml({
            label: 'follow-up',
            message: 'This may take a few seconds.',
          });
          scheduleDelayedGenerationStatus(latestFollowupOutput, { since: document.started_at || document.created_at, message: 'This is taking a little longer than usual. We’re still working on your follow-up.' });
          return;
        }
        if (document.status === 'processing') {
          latestFollowupOutput.innerHTML = generationLoadingHtml({
            label: 'follow-up',
            message: 'This may take a few seconds.',
          });
          scheduleDelayedGenerationStatus(latestFollowupOutput, { since: document.started_at || document.created_at, message: 'This is taking a little longer than usual. We’re still working on your follow-up.' });
          return;
        }
        if (document.status === 'failed') {
          latestFollowupOutput.innerHTML = `<span class="text-slate">${generationFailureMessage(document.failure_presentation, { kind: 'follow-up' })}</span>${generationFailureDetailsHtml(document.failure_presentation, { formatTime: formatWorkspaceCreatedAt })}`;
          return;
        }
        latestFollowupOutput.innerHTML = '<span class="text-slate">No follow-up content yet.</span>';
      };

      const renderRedactionDebugPanel = (slot, document) => {
        if (!slot) return;
        slot.innerHTML = '';
        if (!showRedactionDebug || !document) return;
        const wrapper = window.document.createElement('details');
        wrapper.className = 'border border-stone bg-parchment/40 p-3';
        wrapper.setAttribute('data-redaction-debug-panel', '');
        wrapper.dataset.generatedDocumentId = document.id;
        wrapper.innerHTML = `
          <summary class="cursor-pointer text-sm font-medium text-ink">Dev redaction debug</summary>
          <div class="text-xs text-slate mt-3" data-redaction-debug-meta>Open to load debug data.</div>
          <pre class="mt-3 text-xs whitespace-pre-wrap text-slate overflow-x-auto" data-redaction-debug-text>Redaction debug not loaded yet.</pre>
        `;
        slot.appendChild(wrapper);
        wrapper.addEventListener('toggle', () => {
          if (wrapper.open) {
            loadRedactionDebug(wrapper);
          }
        });
      };

      const escapeHtml = (value) => {
        return String(value ?? '')
          .replaceAll('&', '&amp;')
          .replaceAll('<', '&lt;')
          .replaceAll('>', '&gt;')
          .replaceAll('"', '&quot;')
          .replaceAll("'", '&#39;');
      };

      const groupPiiEntities = (entities) => {
        const groups = new Map();
        entities.forEach((entity) => {
          if (entity.source === 'clinical' && Array.from(entity.value || '').length <= 1) return;
          const key = `${entity.source}:${encodeURIComponent((entity.value || entity.placeholder).trim().toLocaleLowerCase())}`;
          if (!groups.has(key)) groups.set(key, { key, source: entity.source, value: entity.value, entities: [], types: new Set(), count: 0 });
          const group = groups.get(key);
          group.entities.push(entity);
          group.types.add(entity.entity_type);
          group.count += entity.source === 'detected' ? 1 : entity.occurrence_count;
        });
        return [...groups.values()];
      };

      const renderPiiEntities = (entities = [], options = {}) => {
        if (!piiCount || !piiTableWrap) return;
        const rawBaseEntities = Array.isArray(entities) ? entities : [];
        const allowReveal = options.allowReveal !== false;
        const updateTranscriptHighlights = options.updateTranscriptHighlights !== false;
        const baseEntities = rawBaseEntities.length === 0 && options.useWorkspaceWhenEmpty
          ? workspaceTranscriptPiiEntities
          : rawBaseEntities;
        const manualWorkspaceEntities = options.includeWorkspaceManual === false
          ? []
          : workspaceTranscriptPiiEntities.filter((entity) => entity.source === 'manual');
        const rows = uniquePiiEntities([...baseEntities, ...manualWorkspaceEntities])
          .filter((entity) => entity.source !== 'clinical' || Array.from(entity.value).length > 1);
        const displayRows = allowReveal
          ? rows
          : rows.map((entity) => ({ ...entity, value: '' }));
        const expandedGroups = new Set([...piiTableWrap.querySelectorAll('[data-pii-group][open]')].map((node) => node.dataset.piiGroup));
        const groups = groupPiiEntities(displayRows);
        currentPiiEntities = displayRows;
        if (updateTranscriptHighlights) {
          renderDraft(currentDraftText || readActiveDraftText(), { force: true });
        }
        if (piiVisibilityToggle) {
          piiVisibilityToggle.textContent = piiMasked ? 'Show PII' : 'Hide PII';
          piiVisibilityToggle.setAttribute('aria-pressed', piiMasked ? 'true' : 'false');
        }
        piiCount.textContent = String(groups.reduce((total, group) => total + group.count, 0));
        const redactionStatus = workspaceRedactionStatus?.status || 'not_run';
        if (piiStatus) {
          piiStatus.classList.toggle('pii-status--error', redactionStatus === 'failed');
          if (redactionStatus === 'succeeded') {
            piiStatus.textContent = 'Redaction check complete.';
          } else if (redactionStatus === 'failed') {
            const errorCode = workspaceRedactionStatus?.error_code;
            piiStatus.textContent = `Redaction check failed${errorCode ? `: ${errorCode}` : ''}.`;
          } else {
            piiStatus.textContent = 'Redaction check has not run for this transcript yet.';
          }
        }
        const clinicalStatus = workspaceClinicalNlpStatus?.status || 'not_run';
        if (clinicalNlpStatus) {
          clinicalNlpStatus.classList.toggle('pii-status--error', clinicalStatus === 'failed');
          if (clinicalStatus === 'succeeded') {
            const count = workspaceTranscriptPiiEntities.filter((entity) => (
              entity.source === 'clinical' && Array.from(entity.value || '').length > 1
            )).length;
            clinicalNlpStatus.textContent = `Clinical NLP complete: ${count} item${count === 1 ? '' : 's'}.`;
          } else if (clinicalStatus === 'failed') {
            const errorCode = workspaceClinicalNlpStatus?.error_code;
            clinicalNlpStatus.textContent = `Clinical NLP failed${errorCode ? `: ${errorCode}` : ''}.`;
          } else {
            clinicalNlpStatus.textContent = 'Clinical NLP has not run for this transcript yet.';
          }
        }
        if (groups.length === 0) {
          const emptyText = redactionStatus === 'succeeded'
            ? 'No PII identified in the latest redaction check.'
            : (redactionStatus === 'failed'
              ? 'Redaction check failed. You can add missed PII manually before generating notes.'
              : 'No PII identified yet. Finish capture or save the transcript to run redaction.');
          piiTableWrap.innerHTML = `<div class="pii-empty" data-pii-empty>${escapeHtml(emptyText)}</div>`;
          return;
        }
        piiTableWrap.innerHTML = `
          <table class="pii-table">
            <thead>
              <tr>
                <th scope="col">Type</th>
                <th scope="col">Value</th>
                <th scope="col">Count</th>
              </tr>
            </thead>
            <tbody data-pii-table-body>
              ${groups.map((group, groupIndex) => `
                <tr data-pii-source="${escapeHtml(group.source || '')}">
                  <td><span class="pii-type ${group.source === 'clinical' ? 'pii-type--clinical' : (group.source === 'manual' ? 'pii-type--manual' : '')}">${escapeHtml([...group.types].map((type) => String(type || '').replaceAll('_', ' ')).join(', '))}</span><span class="pii-source-label">${group.source === 'manual' ? 'Manual' : (group.source === 'clinical' ? 'Clinical NLP' : 'Detected')}</span></td>
                  <td>
                    <span class="pii-value"${piiMasked ? '' : ` data-real-value="${escapeHtml(group.value || '')}"`}>${escapeHtml(piiMasked ? maskedPiiText(group.value || '') : (group.value || ''))}</span>
                  </td>
                  <td class="pii-count-cell">
                    <details class="pii-occurrences" data-pii-group="${piiMasked ? groupIndex : escapeHtml(group.key)}"${expandedGroups.has(piiMasked ? String(groupIndex) : group.key) ? ' open' : ''}>
                      <summary>${group.count} ${group.count === 1 ? 'occurrence' : 'occurrences'}</summary>
                      <div class="pii-occurrences__list">
                        ${group.entities.map((entity, index) => `
                          <div class="pii-occurrence" data-pii-entity-id="${escapeHtml(entity.id || '')}"${entity.dismissed ? ' data-pii-dismissed="true"' : ''}>
                            <span>${group.count > 1 ? `#${index + 1} · ` : ''}${escapeHtml(String(entity.entity_type || '').replaceAll('_', ' '))}${entity.dismissed ? ' · false positive' : ''}</span>
                            ${entity.source === 'detected' && entity.value && Number.isInteger(entity.start_index) && Number.isInteger(entity.end_index) ? `<button type="button" class="pii-row-jump" data-pii-jump="${escapeHtml(entity.id || '')}">Find in transcript</button>` : ''}
                            ${entity.source === 'manual' && entity.id ? `<button type="button" class="pii-row-delete" data-pii-delete="${escapeHtml(entity.id)}" aria-label="Remove this manual PII entry">Remove</button>` : ''}
                            ${entity.source === 'detected' && entity.id ? `<button type="button" class="pii-row-override${entity.dismissed ? ' pii-row-override--restore' : ''}" data-pii-dismiss="${escapeHtml(entity.id)}" data-pii-dismissed="${entity.dismissed ? 'true' : 'false'}" aria-label="${entity.dismissed ? 'Restore detected PII occurrence' : 'Mark detected PII occurrence as a false positive'}">${entity.dismissed ? 'Undo' : 'Mark false positive'}</button>` : ''}
                          </div>
                        `).join('')}
                      </div>
                    </details>
                  </td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        `;
        refreshIcons(piiTableWrap);
      };

      piiVisibilityToggle?.addEventListener('click', () => {
        piiMasked = !piiMasked;
        renderPiiEntities(currentPiiEntities, { includeWorkspaceManual: false, updateTranscriptHighlights: false });
        renderDraft(currentDraftText, { force: true });
      });

      piiAddForm?.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!transcriptId) {
          showFlash('Open consultation before adding PII.', 'error');
          return;
        }
        const value = String(piiAddValueInput?.value || '').trim();
        if (!value) return;
        const submitButton = piiAddForm.querySelector('button[type="submit"]');
        if (submitButton) submitButton.disabled = true;
        try {
          const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/manual-pii`, {
            method: 'POST',
            credentials: 'include',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              entity_type: String(piiAddTypeInput?.value || 'PII').trim() || 'PII',
              value,
              occurrence_count: 1,
            }),
          });
          if (!response.ok) {
            throw new Error(await parseErrorMessage(response, 'Could not add PII.'));
          }
          const savedEntity = await response.json();
          workspaceTranscriptPiiEntities = uniquePiiEntities([...workspaceTranscriptPiiEntities, savedEntity]);
          if (piiAddValueInput) piiAddValueInput.value = '';
          renderPiiEntities(currentPiiEntities);
          void fetchWorkspace(transcriptId);
        } catch (error) {
          showFlash(error instanceof Error ? error.message : 'Could not add PII.', 'error');
        } finally {
          if (submitButton) submitButton.disabled = false;
        }
      });

      piiTableWrap?.addEventListener('click', async (event) => {
        const jumpTrigger = event.target instanceof Element ? event.target.closest('[data-pii-jump]') : null;
        if (jumpTrigger) {
          const entity = currentPiiEntities.find((item) => item.id === jumpTrigger.dataset.piiJump && item.source === 'detected');
          const structured = Array.isArray(workspaceStructuredTurns);
          const codepoints = Array.from(structured ? currentDraftText || '' : transcriptDraftEditor.savedSourceText);
          if (!entity || !Number.isInteger(entity.start_index) || !Number.isInteger(entity.end_index)
            || codepoints.slice(entity.start_index, entity.end_index).join('') !== entity.value) {
            showFlash('This occurrence is no longer at the saved position. Refresh the transcript before reviewing it.', 'error');
            return;
          }
          if (piiMasked) {
            piiMasked = false;
            renderPiiEntities(currentPiiEntities, { includeWorkspaceManual: false, updateTranscriptHighlights: false });
            renderDraft(currentDraftText, { force: true });
          }
          const before = codepoints.slice(0, entity.start_index).join('');
          const through = codepoints.slice(0, entity.end_index).join('');
          if (structured && transcriptTurnsEditor?.jumpToOffset(entity.start_index, entity.end_index)) return;
          if (showPlainTranscriptInput() && !transcriptSourceInput.hidden) {
            transcriptSourceInput.focus();
            transcriptSourceInput.setSelectionRange(before.replace(/\r\n?/g, '\n').length, through.replace(/\r\n?/g, '\n').length);
            transcriptSourceInput.scrollIntoView({ block: 'nearest' });
          } else if (activeDraft) {
            const start = before.length;
            const end = through.length;
            const walker = document.createTreeWalker(activeDraft, NodeFilter.SHOW_TEXT);
            let node = walker.nextNode();
            let offset = 0;
            let startNode = null;
            let endNode = null;
            let startOffset = 0;
            let endOffset = 0;
            while (node) {
              const next = offset + node.textContent.length;
              if (!startNode && start >= offset && start < next) {
                startNode = node;
                startOffset = start - offset;
              }
              if (end <= next) {
                endNode = node;
                endOffset = end - offset;
                break;
              }
              offset = next;
              node = walker.nextNode();
            }
            if (startNode && endNode) {
              const range = document.createRange();
              range.setStart(startNode, startOffset);
              range.setEnd(endNode, endOffset);
              const selection = window.getSelection();
              selection?.removeAllRanges();
              selection?.addRange(range);
              activeDraft.focus();
              const selectionRect = range.getBoundingClientRect();
              const draftRect = activeDraft.getBoundingClientRect();
              activeDraft.scrollTop += selectionRect.top - draftRect.top - activeDraft.clientHeight / 2;
            }
          }
          return;
        }
        const revealTrigger = event.target instanceof Element ? event.target.closest('[data-pii-reveal]') : null;
        if (revealTrigger && transcriptId) {
          revealTrigger.disabled = true;
          try {
            const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/pii-entities/reveal`, {
              method: 'POST',
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
            });
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, 'Could not reveal PII values.'));
            }
            workspaceTranscriptPiiEntities = uniquePiiEntities(await response.json());
            renderPiiEntities(workspaceTranscriptPiiEntities, { includeWorkspaceManual: false });
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not reveal PII values.', 'error');
            revealTrigger.disabled = false;
          }
          return;
        }
        const overrideTrigger = event.target instanceof Element ? event.target.closest('[data-pii-dismiss]') : null;
        if (overrideTrigger && transcriptId) {
          const entityId = overrideTrigger.dataset.piiDismiss || '';
          if (!entityId) return;
          const overrideTranscriptId = transcriptId;
          const isDismissed = overrideTrigger.dataset.piiDismissed === 'true';
          overrideTrigger.disabled = true;
          try {
            const response = await csrfFetch(`/api/v1/transcripts/${overrideTranscriptId}/detected-pii/${entityId}/dismiss`, {
              method: isDismissed ? 'DELETE' : 'POST',
              credentials: 'include',
            });
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, isDismissed ? 'Could not restore detected PII.' : 'Could not mark this as a false positive.'));
            }
            if (transcriptId !== overrideTranscriptId) return;
            workspaceTranscriptPiiEntities = workspaceTranscriptPiiEntities.map((entity) => (
              entity.id === entityId && entity.source === 'detected'
                ? { ...entity, dismissed: !isDismissed }
                : entity
            ));
            renderPiiEntities(workspaceTranscriptPiiEntities, { includeWorkspaceManual: false });
            void fetchWorkspace(overrideTranscriptId, { guardTranscriptId: overrideTranscriptId });
          } catch (error) {
            if (transcriptId === overrideTranscriptId) {
              showFlash(error instanceof Error ? error.message : (isDismissed ? 'Could not restore detected PII.' : 'Could not mark this as a false positive.'), 'error');
              overrideTrigger.disabled = false;
            }
          }
          return;
        }
        const trigger = event.target instanceof Element ? event.target.closest('[data-pii-delete]') : null;
        if (!trigger || !transcriptId) return;
        const entityId = trigger.dataset.piiDelete || '';
        if (!entityId) return;
        trigger.disabled = true;
        try {
          const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/manual-pii/${entityId}`, {
            method: 'DELETE',
            credentials: 'include',
          });
          if (!response.ok) {
            throw new Error(await parseErrorMessage(response, 'Could not remove PII.'));
          }
          workspaceTranscriptPiiEntities = workspaceTranscriptPiiEntities.filter((entity) => entity.id !== entityId);
          renderPiiEntities(currentPiiEntities.filter((entity) => entity.id !== entityId));
          void fetchWorkspace(transcriptId);
        } catch (error) {
          showFlash(error instanceof Error ? error.message : 'Could not remove PII.', 'error');
          trigger.disabled = false;
        }
      });

      const {
        selectedDocumentFromList,
        selectDocumentFromUi,
        renderSelectedNote,
        renderSelectedFollowup,
      } = createDocumentNavigator({
        dom: {
          noteSelectorWrap,
          noteSelector,
          noteSelectorCount,
          noteSelectorScrollPrev,
          noteSelectorScrollNext,
          followupSelectorWrap,
          followupSelector,
          followupSelectorCount,
          noteMeta,
          followupMeta,
          followupHistory,
          latestGeneratedOutput,
          noteCheckStatus,
          latestFollowupOutput,
          outputRedactionSlot,
          followupRedactionSlot,
          outputLlmRequestSlot,
        },
        helpers: {
          escapeHtml,
          renderGeneratedOutput: (...args) => structuredEditor.renderGeneratedOutput(...args),
          initializeHydratedGeneratedDocument: (...args) => structuredEditor.initializeHydratedGeneratedDocument(...args),
          renderFollowupOutput,
          renderPiiEntities,
          renderRedactionDebugPanel,
          refreshIcons,
          setTab,
        },
        getState: () => ({
          workspaceNoteDocuments,
          workspaceFollowupDocuments,
          workspaceStructuredContext,
          activeWorkingNote,
          activeTranscriptId: transcriptId,
          hasActiveTranscript: Boolean(transcriptId),
          selectedTemplateMode: selectedWorkingNoteMode(),
          structuredSectionDefinitions,
          selectedNoteDocumentId,
          selectedNoteSlotKey,
          selectedFollowupDocumentId,
        }),
        setState: (nextState) => {
          if (Object.prototype.hasOwnProperty.call(nextState, 'selectedNoteDocumentId')) {
            selectedNoteDocumentId = nextState.selectedNoteDocumentId;
          }
          if (Object.prototype.hasOwnProperty.call(nextState, 'selectedNoteSlotKey')) {
            selectedNoteSlotKey = nextState.selectedNoteSlotKey;
          }
          if (Object.prototype.hasOwnProperty.call(nextState, 'selectedFollowupDocumentId')) {
            selectedFollowupDocumentId = nextState.selectedFollowupDocumentId;
          }
        },
        clearNoteEditorDirty,
        persistNoteEditsSilently: persistNoteEditsUntilDrained,
        hasPendingGeneratedNoteEdits,
        shouldPreserveNoteEditorRender,
        shouldInitializeHydratedNoteEditor,
        clearFollowupEditorDirty,
        persistFollowupEditsSilently: persistFollowupEditsUntilDrained,
        hasPendingGeneratedFollowupEdits,
        shouldPreserveFollowupEditorRender,
        loadSelectedDocument: async ({ needsHydration, selectedNoteDocumentId, selectedFollowupDocumentId }) => {
          if (needsHydration) {
            return workspaceFetchCoordinator?.fetchPayload(transcriptId, {
              selectedNoteDocumentId,
              selectedFollowupDocumentId,
            }) || null;
          }
          // Reconnect after a hydrated selection is committed.
          syncWorkspaceRealtimeConnection();
          return null;
        },
        applySelectedWorkspace: (workspace) => applyWorkspacePayload(workspace),
      });

      const saveWorkingNoteBeforeGeneration = async (targetTranscriptId = transcriptId) => {
        if (!(await flushTranscriptDraft())) throw new Error('Save the transcript edits before generating.');
        if (workingNoteClearAttempts.pending) {
          throw new Error('Retry clearing the working note before generating.');
        }
        if (workingNoteSaveAttempts.pending) {
          const saved = await persistNoteEditsUntilDrained({ keepalive: false, targetTranscriptId });
          if (!saved || workingNoteSaveAttempts.pending) {
            throw new Error('Resolve the pending working-note save before generating.');
          }
        }
        if (!targetTranscriptId || transcriptId !== targetTranscriptId) {
          throw new Error('Keep this consultation open until note creation starts.');
        }
        if (transcriptTurnsEditor?.dirty) {
          const savedTranscript = await transcriptTurnsEditor.flush({ keepalive: false });
          if (!savedTranscript && transcriptTurnsEditor.dirty) {
            throw new Error('Save the transcript edits before generating.');
          }
        }
        if (!isWorkingNoteTargetId(currentRenderedNoteTargetId())) {
          return activeWorkingNote;
        }
        if (!noteEditorDirty) {
          return activeWorkingNote;
        }
        if (!workingNoteHasContent()) {
          if (discardEmptyWorkingNoteDraft()) {
            setWorkingNoteStatus('Empty working-note draft ignored.');
            return { kind: 'working_note_empty_draft_discarded' };
          }
          throw new Error('Clear the working note before generating.');
        }
        setWorkingNoteStatus('Saving working note...');
        const saved = await persistNoteEditsUntilDrained({ keepalive: false, targetTranscriptId });
        if (!saved) {
          setWorkingNoteStatus('Working note save failed');
          throw new Error('Save the working note before generating.');
        }
        return saved;
      };

       const enqueueTemplateGeneration = ({ templateId, transcriptId: requestedTranscriptId = transcriptId, closeDictationModal = false } = {}) => {
         const generationTranscriptId = requestedTranscriptId;
         const modalGeneration = closeDictationModal ? dictationModalGeneration : null;
         const dictationContextIsCurrent = () => !closeDictationModal || isCurrentDictationContext(generationTranscriptId, modalGeneration);
         if (!generationTranscriptId || !templateId) return Promise.resolve(false);
         if (multipleProblemsSavePending) return Promise.resolve(false);
         if (generationSubmissionBarrier?.task) return generationSubmissionBarrier.task;
         if (noteGenerationInFlight) {
           noteGenerationCloseDictationAfterCurrentRequest = noteGenerationCloseDictationAfterCurrentRequest || closeDictationModal;
           return noteGenerationInFlight;
         }
         let resolveSubmission;
         const submissionAccepted = new Promise((resolve) => { resolveSubmission = resolve; });
         const submissionBarrier = {
           accepted: submissionAccepted,
           settled: false,
           task: null,
           settle: (accepted) => {
             if (submissionBarrier.settled) return;
             submissionBarrier.settled = true;
             resolveSubmission(Boolean(accepted));
             if (generationSubmissionBarrier === submissionBarrier) generationSubmissionBarrier = null;
           },
         };
         generationSubmissionBarrier = submissionBarrier;
         if (splitCreateEnabled() && splitGenerateController) {
           const generationContext = closeDictationModal ? { transcriptId: generationTranscriptId, modalGeneration } : null;
           if (generationContext) dictationGenerationContext = generationContext;
           if (
             splitReviewController?.isManualOverride?.()
             && splitReviewController?.getPlan?.()?.plan_id
             && splitReviewController?.getPlan?.()?.revision >= 0
           ) {
             const manualPlanRequest = splitReviewController.createFromSavedPlan();
             submissionBarrier.task = manualPlanRequest;
             void Promise.resolve(manualPlanRequest).then(
               (accepted) => {
                 submissionBarrier.settle(Boolean(accepted));
                 if (accepted && closeDictationModal && transcriptId === generationTranscriptId) setDictationModalOpen(false);
                 if (dictationGenerationContext === generationContext) dictationGenerationContext = null;
               },
               () => {
                 submissionBarrier.settle(false);
                 if (dictationGenerationContext === generationContext) dictationGenerationContext = null;
               },
             );
             return manualPlanRequest;
           }
           const splitRequest = dispatchTemplateGeneration({
             capabilityEnabled: splitCreateEnabled(),
             splitController: splitGenerateController,
             forceNewReview: Boolean(multipleProblemsController?.isMarked?.()),
             transcriptId: generationTranscriptId,
             templateId,
             confirmedBatchId: ['ready', 'completed_partial'].includes(latestSplitBatch?.status) ? latestSplitBatch.batch_id : null,
             onAccepted: () => {
               submissionBarrier.settle(true);
               if (closeDictationModal && transcriptId === generationTranscriptId) setDictationModalOpen(false);
             },
           });
           submissionBarrier.task = splitRequest;
           void Promise.resolve(splitRequest).then(
             () => {
               submissionBarrier.settle(false);
               if (dictationGenerationContext === generationContext) dictationGenerationContext = null;
             },
             () => {
               submissionBarrier.settle(false);
               if (dictationGenerationContext === generationContext) dictationGenerationContext = null;
             },
           );
           return splitRequest;
         }
         noteGenerationCloseDictationAfterCurrentRequest = closeDictationModal;

        noteGenerationInFlight = (async () => {
          noteGenerationBusy = true;
          syncGenerationAvailability(readActiveDraftText());
          syncDictationControls();
          try {
            await saveWorkingNoteBeforeGeneration(generationTranscriptId);
            if (transcriptId !== generationTranscriptId || !dictationContextIsCurrent()) return false;
            await saveDictationBeforeGeneration(generationTranscriptId);
            if (transcriptId !== generationTranscriptId || !dictationContextIsCurrent()) return false;
            const response = await csrfFetch(`/api/v1/transcripts/${generationTranscriptId}/generate-output`, {
              method: 'POST',
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ template_id: templateId, expected_source_revision: getExpectedSourceRevision() }),
            });
            if (!response.ok) {
              throw new Error(await parseErrorMessage(response, 'Could not enqueue note generation.'));
            }
            await response.json();
            submissionBarrier.settle(true);
            if (transcriptId !== generationTranscriptId) return true;
            selectedNoteDocumentId = null;
            setTab('output');
            showFlash('Queued note generation.', 'success');
            if (noteGenerationCloseDictationAfterCurrentRequest && transcriptId === generationTranscriptId) {
              setDictationModalOpen(false);
            }
            void fetchWorkspace(generationTranscriptId, { guardTranscriptId: generationTranscriptId }).then((workspace) => {
              if (workspace && transcriptId === generationTranscriptId) scheduleWorkspaceRefreshBurst();
            });
            return true;
          } finally {
            submissionBarrier.settle(false);
            noteGenerationInFlight = null;
            noteGenerationBusy = false;
            noteGenerationCloseDictationAfterCurrentRequest = false;
            syncGenerationAvailability(readActiveDraftText());
            syncDictationControls();
          }
        })();
        submissionBarrier.task = noteGenerationInFlight;

        return noteGenerationInFlight;
      };

      const waitForGenerationSubmission = () => generationSubmissionBarrier?.accepted || Promise.resolve(true);

      const compactWorkspaceEndpoint = (endpoint, selection = {}) => {
        const params = new URLSearchParams();
        params.set('compact_documents', 'true');
        const isUuid = (value) => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(value || ''));
        const noteId = Object.prototype.hasOwnProperty.call(selection, 'selectedNoteDocumentId')
          ? selection.selectedNoteDocumentId : selectedNoteDocumentId;
        const followupId = Object.prototype.hasOwnProperty.call(selection, 'selectedFollowupDocumentId')
          ? selection.selectedFollowupDocumentId : selectedFollowupDocumentId;
        if (isUuid(noteId)) {
          params.set('selected_note_document_id', noteId);
        }
        if (isUuid(followupId)) {
          params.set('selected_followup_document_id', followupId);
        }
        return `${endpoint}${endpoint.includes('?') ? '&' : '?'}${params.toString()}`;
      };

      const workspaceEndpointForTranscript = (nextTranscriptId, selection = {}) => {
        const endpoint = nextTranscriptId
          ? `/api/v1/transcribe/workspace?transcript_id=${nextTranscriptId}`
          : (initialWorkspaceEndpoint || '/api/v1/transcribe/workspace');
        return compactWorkspaceEndpoint(endpoint, selection);
      };

      const workspaceStreamEndpointForTranscript = (nextTranscriptId) => {
        const endpoint = nextTranscriptId
          ? `/api/v1/transcribe/workspace/stream?transcript_id=${nextTranscriptId}`
          : (initialWorkspaceStreamEndpoint || '/api/v1/transcribe/workspace/stream');
        return compactWorkspaceEndpoint(endpoint);
      };

      const closeWorkspaceEventSource = () => {
        if (!workspaceEventSource) return;
        workspaceEventSource.close();
        workspaceEventSource = null;
        workspaceEventSourceEndpoint = null;
      };

      const syncWorkspaceRealtimeConnection = () => {
        if (shouldSuspendHiddenWorkspaceRealtime()) {
          closeWorkspaceEventSource();
          splitAnalysisRestorationPoller?.setRealtimeConnected(false);
          return;
        }
        if (!window.EventSource) {
          splitAnalysisRestorationPoller?.setRealtimeConnected(false);
          return;
        }
        const endpoint = workspaceStreamEndpointForTranscript(transcriptId);
        if (!endpoint) {
          closeWorkspaceEventSource();
          splitAnalysisRestorationPoller?.setRealtimeConnected(false);
          return;
        }
        if (workspaceEventSource && workspaceEventSourceEndpoint === endpoint) {
          return;
        }
        closeWorkspaceEventSource();
        workspaceStreamFallbackPolling = false;
        splitAnalysisRestorationPoller?.setRealtimeConnected(false);
        workspaceEventSourceEndpoint = endpoint;
        const eventSource = new window.EventSource(endpoint);
        workspaceEventSource = eventSource;
        eventSource.addEventListener('open', () => {
          if (workspaceEventSource !== eventSource) return;
          workspaceStreamFallbackPolling = false;
          clearWorkspaceRefreshBurst();
          splitAnalysisRestorationPoller?.setRealtimeConnected(true);
        });
        eventSource.addEventListener('workspace', (event) => {
          if (workspaceEventSource !== eventSource) return;
          try {
            const workspace = JSON.parse(event.data);
            applyWorkspacePayload(workspace);
          } catch (_) {}
        });
        eventSource.onerror = () => {
          if (workspaceEventSource !== eventSource) return;
          workspaceStreamFallbackPolling = true;
          splitAnalysisRestorationPoller?.setRealtimeConnected(false);
          window.setTimeout(pollWorkspace, 1200);
        };
      };

      const loadRedactionDebug = async (panel) => {
        if (!panel || panel.dataset.loaded === 'true' || panel.dataset.loading === 'true') return;
        const generatedDocumentId = panel.dataset.generatedDocumentId;
        const meta = panel.querySelector('[data-redaction-debug-meta]');
        const text = panel.querySelector('[data-redaction-debug-text]');
        if (!generatedDocumentId || !meta || !text) return;
        panel.dataset.loading = 'true';
        meta.textContent = 'Loading redaction debug...';
        try {
          const response = await fetch(`/api/v1/generated-documents/${generatedDocumentId}/redaction-debug`, {
            credentials: 'include',
          });
          if (!response.ok) {
            throw new Error('Could not load redaction debug.');
          }
          const payload = await response.json();
          const placeholderLines = (payload.entities || []).map((entity) => `${entity.placeholder} · ${entity.entity_type} · occurrences ${entity.occurrence_count}`);
          const failedOutputBlock = payload.failed_provider_output_redacted_text
            ? `\n\nFailed raw provider output (redacted):\n${payload.failed_provider_output_redacted_text}`
            : '';
          meta.textContent = `Redaction applied via ${payload.api_provider}${payload.api_model_or_version ? ` (${payload.api_model_or_version})` : ''} · ${payload.entity_count} entities`;
          text.textContent = `${payload.redacted_text}\n\nPlaceholders:\n${placeholderLines.join('\n') || 'None'}${failedOutputBlock}`;
          panel.dataset.loaded = 'true';
        } catch (_) {
          meta.textContent = 'Could not load redaction debug.';
          text.textContent = 'The debug payload is unavailable for this generated document.';
        } finally {
          panel.dataset.loading = 'false';
        }
      };

      const applyWorkspacePayload = (workspace) => {
        if (!workspace || typeof workspace !== 'object') return;
        const transcript = workspace.active_transcript || null;
        const nextTranscriptId = transcript?.id || null;
        if (transcriptDraftEditor.dirty && nextTranscriptId !== transcriptDraftEditor.transcriptId) return;
        const nextDeepgramLiveStreamingAvailable = Boolean(workspace.deepgram_live_streaming_available);
        if (deepgramLiveStreamingAvailable && !nextDeepgramLiveStreamingAvailable) {
          captureController?.stopDeepgramCaptureForContextChange?.();
        }
        activeTranscriptIsExample = Boolean(transcript?.is_example);
        if (exampleConsultationBanner) exampleConsultationBanner.hidden = !activeTranscriptIsExample;
        renderDeepgramStreamGap(workspace.active_transcript_stream_gap || null, transcript);
        const previousTranscriptStatus = currentTranscriptStatus;
        const dictation = workspace.post_consultation_dictation || null;
        const workingNote = workspace.active_working_note || null;
        const generatedDocuments = Array.isArray(workspace.generated_documents) ? workspace.generated_documents : [];
        const noteDocuments = generatedDocuments.filter((document) => document.generator_type === 'template');
        const followupDocuments = generatedDocuments.filter((document) => document.generator_type === 'followup' || document.generator_type === 'quick_action');
        const sidebarTranscripts = Array.isArray(workspace.recent_transcripts) ? workspace.recent_transcripts : [];
        const activeTranscriptChanged = nextTranscriptId !== lastRenderedTranscriptId;
        if (activeTranscriptChanged) {
          const previousWorkingTargetId = workingNoteTargetId(lastRenderedTranscriptId || '');
          if (workingNoteSaveAttempts.pending?.transcriptId !== nextTranscriptId) workingNoteSaveAttempts.discard();
          if (workingNoteClearAttempts.pending?.transcriptId !== nextTranscriptId) workingNoteClearAttempts.discard();
          if (dirtyNoteTargetId === previousWorkingTargetId) clearNoteEditorDirty();
          if (splitOperationStatus) {
            splitOperationStatus.textContent = '';
            splitOperationStatus.hidden = true;
            splitOperationStatus.dataset.statusKind = '';
            splitOperationStatus.dataset.statusSource = '';
          }
          if (dictationModal && !dictationModal.hidden) {
            void closeDictationModal({ force: true });
          }
          micIssue = null;
          localStatusLabel = null;
          lastRenderedTranscriptId = nextTranscriptId;
          lastDraftRenderSignature = null;
          deferredDraftRenderText = null;
          splitPlaceholderState = null;
          splitBatchFallbackState = null;
          selectedNoteSlotKey = null;
          selectedSummaryHydrationEndpoint = null;
          if (quickActionContextInput) {
            quickActionContextInput.value = '';
            quickActionContextInput.dispatchEvent(new Event('input', { bubbles: true }));
          }
          if (runQuickActionSelect) {
            runQuickActionSelect.value = '';
            runQuickActionSelect.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
        transcriptId = transcript?.id || null;
        document.dispatchEvent(new CustomEvent('transcribe:workspace-applied', {
          detail: {
            transcriptId,
            generationTraceEnabled: Boolean(workspace.generation_trace_enabled),
          },
        }));
        document.dispatchEvent(new CustomEvent('transcribe:active-transcript-changed'));
        consultationSplittingEnabled = Boolean(workspace.consultation_splitting_enabled);
        consultationSplittingAvailable = Boolean(workspace.consultation_splitting_available);
        latestSplitAnalysis = workspace.consultation_split_analysis || null;
        latestSplitIntent = workspace.consultation_split_intent || null;
        latestSplitBatch = workspace.consultation_split_batch || null;
        if (activeTranscriptChanged) templateSuggestionController.onTranscriptChanged();
        const sourceMatchesWorkspace = !transcriptDraftEditor.dirty
          && (transcriptDraftEditor.transcriptId !== nextTranscriptId
            || transcriptDraftEditor.revision === null
            || transcript?.source_revision >= transcriptDraftEditor.revision);
        transcriptDraftEditor.applySource(transcript);
        const workspaceEntities = uniquePiiEntities(workspace.active_transcript_pii_entities || []);
        workspaceTranscriptPiiEntities = transcriptTurnsEditor?.dirty
          ? []
          : sourceMatchesWorkspace ? workspaceEntities : workspaceEntities.filter((entity) => entity.source === 'manual');
        workspaceRedactionStatus = sourceMatchesWorkspace
          ? workspace.active_transcript_redaction_status || { status: 'not_run' }
          : { status: 'not_run' };
        workspaceClinicalNlpStatus = sourceMatchesWorkspace
          ? workspace.active_transcript_clinical_nlp_status || { status: 'not_run' }
          : { status: 'not_run' };
        currentTranscriptStatus = transcript?.status || null;
        activeIngestionMode = transcript?.ingestion_mode || null;
        activeTranscriptHasContent = Boolean(transcript?.has_transcript_content);
        latestSuccessfulIngestionCompletedAt = transcript?.latest_successful_ingestion_completed_at || null;
        // A workspace poll can predate the most recent upload acknowledgement.
        const serverNextSequenceNo = transcript?.next_live_chunk_sequence_no_upload || 1;
        nextLiveChunkSequenceNo = activeTranscriptChanged
          ? serverNextSequenceNo
          : Math.max(nextLiveChunkSequenceNo, serverNextSequenceNo);
        hasSttSelection = Boolean(workspace.stt_selected);
        deepgramLiveStreamingAvailable = nextDeepgramLiveStreamingAvailable;
        const nextDictationLiveStreamingAvailable = Boolean(workspace.dictation_live_streaming_available);
        if (!nextDictationLiveStreamingAvailable && !dictationLiveCapture && dictationRecordingState === 'idle') {
          dictationLiveMode = false;
        }
        dictationLiveStreamingAvailable = nextDictationLiveStreamingAvailable;
        const nextDiarizationAvailable = Boolean(workspace.diarization_available);
        const capabilityKey = [
          activeIngestionMode || userAppPreferences.preferred_recording_mode || 'whole_file',
          Boolean(workspace.diarization_live_available),
          Boolean(workspace.diarization_batch_available),
          Boolean(workspace.stt_selected),
          Boolean(workspace.stt_available),
        ].join(':');
        if (userAppPreferences.diarization_enabled === true && !nextDiarizationAvailable
          && capabilityKey !== priorDiarizationCapabilityKey && !unsupportedDiarizationToastKeys.has(capabilityKey)) {
          unsupportedDiarizationToastKeys.add(capabilityKey);
          window.showToast?.('Diarisation is unavailable for this speech service or recording type.', 'info', 4500);
        }
        priorDiarizationCapabilityKey = capabilityKey;
        workspaceDiarizationAvailable = nextDiarizationAvailable;
        if (recordingDiarizationEnabledSnapshot && nextDiarizationAvailable) {
          const hasUnattributedSpeaker = (transcript?.structured_turns || [])
            .some((turn) => turn.speaker_id == null && turn.start_ms != null);
          if (hasUnattributedSpeaker && !missingSpeakerWarningShownThisCapture) {
            missingSpeakerWarningShownThisCapture = true;
            window.showToast?.('Speaker labels were not available for part of this recording.', 'info', 4500);
          }
        }
        hasDictationSttSelection = Boolean(workspace.dictation_stt_selected);
        sttAvailable = Boolean(workspace.stt_available);
        sttHealth = workspace.stt_health || null;
        dictationSttAvailable = Boolean(workspace.dictation_stt_available);
        if (quickActionContextRecordButton) {
          const voiceUnavailable = !hasDictationSttSelection || !dictationSttAvailable;
          quickActionContextRecordButton.dataset.voiceUnavailable = voiceUnavailable ? 'true' : 'false';
          quickActionContextRecordButton.setAttribute('aria-label', voiceUnavailable ? 'Voice input unavailable' : 'Record context');
          quickActionContextRecordButton.title = voiceUnavailable ? 'Voice input unavailable' : 'Record context';
        }
        sttStatusMessage = workspace.stt_status_message || null;
        dictationSttStatusMessage = workspace.dictation_stt_status_message || null;
        latestIngestionJobStatus = transcript?.latest_ingestion_job_status || null;
        latestIngestionErrorMessage = transcript?.latest_ingestion_error_message || null;
        if (transcript?.latest_ingestion_next_retry_at) {
          const retryCount = Number(transcript.latest_ingestion_automatic_retry_count || 0);
          setSessionProgress(`Transcription will retry automatically (${retryCount} of 2 retries used).`);
        }
        const retryAvailable = Boolean(
          transcript
          && transcript.latest_ingestion_retry_available
          && workspace.stt_selected
          && workspace.stt_available
        );
        setNewSessionAvailability(Boolean(workspace.can_create_new_session), workspace.new_session_block_message || '');
        setRetryAvailability(retryAvailable, Boolean(transcript?.latest_ingestion_retry_expired), transcript?.latest_ingestion_retry_job_id || null);
        const recentTranscriptsTopHasMore = Boolean(
          workspace.recent_transcripts_has_more && workspace.recent_transcripts_next_cursor
        );
        if (!sessionRailPaginationStarted) {
          sessionRailNextCursor = workspace.recent_transcripts_next_cursor || null;
          sessionRailHasMore = recentTranscriptsTopHasMore;
        }
        const sessionRailRegionSignature = workspaceRegionSignature({
          hasMore: recentTranscriptsTopHasMore,
          items: sidebarTranscripts.map((item) => ({
            id: item?.id || '',
            timestamp: sessionRailTimestamp(item),
          })),
        });
        const sessionRailRegionChanged = sessionRailRegionSignature !== lastSessionRailRegionSignature;
        lastSessionRailRegionSignature = sessionRailRegionSignature;
        let sessionRailStructureChanged = false;
        if (sessionRailRegionChanged) {
          sessionRailStructureChanged = syncSidebarTranscripts(sidebarTranscripts, {
            replaceTop: true,
            topPageHasMore: recentTranscriptsTopHasMore,
            preserveLoaded: sessionRailPaginationStarted && recentTranscriptsTopHasMore,
            revealTranscriptId: activeTranscriptChanged ? transcriptId : null,
          });
        }
        syncSessionRailSentinel();

        currentSessionLinks().forEach((link) => {
          const isActive = link.dataset.transcriptId === transcriptId;
          link.classList.toggle('active', isActive);
          link.closest('.session-item')?.classList.toggle('active', isActive);
        });
        if (activeTranscriptChanged && !sessionRailStructureChanged) {
          scheduleSessionRailReveal(transcriptId);
        }

        sidebarTranscripts.forEach((item) => {
          const node = document.querySelector(`[data-sidebar-status="${item.id}"]`);
          if (node) setSidebarStatus(node, item.status, item.ingestion_mode, Boolean(item.has_transcript_content));
          const titleNode = document.querySelector(`[data-session-link][data-transcript-id="${item.id}"] .session-title`);
          const nextTitle = item.title || 'Untitled session';
          if (titleNode && titleNode.textContent !== nextTitle) titleNode.textContent = nextTitle;
          const checkbox = currentSelectionBoxes().find((input) => input.value === item.id);
          const nextHasSavedContent = item.has_saved_content ? 'true' : 'false';
          if (checkbox && checkbox.dataset.hasSavedContent !== nextHasSavedContent) {
            checkbox.dataset.hasSavedContent = nextHasSavedContent;
          }
        });

        const piiRegionSignature = workspaceRegionSignature({
          transcriptId,
          entities: workspaceTranscriptPiiEntities.map(piiEntityRegionData),
          redactionStatus: workspaceRedactionStatus,
          clinicalNlpStatus: workspaceClinicalNlpStatus,
        });
        const piiRegionChanged = piiRegionSignature !== lastPiiRegionSignature;
        lastPiiRegionSignature = piiRegionSignature;

        hasBoundTranscriptDraftSource = true;
        if (transcript) {
          workspaceStructuredTurns = !transcriptDraftEditor.dirty && Array.isArray(transcript.structured_turns)
            ? transcript.structured_turns
            : null;
          workspaceStructuredRevisionId = transcript.structured_revision_id || null;
          workspaceStructuredEditable = Boolean(transcript.structured_editable);
          reflectBackendStatus(transcript.status, transcript.latest_ingestion_error_message || null);
          const draftText = Array.isArray(workspaceStructuredTurns)
            ? transcript.current_draft_text || ''
            : transcriptDraftEditor.text;
          renderDraft(draftText, { force: activeTranscriptChanged });
          if (piiRegionChanged) {
            renderPiiEntities(workspaceTranscriptPiiEntities, { updateTranscriptHighlights: false });
          }
          syncGenerationAvailability(draftText);
          void templateSuggestionController.requestIfEligible();
          syncTranscriptDraftPreview();
          if (sessionTitleDisplay) {
            if ('value' in sessionTitleDisplay) sessionTitleDisplay.value = transcript.title || '';
            else sessionTitleDisplay.textContent = transcript.title || 'Untitled consultation';
          }
          if (renameTitleInput) renameTitleInput.value = transcript.title || '';
          currentTranscriptTitle = (transcript.title || '').trim();
          if (activeIngestionModeChip) {
            activeIngestionModeChip.textContent = transcript.ingestion_mode === 'whole_file' ? 'Recorded upload' : 'Live capture';
          }
          document.querySelectorAll('input[name="transcript_id"]').forEach((input) => {
            input.value = transcript.id;
          });
          syncRecordingModeControl(transcript.ingestion_mode);
        } else {
          workspaceStructuredTurns = null;
          workspaceStructuredRevisionId = null;
          workspaceStructuredEditable = false;
          currentTranscriptStatus = null;
          renderDraft(transcriptDraftEditor.text, { force: activeTranscriptChanged });
          syncTranscriptDraftPreview();
          if (piiRegionChanged) {
            renderPiiEntities([], { updateTranscriptHighlights: false });
          }
          syncGenerationAvailability('');
          if (sessionTitleDisplay) {
            if ('value' in sessionTitleDisplay) sessionTitleDisplay.value = '';
            else sessionTitleDisplay.textContent = 'New consultation';
          }
          if (renameTitleInput) renameTitleInput.value = '';
          if (activeIngestionModeChip) activeIngestionModeChip.textContent = '';
          syncRecordingModeControl(userAppPreferences.preferred_recording_mode || 'whole_file');
          latestIngestionJobStatus = null;
          latestIngestionErrorMessage = null;
          setRetryAvailability(false);
          setSessionProgress('Create or open a consultation to begin.');
        }
        const dictationRegionSignature = workspaceRegionSignature({
          transcriptId,
          id: dictation?.id || '',
          updatedAt: dictation?.updated_at || '',
          segmentCount: dictation?.segment_count ?? 0,
          isUserEdited: Boolean(dictation?.is_combined_text_user_edited),
        });
        const dictationRegionChanged = dictationRegionSignature !== lastDictationRegionSignature;
        lastDictationRegionSignature = dictationRegionSignature;
        if (dictationRegionChanged) renderDictation(dictation);
        activeWorkingNote = workingNote || null;
        if (!(noteEditorDirty && dirtyNoteTargetId === workingNoteTargetId(transcriptId || ''))) {
          resetWorkingNoteEditorContent(activeWorkingNote);
        }
        maybeShowDictationNudge({
          previousStatus: previousTranscriptStatus,
          transcript,
          noteDocuments,
          dictation,
        });
        syncDictationCtaState();
        if (!(shouldPreserveLiveMicStatus() && !(latestIngestionJobStatus === 'failed' && latestIngestionErrorMessage))) {
          const micStatusState = defaultMicStatusState();
          setMicStatus(micStatusState.message, micStatusState.kind);
        }
        const dictationMicStatusState = defaultDictationMicStatusState();
        setDictationMicStatus(dictationMicStatusState.message, dictationMicStatusState.kind);

        const structuredContext = workspace.active_structured_context || {};
        workspaceStructuredContext = structuredContext;
        workspaceNoteHistoryDocuments = noteDocuments;
        workspaceNoteDocuments = reconcileSplitPlaceholderState({
          draft: workspace.consultation_split_draft || null,
          batch: latestSplitBatch,
          noteDocuments,
        });
        workspaceFollowupDocuments = followupDocuments;
          // A restored draft is passive. The current browser operation may
          // re-enable this only after it proves its intent and review state.
          setContinueOneNoteAvailable(false);
          const suggestionReadiness = splitSuggestionReadiness();
          splitReviewController?.applyWorkspaceState({
          draft: workspace.consultation_split_draft || null,
          problemPlan: workspace.consultation_problem_plan || null,
          problemPlanProjectionAvailable: Object.prototype.hasOwnProperty.call(workspace, 'consultation_problem_plan'),
          availableTemplates: workspace.available_templates || [],
          batch: workspace.consultation_split_batch || null,
          manualReview: Boolean(latestSplitIntent?.manual_review_requested),
          analysis: latestSplitAnalysis,
          intent: latestSplitIntent,
          nextCapabilityAvailable: consultationSplittingAvailable,
          nextSourceReady: suggestionReadiness.ready,
          nextSourceReadinessMessage: suggestionReadiness.message,
          nextTranscriptId: transcriptId,
        });
          splitGenerateController?.applyWorkspaceState({
           capabilityEnabled: consultationSplittingEnabled,
           capabilityAvailable: consultationSplittingAvailable,
           transcriptId,
           analysis: latestSplitAnalysis,
           draft: workspace.consultation_split_draft || null,
            availableTemplates: workspace.available_templates || [],
          });
          if (
            latestSplitIntent?.status === 'analysis_pending'
            && workspace.consultation_split_draft?.status === 'active'
            && latestSplitIntent.analysis_id === workspace.consultation_split_draft.analysis_id
          ) {
            // Restored review remains closed until the clinician opens it, but
            // its server-projected intent can be confirmed or continued.
            splitReviewController?.setContinueAvailable?.(true);
          }
          multipleProblemsController?.applyWorkspaceState({
            capabilityAvailable: consultationSplittingAvailable,
            nextTranscriptId: transcriptId,
            multipleProblems: transcript?.multiple_problems,
          });
          syncGenerationAvailability(readActiveDraftText());
          splitPartialActionsController?.applyWorkspaceState(workspace.consultation_split_batch || null, transcriptId);
          splitAnalysisRestorationPoller?.updateWorkspace();
          renderRestoredSplitOperationStatus(workspace);
        const validNoteTargets = [...(transcriptId ? [{ id: workingNoteTargetId(transcriptId) }] : []), ...workspaceNoteDocuments];
        const selectedSplitDocument = selectedNoteSlotKey
          ? workspaceNoteDocuments.find((document) => document.split_slot_key === selectedNoteSlotKey)
          : null;
        selectedNoteDocumentId = selectedSplitDocument?.id
          || (validNoteTargets.some((document) => document.id === selectedNoteDocumentId)
            ? selectedNoteDocumentId
            : (selectedDocumentFromList(workspaceNoteDocuments, null)?.id || (transcriptId ? workingNoteTargetId(transcriptId) : null)));
        selectedFollowupDocumentId = selectedDocumentFromList(followupDocuments, selectedFollowupDocumentId)?.id || null;
        const selectedNote = workspaceNoteDocuments.find((document) => document.id === selectedNoteDocumentId);
        const selectedFollowup = followupDocuments.find((document) => document.id === selectedFollowupDocumentId);
        const needsSelectedContent = selectedNote?.content_hydrated === false || selectedFollowup?.content_hydrated === false;
        const hydrationEndpoint = needsSelectedContent ? workspaceEndpointForTranscript(transcriptId) : null;
        if (hydrationEndpoint !== selectedSummaryHydrationEndpoint) {
          selectedSummaryHydrationEndpoint = hydrationEndpoint;
          if (hydrationEndpoint && !shouldSuspendHiddenWorkspaceRealtime()) {
            void fetchWorkspace(transcriptId, { guardTranscriptId: transcriptId }).finally(() => {
              if (selectedSummaryHydrationEndpoint === hydrationEndpoint) selectedSummaryHydrationEndpoint = null;
            });
          }
        }
        const noteRegionSignature = workspaceRegionSignature({
          transcriptId,
          workingNoteMode: workingNote?.mode || '',
          workingNoteUpdatedAt: workingNote?.updated_at || '',
          splitBatchId: latestSplitBatch?.batch_id || '',
          splitBatchPhase: latestSplitBatch?.status || '',
          splitPlaceholderPhase: splitPlaceholderState?.phase || '',
          documents: noteDocuments.map(generatedDocumentRegionData),
        });
        const followupRegionSignature = workspaceRegionSignature({
          transcriptId,
          documents: followupDocuments.map(generatedDocumentRegionData),
        });
        const noteRegionChanged = noteRegionSignature !== lastNoteRegionSignature;
        const followupRegionChanged = followupRegionSignature !== lastFollowupRegionSignature;
        lastNoteRegionSignature = noteRegionSignature;
        lastFollowupRegionSignature = followupRegionSignature;
        let preserveDirtyNoteEditor = true;
        if (noteRegionChanged) {
          const noteRenderState = renderSelectedNote();
          preserveDirtyNoteEditor = Boolean(noteRenderState?.preservedEditor);
        }
        renderSplitBatchFallback();
        if (followupRegionChanged) {
          const preserveDirtyFollowupEditor = shouldPreserveFollowupEditorRender(selectedFollowupDocumentId || '');
          renderSelectedFollowup({ preserveEditor: preserveDirtyFollowupEditor });
        }
        structuredEditor.syncStructuredEditorAvailability();
        setMicButtons(isCaptureUiActive());
        setDictationMicButtons(false);
        syncDictationControls();
        if (!preserveDirtyNoteEditor) {
          structuredEditor.syncStructuredTemplateUi();
        }
        syncTemplatePickerUi();
        renderStatusPill();
        if (
          latestIngestionJobStatus === 'queued'
          || latestIngestionJobStatus === 'processing'
          || currentTranscriptStatus === 'uploading'
          || currentTranscriptStatus === 'queued'
          || currentTranscriptStatus === 'transcribing'
          || currentTranscriptStatus === 'processing'
          || noteDocuments.some((document) => document.status === 'queued' || document.status === 'processing')
          || splitGenerationBatchActive()
          || followupDocuments.some((document) => document.status === 'queued' || document.status === 'processing')
        ) {
          scheduleWorkspaceRefreshBurst();
        }
        syncWorkspaceRealtimeConnection();
        hasAppliedInitialWorkspacePayload = true;
      };

      async function fetchWorkspace(targetTranscriptId = transcriptId, options = {}) {
        return workspaceFetchCoordinator?.fetchWorkspace(targetTranscriptId, options) || null;
      }

      const shouldPollWhileLiveCaptureActive = () => {
        return captureController.shouldPollWhileLiveCaptureActive();
      };

      const isLiveCaptureUiActive = () => {
        return captureController.isLiveCaptureUiActive();
      };

      const isCaptureUiActive = () => {
        return captureController.isCaptureUiActive();
      };

      const shouldPreserveLiveMicStatus = () => {
        return captureController.shouldPreserveLiveMicStatus();
      };

      async function pollWorkspace() {
        if (!shouldUseWorkspacePollingFallback()) return;
        if (!transcriptId) return;
        const liveCaptureActive = shouldPollWhileLiveCaptureActive();
        if (!liveCaptureActive) return;
        const workspace = await fetchWorkspace();
        const keepPollingForLiveCapture = shouldPollWhileLiveCaptureActive();
        if (workspace && keepPollingForLiveCapture) {
          window.setTimeout(pollWorkspace, 1200);
        }
      }

        const getConfirmSplitIntentId = () => {
          const analysisId = splitReviewController?.getDraft?.()?.analysis_id;
          if (!analysisId) return null;
          const operation = splitGenerateController?.getOperation?.();
          if (operation?.transcriptId === transcriptId && operation.analysisId === analysisId) {
            return operation.intentId || null;
          }
          return latestSplitIntent?.status === 'analysis_pending' && latestSplitIntent.analysis_id === analysisId
            ? latestSplitIntent.intent_id : null;
        };
      const setContinueOneNoteAvailable = (available) => {
          const isAvailable = Boolean(available);
          if (splitContinueOneNoteButton) {
            splitContinueOneNoteButton.hidden = !isAvailable;
            splitContinueOneNoteButton.disabled = !isAvailable;
          }
          splitReviewController?.setContinueAvailable?.(isAvailable);
        };
       let pendingProblemSuggestionRequest = null;
       let pendingProblemBatchRequest = null;
       const postLivingPlanAction = async (url, body) => {
         const options = { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body };
         let response;
         try { response = await csrfFetch(url, options); }
         catch (_) { response = await csrfFetch(url, options); }
         if (response.status >= 500) response = await csrfFetch(url, options);
         return response;
       };
       splitReviewController = createSplitReviewController({
         getTranscriptId: () => transcriptId,
         getSelectedTemplateId: () => generateOutputTemplateSelect?.value || null,
         saveSources: async ({ transcriptId: sourceTranscriptId } = {}) => {
           await saveWorkingNoteBeforeGeneration(sourceTranscriptId);
           if (sourceTranscriptId !== transcriptId) throw new Error('Consultation changed before source save completed.');
           await saveDictationBeforeGeneration(sourceTranscriptId);
           if (sourceTranscriptId !== transcriptId) throw new Error('Consultation changed before source save completed.');
         },
         refreshWorkspace: (nextTranscriptId) => fetchWorkspace(nextTranscriptId, {
           guardTranscriptId: nextTranscriptId,
         }),
         showMessage: showFlash,
         suggestProblems: async ({ transcriptId: targetTranscriptId, expectedRevision, selectedTemplateId, retryFailedAnalysis = false } = {}) => {
           if (!targetTranscriptId || targetTranscriptId !== transcriptId || !selectedTemplateId) return false;
           const templateWorkspace = await fetchWorkspace(targetTranscriptId, { guardTranscriptId: targetTranscriptId });
           if (targetTranscriptId !== transcriptId || !templateWorkspace) return false;
           const availableTemplateIds = new Set((templateWorkspace.available_templates || []).map((template) => String(template.id || template.template_id || '')));
           if (!availableTemplateIds.has(String(selectedTemplateId))) {
             showFlash('Choose an available template before suggesting problems.', 'warning');
             return false;
           }
           const sourceRevision = getExpectedSourceRevision();
           const signature = JSON.stringify([targetTranscriptId, expectedRevision, selectedTemplateId, Boolean(retryFailedAnalysis)]);
           if (pendingProblemSuggestionRequest?.signature !== signature) {
             pendingProblemSuggestionRequest = {
               signature,
               transcriptId: targetTranscriptId,
               url: `/api/v1/transcripts/${targetTranscriptId}/consultation-problem-suggestions`,
               body: JSON.stringify({
                 client_idempotency_key: crypto.randomUUID(),
                 expected_revision: expectedRevision,
                 expected_source_revision: sourceRevision,
                 selected_template_id: selectedTemplateId,
                 retry_failed_analysis: Boolean(retryFailedAnalysis),
               }),
             };
           }
           const pending = pendingProblemSuggestionRequest;
           const response = await postLivingPlanAction(pending.url, pending.body);
           if (targetTranscriptId !== transcriptId) return false;
           if (!response.ok) {
             if (response.status < 500) pendingProblemSuggestionRequest = null;
             else void fetchWorkspace(targetTranscriptId, { guardTranscriptId: targetTranscriptId });
             return false;
           }
           const result = await response.json();
           if (targetTranscriptId !== transcriptId) return false;
           pendingProblemSuggestionRequest = null;
           return result;
         },
         createNoteBatch: async ({ transcriptId: targetTranscriptId, plan } = {}) => {
           if (!targetTranscriptId || targetTranscriptId !== transcriptId || !plan?.plan_id) return false;
           const submittedPlan = structuredClone(plan);
           const generationContext = dictationGenerationContext;
           const contextIsCurrent = () => !generationContext || (
             generationContext.transcriptId === targetTranscriptId
             && isCurrentDictationContext(generationContext.transcriptId, generationContext.modalGeneration)
           );
           const templateWorkspace = await fetchWorkspace(targetTranscriptId, { guardTranscriptId: targetTranscriptId });
           if (targetTranscriptId !== transcriptId || !contextIsCurrent() || !templateWorkspace) return false;
           const availableTemplateIds = new Set((templateWorkspace.available_templates || []).map((template) => String(template.id || template.template_id || '')));
           if (submittedPlan.tiles.some((tile) => !availableTemplateIds.has(String(tile.template_id || '')))) {
             showFlash('A selected note template is no longer available. Choose an available template in Review.', 'warning');
             return false;
           }
           await saveWorkingNoteBeforeGeneration(targetTranscriptId);
           if (targetTranscriptId !== transcriptId || !contextIsCurrent()) return false;
           await saveDictationBeforeGeneration(targetTranscriptId);
           if (targetTranscriptId !== transcriptId || !contextIsCurrent()) return false;
           const sourceRevision = getExpectedSourceRevision();
           const signature = JSON.stringify([targetTranscriptId, submittedPlan.plan_id, submittedPlan.revision]);
           if (pendingProblemBatchRequest?.signature !== signature) {
             pendingProblemBatchRequest = {
               signature, transcriptId: targetTranscriptId,
               url: `/api/v1/transcripts/${targetTranscriptId}/consultation-note-batches`,
               body: JSON.stringify({
                 client_idempotency_key: crypto.randomUUID(),
                 expected_revision: submittedPlan.revision,
                 expected_source_revision: sourceRevision,
               }),
             };
           }
           const pending = pendingProblemBatchRequest;
           const response = await postLivingPlanAction(pending.url, pending.body);
           if (targetTranscriptId !== transcriptId) return false;
           if (!response.ok) {
             if (response.status < 500) pendingProblemBatchRequest = null;
             else void fetchWorkspace(targetTranscriptId, { guardTranscriptId: targetTranscriptId });
             return false;
           }
           const result = await response.json();
           if (targetTranscriptId !== transcriptId) return false;
           pendingProblemBatchRequest = null;
           return result;
         },
         onSplitBatchStarted: ({ draft, batchId, phase, pendingBatchId = false } = {}) => {
           startSplitPlaceholderBatch({ draft, batchId, phase, pendingBatchId });
         },
       });
       splitGenerateController = createSplitGenerateController({
         getCapabilityEnabled: () => splitCreateEnabled(),
         getCapabilityAvailable: () => consultationSplittingAvailable,
         getTranscriptId: () => transcriptId,
         getTemplateId: () => generateOutputTemplateSelect?.value || '',
         getExpectedSourceRevision,
         saveSources: async ({ transcriptId: sourceTranscriptId } = {}) => {
           const generationContext = dictationGenerationContext;
           const contextIsCurrent = () => !generationContext || (
             generationContext.transcriptId === sourceTranscriptId
             && isCurrentDictationContext(generationContext.transcriptId, generationContext.modalGeneration)
           );
           await saveWorkingNoteBeforeGeneration(sourceTranscriptId);
           if (!contextIsCurrent()) throw new Error('Dictation generation was canceled.');
           await saveDictationBeforeGeneration(sourceTranscriptId);
           if (!contextIsCurrent()) throw new Error('Dictation generation was canceled.');
         },
         refreshWorkspace: (nextTranscriptId, options) => fetchWorkspace(nextTranscriptId, options),
         reviewController: splitReviewController,
         getConfirmedDraft: () => splitReviewController?.getDraft?.() || null,
         onSplitBatchStarted: ({ draft, batchId, phase, pendingBatchId = false } = {}) => {
           startSplitPlaceholderBatch({ draft, batchId, phase, pendingBatchId });
         },
         setBusy: (busy) => {
           noteGenerationBusy = busy;
           syncGenerationAvailability(readActiveDraftText());
           syncDictationControls();
         },
          setStatus: (message, kind = 'info') => {
            if (splitOperationStatus) {
              splitOperationStatus.textContent = message || '';
              splitOperationStatus.hidden = !message;
              splitOperationStatus.dataset.statusKind = kind || 'info';
              splitOperationStatus.dataset.statusSource = message ? 'operation' : '';
            }
            if (message && ['warning', 'error', 'success'].includes(kind)) showFlash(message, kind);
          },
          setContinueAvailable: setContinueOneNoteAvailable,
          onGeneratedDocument: async (_document, { replayed = false, transcriptId: generatedTranscriptId } = {}) => {
            if (generatedTranscriptId !== transcriptId) return;
            splitPlaceholderState = null;
            selectedNoteSlotKey = null;
            selectedNoteDocumentId = null;
            setTab('output');
            showFlash(replayed ? 'Opened existing one-note request.' : 'Queued note generation.', 'success');
            await fetchWorkspace(generatedTranscriptId, { guardTranscriptId: generatedTranscriptId });
            if (generatedTranscriptId === transcriptId) scheduleWorkspaceRefreshBurst();
          },
        });
       const initialSuggestionReadiness = splitSuggestionReadiness();
       splitReviewController.applyWorkspaceState({
         nextTranscriptId: transcriptId,
         nextCapabilityAvailable: consultationSplittingAvailable,
         nextSourceReady: initialSuggestionReadiness.ready,
         nextSourceReadinessMessage: initialSuggestionReadiness.message,
       });
       splitPartialActionsController = createSplitPartialActionsController({
         getTranscriptId: () => transcriptId,
         refreshWorkspace: (nextTranscriptId, options) => fetchWorkspace(nextTranscriptId, options),
         selectDocument: async (documentId) => {
           if (await selectDocumentFromUi('note', documentId)) setTab('output');
         },
       });
       multipleProblemsController = createMultipleProblemsController({
         button: multipleProblemsToggle,
         getTranscriptId: () => transcriptId,
         onPendingChange: (pending) => {
           multipleProblemsSavePending = pending;
           syncGenerationAvailability(readActiveDraftText());
           syncDictationControls();
         },
         onPersisted: ({ transcriptId: savedTranscriptId }) => fetchWorkspace(savedTranscriptId, {
           guardTranscriptId: savedTranscriptId,
         }),
         showMessage: showFlash,
       });
       multipleProblemsController.applyWorkspaceState({
         capabilityAvailable: consultationSplittingAvailable,
         nextTranscriptId: transcriptId,
         multipleProblems: bootstrap.activeTranscriptMultipleProblems,
       });
       splitContinueOneNoteButton?.addEventListener('click', () => { void splitGenerateController?.continueAsOneNote(); });
      workspaceFetchCoordinator = createWorkspaceFetchCoordinator({
        fetcher: (endpoint) => fetch(endpoint, { credentials: 'include' }),
        endpointForTranscript: workspaceEndpointForTranscript,
        applyWorkspacePayload,
        getActiveTranscriptId: () => transcriptId,
        canSwitchTranscript: (targetTranscriptId) => (
          (!transcriptDraftEditor.dirty || targetTranscriptId === transcriptDraftEditor.transcriptId)
          && !(Boolean(telehealthUi?.isUnresolved?.())
            || Boolean(captureController?.isLiveCaptureUiActive?.())
            || currentTranscriptStatus === 'recording')
        ),
        getSelectionKey: () => JSON.stringify([selectedNoteDocumentId || null, selectedFollowupDocumentId || null]),
        requestsByEndpoint: workspaceFetchesByEndpoint,
      });
      splitAnalysisRestorationPoller = createSplitAnalysisRestorationPoller({
        getState: () => ({
          capabilityEnabled: consultationSplittingEnabled || Boolean(
            consultationSplittingAvailable && (
              splitGenerateController?.getOperation?.()?.manualReviewRequested
              || (latestSplitIntent?.manual_review_requested && latestSplitIntent?.status === 'analysis_pending')
            ),
          ),
          transcriptId,
          analysis: latestSplitAnalysis,
          intent: latestSplitIntent,
          draft: splitReviewController?.getRemoteDraft?.(),
        }),
        refreshWorkspace: (nextTranscriptId) => fetchWorkspace(nextTranscriptId, {
          guardTranscriptId: nextTranscriptId,
        }),
      });

      if (activeStatus) {
        reflectBackendStatus(activeStatus.textContent.trim(), initialTranscriptErrorMessage);
      }
      renderDraft(readActiveDraftText().trim());
      lastSavedDictationText = dictationCombinedInput?.value || '';
      syncGenerationAvailability(readActiveDraftText().trim());
      quickActionContextInput?.addEventListener('input', () => {
        syncGenerationAvailability(readActiveDraftText().trim());
      });
      runQuickActionSelect?.addEventListener('change', () => {
        syncGenerationAvailability(readActiveDraftText().trim());
      });
      structuredEditor.syncStructuredTemplateUi();
      syncTemplatePickerUi();
      syncDictationCompactOverflow();
      syncDictationControls();
      dictationCombinedInput?.addEventListener('input', () => {
        const nextValue = dictationCombinedInput.value;
        dictationDirty = nextValue !== lastSavedDictationText;
        syncDictationControls();
      });
      deepgramGapRetryButton?.addEventListener('click', async () => {
        const gap = activeTranscriptStreamGap;
        const transcriptAtClick = transcriptId;
        if (!gap?.recovery_available || gap.recovery_in_progress || !transcriptAtClick || streamGapActionBusy) return;
        streamGapActionBusy = true;
        deepgramGapRetryButton.disabled = true;
        if (deepgramGapDiscardButton) deepgramGapDiscardButton.disabled = true;
        try {
          const response = await csrfFetch(
            `/api/v1/transcripts/${encodeURIComponent(transcriptAtClick)}/deepgram-stream/${encodeURIComponent(gap.stream_id)}/retry`,
            { method: 'POST', credentials: 'include' },
          );
          if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not retry the retained live interval.'));
          if (transcriptId !== transcriptAtClick) return;
          activeTranscriptStreamGap = { ...gap, recovery_available: false, recovery_in_progress: true };
          renderDeepgramStreamGap(activeTranscriptStreamGap, { latest_ingestion_retry_available: false });
          if (deepgramGapMessage) deepgramGapMessage.textContent = 'Retry queued. Waiting for this transcription interval to be applied.';
          scheduleWorkspaceRefreshBurst({ attempts: 90, minimumAttempts: 8 });
        } catch (error) {
          if (transcriptId === transcriptAtClick && deepgramGapMessage) {
            deepgramGapMessage.textContent = error instanceof Error ? error.message : 'Could not retry the retained live interval.';
          }
          if (deepgramGapRetryButton) deepgramGapRetryButton.disabled = false;
          if (deepgramGapDiscardButton) deepgramGapDiscardButton.disabled = false;
        } finally {
          streamGapActionBusy = false;
        }
      });
      deepgramGapDiscardButton?.addEventListener('click', async () => {
        const gap = activeTranscriptStreamGap;
        const transcriptAtClick = transcriptId;
        if (!gap || gap.recovery_in_progress || activeTranscriptStreamGapRetryAvailable || !transcriptAtClick || streamGapActionBusy) return;
        if (!window.confirm('Discard this unresolved live audio interval? It cannot be recovered after you discard it.')) return;
        streamGapActionBusy = true;
        deepgramGapDiscardButton.disabled = true;
        if (deepgramGapRetryButton) deepgramGapRetryButton.disabled = true;
        try {
          const response = await csrfFetch(
            `/api/v1/transcripts/${encodeURIComponent(transcriptAtClick)}/deepgram-stream/${encodeURIComponent(gap.stream_id)}/discard`,
            { method: 'POST', credentials: 'include' },
          );
          if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not discard the unresolved live interval.'));
          if (transcriptId !== transcriptAtClick) return;
          renderDeepgramStreamGap(null, null);
          window.showToast?.('Unresolved live interval discarded', 'success', 3000);
          void pollWorkspace();
        } catch (error) {
          if (transcriptId === transcriptAtClick && deepgramGapMessage) {
            deepgramGapMessage.textContent = error instanceof Error ? error.message : 'Could not discard the unresolved live interval.';
          }
          if (deepgramGapDiscardButton) deepgramGapDiscardButton.disabled = false;
          if (deepgramGapRetryButton) deepgramGapRetryButton.disabled = false;
        } finally {
          streamGapActionBusy = false;
        }
      });
      dictationCta?.addEventListener('click', () => {
        if (isConsultationCaptureActive()) {
          showFlash('Stop the consultation recording before adding post-consultation dictation.', 'error');
          syncDictationCtaState();
          return;
        }
        void openDictationModal({ highlightRecord: true });
      });
      dictationCompactEdit?.addEventListener('click', () => void openDictationModal());
      dictationCompactMore?.addEventListener('click', () => {
        if (!dictationCompactBody || !dictationCompactMore) return;
        const expanded = dictationCompactBody.classList.toggle('is-expanded');
        dictationCompactMore.textContent = expanded ? 'Show less' : 'Show more';
      });
      dictationModalCloseButtons.forEach((button) => {
        button.addEventListener('click', () => void closeDictationModal());
      });
      dictationCancelButton?.addEventListener('click', () => void closeDictationModal());
      dictationLiveToggleButton?.addEventListener('click', () => {
        if (!dictationLiveStreamingAvailable || dictationRecordingState !== 'idle' || dictationLiveCapture || dictationLiveFailurePending) return;
        dictationLiveMode = !dictationLiveMode;
        setDictationMicStatus(dictationLiveMode ? 'Live dictation selected.' : 'Ready for dictation.');
        syncDictationControls();
      });
      dictationLiveUseConfirmedButton?.addEventListener('click', () => {
        if (!dictationLiveFailurePending || !dictationLivePreview.confirmedText) return;
        appendDictationLiveWindow(dictationLivePreview.confirmedText);
        dictationLiveFailurePending = false;
        if (!dictationLiveStreamingAvailable) dictationLiveMode = false;
        dictationLiveCommittedText = [];
        clearDictationLivePreview();
        setDictationSessionProgress('');
        setDictationMicStatus('Confirmed words added to dictation.', 'success');
        syncDictationControls();
      });
      dictationLiveDiscardButton?.addEventListener('click', () => {
        if (!dictationLiveFailurePending) return;
        dictationLiveFailurePending = false;
        if (!dictationLiveStreamingAvailable) dictationLiveMode = false;
        dictationLiveCommittedText = [];
        clearDictationLivePreview();
        setDictationSessionProgress('');
        setDictationMicStatus('Unfinished live audio discarded.');
        syncDictationControls();
      });
      const prepareExampleDictationCapture = async () => {
        if (!activeTranscriptIsExample) return true;
        if (dictationDirty) {
          const saved = await saveDictationAndMaybeGenerate({ generate: false });
          if (!saved) return false;
        }
        if (!(await ensureNormalConsultation())) return false;
        await openDictationModal();
        return Boolean(dictationModal && !dictationModal.hidden);
      };
      dictationRecordToggleButton?.addEventListener('click', async () => {
        if (dictationRecordingState === 'recording') {
          stopDictationRecording({ keepAudio: true });
        } else if (dictationRecordingState === 'paused') {
          stopDictationRecording({ keepAudio: true });
        } else {
          if (activeTranscriptIsExample) {
            try {
              if (!(await prepareExampleDictationCapture())) return;
            } catch (error) {
              showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
              return;
            }
          }
          void startDictationRecording();
        }
      });
      dictationPauseRecordingButton?.addEventListener('click', () => {
        if (dictationRecordingState === 'recording') {
          pauseDictationRecording();
        } else if (dictationRecordingState === 'paused') {
          resumeDictationRecording();
        }
      });
      dictationRetryTranscriptionButton?.addEventListener('click', () => {
        void transcribePendingDictationAudio();
      });
      dictationAudioActionTrigger?.addEventListener('click', async () => {
        if (!canUseDictationInput()) {
          setDictationMicStatus(dictationUnavailableCopy(), 'error');
          return;
        }
        dictationFileInput?.click();
      });
      dictationFileInput?.addEventListener('change', async () => {
        const file = dictationFileInput.files?.[0] || null;
        if (!file) return;
        if (activeTranscriptIsExample) {
          try {
            if (dictationDirty) {
              const saved = await saveDictationAndMaybeGenerate({ generate: false });
              if (!saved) return;
            }
            if (!(await ensureNormalConsultation())) return;
            await openDictationModal();
            if (!dictationModal || dictationModal.hidden) return;
          } catch (error) {
            showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
            return;
          }
        }
        dictationPendingAudioBlob = file;
        dictationPendingAudioFilename = file.name || 'dictation-upload.webm';
        dictationNeedsExplicitRetry = false;
        const payload = await transcribePendingDictationAudio();
        if (payload) {
          dictationFileInput.value = '';
        }
      });
      dictationSaveButton?.addEventListener('click', () => void saveDictationAndMaybeGenerate({ generate: false }));
      dictationSaveGenerateButton?.addEventListener('click', () => void saveDictationAndMaybeGenerate({ generate: true }));
      dictationTemplateSelect?.addEventListener('change', chooseTemplateFromDictationModal);
      document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && dictationModal && !dictationModal.hidden) {
          event.preventDefault();
          if (dictationRecordingState === 'recording' || dictationRecordingState === 'paused') {
            showFlash('Stop dictation before closing.', 'warning');
            return;
          }
          void closeDictationModal();
        }
      });
      document.addEventListener('openscribe:legacy-structured-context-changed', () => {
        syncGenerationAvailability(readActiveDraftText().trim());
      });
      layoutController.attach();
      setMicButtons(false);
      {
        if (!(shouldPreserveLiveMicStatus() && !(latestIngestionJobStatus === 'failed' && latestIngestionErrorMessage))) {
          const micStatusState = defaultMicStatusState();
          setMicStatus(micStatusState.message, micStatusState.kind);
        }
        const dictationMicStatusState = defaultDictationMicStatusState();
        setDictationMicStatus(dictationMicStatusState.message, dictationMicStatusState.kind);
      }
      syncWorkspaceRealtimeConnection();
      if (transcriptId && shouldUseWorkspacePollingFallback()) {
        window.setTimeout(() => {
          if (shouldUseWorkspacePollingFallback()) {
            fetchWorkspace();
          }
        }, 0);
      }

      syncRecordingModeControl(activeIngestionMode || userAppPreferences.preferred_recording_mode || 'whole_file');

      captureController.attachDomListeners();
      attachTranscribeActions({
        dom: {
          activeDraft,
          bulkDeleteForm,
          clearStructuredSelectionButton,
          copyStructuredLinesButton,
          copyTranscriptButton,
          copyRedactedTranscriptButton,
          fileInput,
          followupSelector,
          followupHistory,
          followupOutputTitle,
          followupOutputSubtitle,
          latestFollowupOutput,
          generateFollowupForm,
          generateFollowupTrigger,
          generatedStructuredPanel,
          generateOutputForm,
          generateOutputTemplateSelect,
          latestGeneratedOutput,
          newSessionForm,
          noteSelector,
          quickActionCombobox,
          quickActionComboboxToggle,
          quickActionComboboxLabel,
          quickActionComboboxPanel,
          quickActionOptions,
          quickActionNoResults,
          quickActionContextRecordButton,
          quickActionContextRecordLabel,
          quickActionContextInput,
          quickActionSearchInput,
          quickActionContextStatus,
          contextCharCount,
          clearQuickActionButton,
          copyLatestFollowupButton,
          deleteLatestFollowupButton,
          regenerateLatestFollowupButton,
          followupGenerateLabel,
          followupWorkspace,
          followupHistoryRail,
          followupHistoryToggle,
          followupHistoryOpenButton,
          followupHistoryScrim,
          followupHistorySearch,
          followupHistoryNoResults,
          recordingModeSelect,
          renameTitleInput,
          retryIngestionForm,
          retryIngestionTrigger,
          retryIngestionJobIdInput,
          runQuickActionForm,
          runQuickActionSelect,
          runQuickActionTrigger,
          selectStructuredSelectionButton,
          sessionList,
          structuredCopyStatus,
          titleForm,
          uploadForm,
          pendingAudioRetryRegion,
          pendingAudioRetryMessage,
          pendingAudioRetryButton,
          pendingAudioDiscardButton,
        },
        routeBase,
        getTranscriptId: () => transcriptId,
        getTranscriptSelectionVersion: () => transcriptSelectionGeneration,
        getSelectedFollowup: () => workspaceFollowupDocuments.find(
          (document) => document.id === selectedFollowupDocumentId && document.transcript_id === transcriptId,
        ),
        getIsFollowupTabActive: () => currentAssistantTab === 'followups',
        onTranscriptSelectionIntent: () => { transcriptSelectionGeneration += 1; },
        getTranscriptText: () => currentDraftText,
        getExpectedSourceRevision,
        getRedactedCopySource: () => {
          const structured = Array.isArray(workspaceStructuredTurns);
          return {
            revision: structured ? null : transcriptDraftEditor.revision,
            available: structured ? !transcriptTurnsEditor?.dirty : hasCurrentDraftPreview() && !transcriptEditingBlocked(),
            structuredRevision: structured ? workspaceStructuredRevisionId : null,
            selection: transcriptSelectionGeneration,
          };
        },
        flushTranscriptDraft,
        getActiveIngestionMode: () => activeIngestionMode,
        getIsLiveCaptureUiActive: () => isLiveCaptureUiActive(),
        getIsRecordingSwitchBlocked: () => Boolean(telehealthUi?.isUnresolved?.()) || Boolean(captureController?.isLiveCaptureUiActive?.()) || currentTranscriptStatus === 'recording',
        getIsTelehealthSelected: () => Boolean(telehealthUi?.isSelectedOrUnresolved?.()),
        selectDocumentFromUi,
        showFlash,
        showCopyToast,
        parseErrorMessage,
        fetchWorkspace,
        pollWorkspace,
        scheduleWorkspaceRefreshBurst,
        syncTranscriptTitleIfNeeded,
        persistPendingEditorsBeforeWorkspaceSwitch,
        waitForGenerationSubmission,
        enqueueTemplateGeneration,
        setVisibleStatus,
        setSessionProgress,
        setRetryAvailability,
        reflectBackendStatus,
        syncGenerationAvailability: () => syncGenerationAvailability(readActiveDraftText().trim()),
        persistUserAppPreferences,
        handleOutputTemplateChange,
        setMicButtons,
        setTab,
        structuredEditor,
        saveWorkingNoteBeforeGeneration,
        saveDictationBeforeGeneration,
        clearWorkingNote: async () => {
          if (workingNoteClearInFlight) return workingNoteClearInFlight;
          workingNoteClearInFlight = (async () => {
            if (!transcriptId) return;
            const targetTranscriptId = transcriptId;
            const targetId = workingNoteTargetId(targetTranscriptId);
            const pendingClear = workingNoteClearAttempts.pending;
            if (!pendingClear && (noteEditorDirty || workingNoteSaveAttempts.pending) && transcriptId === targetTranscriptId) {
              const saved = await persistNoteEditsUntilDrained({ keepalive: false, targetTranscriptId });
              if (!saved || transcriptId !== targetTranscriptId || noteEditorDirty) return;
            }
            if (!pendingClear && !workingNoteHasContent() && !activeWorkingNote?.mode) {
              if (discardEmptyWorkingNoteDraft()) {
                showFlash('Working note draft cleared.', 'success');
              }
              return;
            }
            if (!window.confirm('Clear this working note? This cannot be undone.')) return;
            const endpoint = `/api/v1/transcripts/${targetTranscriptId}/working-note`;
            let attempt = pendingClear;
            if (attempt && attempt.transcriptId !== targetTranscriptId) {
              showFlash('The earlier working-note clear could not be resolved. Reopen that consultation to retry it.', 'error');
              return;
            }
            if (!attempt) {
              const expectedRevision = currentNoteRevision(targetId);
              if (!Number.isInteger(expectedRevision) || expectedRevision < 0) {
                showFlash('The working note revision is unavailable. Refresh before clearing.', 'error');
                return;
              }
              let operationId;
              try {
                operationId = newWorkingNoteOperationId();
              } catch (error) {
                showFlash(error instanceof Error ? error.message : 'Secure operation IDs are unavailable.', 'error');
                return;
              }
              attempt = workingNoteClearAttempts.prepare({
                endpoint,
                method: 'DELETE',
                payload: { expected_updated_at: noteSaveExpectedUpdatedAtForTarget(targetId) },
                expectedRevision,
                operationId,
                targetId,
                transcriptId: targetTranscriptId,
                editVersion: noteEditVersion,
              });
            }
            const outcome = await workingNoteClearAttempts.transmit(attempt, (frozenAttempt) => csrfFetch(frozenAttempt.endpoint, {
              method: frozenAttempt.method,
              credentials: 'include',
              headers: { 'Content-Type': 'application/json' },
              body: frozenAttempt.body,
            }));
            if (workingNoteClearAttempts.pending !== attempt) return;
            if (outcome.kind === 'uncertain') {
              showFlash('The clear could not be confirmed. Retry clearing this working note to resolve it safely.', 'error');
              return;
            }
            if (outcome.kind === 'rejected') {
              if (outcome.response.status === 409) {
                noteSaveConflictShown = true;
                showFlash('Working note changed elsewhere. The clear was not applied. Reload to review the latest note before trying again.', 'error');
              } else {
                showFlash(await parseErrorMessage(outcome.response, 'Could not clear working note.'), 'error');
              }
              return;
            }
            workingNoteClearAttempts.acknowledge(attempt);
            if (transcriptId !== targetTranscriptId || currentRenderedNoteTargetId() !== targetId) return;
            activeWorkingNote = { revision: outcome.result.revision };
            const clearHadLaterEdits = attempt.editVersion !== noteEditVersion;
            if (clearHadLaterEdits) {
              dirtyNoteTargetId = targetId;
              dirtyNoteMode = currentRenderedNoteMode();
              dirtyNoteExpectedUpdatedAt = '';
              dirtyNoteExpectedRevision = outcome.result.revision;
              noteEditorDirty = true;
              latestGeneratedOutput.dataset.latestGeneratedUpdatedAt = '';
              latestGeneratedOutput.dataset.latestGeneratedRevision = String(outcome.result.revision);
              noteAutosave.markDirty({ immediate: true });
            } else {
              resetWorkingNoteEditorContent(activeWorkingNote);
              clearNoteEditorDirty();
              selectedNoteDocumentId = targetId;
              renderSelectedNote({ forceRenderEditor: true });
            }
            showFlash('Working note cleared.', 'success');
            void fetchWorkspace();
          })();
          try {
            return await workingNoteClearInFlight;
          } finally {
            workingNoteClearInFlight = null;
          }
        },
      });

      // This is entirely inert unless the default-off server rollout flag
      // rendered an explicit phone toggle. The microphone recorder remains
      // authoritative for every ordinary consultation.
      telehealthUi = attachTelehealthControls({
        getTranscriptId: () => transcriptId,
        getIngestionMode: () => activeIngestionMode,
        canUseRecording: canUseWholeFileInput,
        beforeStartRecording: flushTranscriptDraft,
        isOtherRecordingActive: () => Boolean(
          captureController?.isCaptureUiActive?.()
          || currentTranscriptStatus === 'recording'
          || ['recording', 'paused'].includes(dictationRecordingState)
        ),
        getPreferences: () => userAppPreferences,
        persistPreferences: persistUserAppPreferences,
        csrfFetch,
        setClinicianMicLevel: (rms, speechDetected) => captureController?.setExternalMicLevel?.(rms, speechDetected),
        resetClinicianMicLevel: () => captureController?.resetExternalMicLevel?.(),
        refreshWorkspace: async () => { await fetchWorkspace(); },
        scheduleWorkspaceRefreshBurst,
        showNotice: showFlash,
      });
      telehealthUi.setOrdinaryControlsSync?.(() => setMicButtons(Boolean(captureController?.isCaptureUiActive?.())));

      createGuidedTour({
        dom: {
          guideStartButtons,
          tourDialog: tourOverlay,
          tourHighlight,
          tourCard,
          tourTitle,
          tourBody,
          tourProgress,
          tourAnnouncement: document.querySelector('[data-tour-announcement]'),
          tourBackButton,
          tourNextButton,
          tourCloseButtons,
        },
        getCurrentTab: () => currentAssistantTab,
        setTab,
        isBlocked: () => {
          const anotherModalIsOpen = [...document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]')]
            .some((dialog) => (
              dialog !== tourOverlay
              && !dialog.closest('[hidden], [inert]')
              && dialog.getClientRects().length > 0
            ));
          return Boolean(
            isConsultationCaptureActive()
            || captureController?.isLiveCaptureUiActive?.()
            || currentTranscriptStatus === 'recording'
            || ['recording', 'paused'].includes(dictationRecordingState)
            || dictationUiBusy
            || anotherModalIsOpen
          );
        },
        onBlocked: (message) => showFlash(
          message || 'Finish recording and close any open dialog before opening the guide.',
          'info',
        ),
        steps: [
          {
            target: '[data-tour-target="new-consultation"]',
            title: 'Start a consultation',
            body: 'Create a new consultation for a new encounter. Check its title before adding audio or notes.',
          },
          {
            target: '[data-tour-target="recent-consultations"]',
            title: 'Return to recent work',
            body: 'Reopen a consultation only to continue the same encounter.',
          },
          {
            target: '[data-tour-target="record-controls"]',
            title: 'Choose how to add audio',
            body: 'Confirm the recording mode and consent before starting. Keep the page open while capture is active.',
          },
          {
            target: '[data-tour-target="transcript-tab"]',
            title: 'Review the transcript',
            body: 'Check identity, dates, medicines, allergies, key facts, and important omissions. The transcript is draft source material.',
          },
          {
            target: '[data-tour-target="working-note-source"]',
            tab: 'output',
            title: 'Keep source notes separate',
            body: 'Keep clinician-authored context in Working note. Check its save status before creating a draft; editing a generated note does not change this source.',
          },
          {
            target: '[data-tour-target="dictation-source"]',
            title: 'Post-consultation dictation',
            body: 'Use this for a separate clinician summary, assessment, or plan. Review the preview and save explicitly; Cancel discards unsaved work.',
          },
          {
            target: '[data-template-picker-button]',
            tab: 'output',
            title: 'Create a draft note',
            body: 'Choose an approved template and create a draft. Generated text does not replace its source material.',
          },
          {
            target: '[data-tour-target="notes-panel"]',
            tab: 'output',
            title: 'Review every section',
            body: 'Check facts, omissions, invented statements, uncertainty, placement, and versions. Follow Ups and Quick Actions create separate drafts; they are not sent automatically. Correct drafts before copying.',
          },
          {
            target: '[data-tour-target="followups-panel"]',
            tab: 'followups',
            title: 'Prepare follow-ups carefully',
            body: 'Choose a Quick Action, add context, then review the resulting draft. OpenScribe does not send follow-ups automatically.',
          },
          {
            target: '[data-copy-structured-lines], [data-copy-structured-section], [data-copy-latest-followup]',
            tab: 'output',
            title: 'Copy only verified text',
            body: 'Confirm the patient, consultation, and destination field. Read the pasted EPR text again; section-copy controls cannot verify the destination.',
          },
        ],
      }).attach();

      setupSidebarInfiniteScroll();
      document.addEventListener('transcribe:session-panel-opened', () => {
        scheduleSessionRailReveal(transcriptId);
      });
      if (document.querySelector('[data-session-panel]')?.getAttribute('aria-hidden') === 'false') {
        scheduleSessionRailReveal(transcriptId);
      }

      window.addEventListener('beforeunload', (event) => {
        if (!transcriptDraftEditor.dirty && !transcriptTurnsEditor?.dirty && !noteEditorDirty && !noteAutosave.pending
          && !workingNoteSaveAttempts.pending && !workingNoteClearAttempts.pending
          && !followupEditorDirty && !followupSaveInFlight && !hasUnsavedDictationDraft()) return;
        event.preventDefault();
        event.returnValue = '';
      });

      document.addEventListener('visibilitychange', () => {
        if (shouldSuspendHiddenWorkspaceRealtime()) {
          clearWorkspaceRefreshBurst();
          closeWorkspaceEventSource();
          splitAnalysisRestorationPoller?.setRealtimeConnected(false);
          return;
        }
        if (document.visibilityState === 'visible') {
          syncWorkspaceRealtimeConnection();
          void fetchWorkspace();
        }
      });

      window.addEventListener('pagehide', () => {
        captureController?.handlePageLifecycleExit?.();
        clearWorkspaceRefreshBurst();
        splitAnalysisRestorationPoller?.stop();
        closeWorkspaceEventSource();
        if (followupSaveTimer) {
          window.clearTimeout(followupSaveTimer);
          followupSaveTimer = null;
        }
        stopDictationRecording({ keepAudio: false });
        if (draftPreview?.timer) window.clearTimeout(draftPreview.timer);
        draftPreview = null;
        void flushTranscriptDraft({ keepalive: true });
        void transcriptTurnsEditor?.flush({ keepalive: true });
        void noteAutosave.flush({ keepalive: true });
        void persistFollowupEditsSilently({ keepalive: true });
      });

      window.setTimeout(() => {
        if (exampleConsultationPending && !transcriptId && !exampleInitializationStarted) {
          exampleInitializationStarted = true;
          void initializeExampleConsultation();
          return;
        }
        const emptyConsultationSubmitter = newSessionForm?.querySelector('[name="start_if_empty"]');
        const startEmptyConsultation = () => {
          if (!emptyConsultationSubmitter || transcriptId || transcriptDraftEditor.dirty
            || transcriptSelectionGeneration !== initialTranscriptSelectionGeneration) return false;
          newSessionForm.requestSubmit(emptyConsultationSubmitter);
          return true;
        };
        const transferDialog = document.querySelector('dialog[data-team-transfer-dialog][open]');
        if (emptyConsultationSubmitter && transferDialog) {
          // A full-page submit would discard the one-time notice.
          const startAfterTransferNotice = () => {
            if (transferDialog.open) return;
            transferDialog.removeEventListener('close', startAfterTransferNotice);
            startEmptyConsultation();
          };
          transferDialog.addEventListener('close', startAfterTransferNotice);
        } else if (startEmptyConsultation()) {
          return;
        }
        if (!hasAppliedInitialWorkspacePayload) {
          void fetchWorkspace();
        }
      }, 250);
      window.setTimeout(pollWorkspace, 1200);
