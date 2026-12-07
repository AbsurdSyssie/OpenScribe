import { csrfFetch } from '../csrf.js';
import { createGeneratedNoteRegenerationController } from './regeneration.js?v=20260911-note-regeneration';

export function attachTranscribeActions({
  dom,
  routeBase,
  getTranscriptId,
  getExpectedSourceRevision = () => undefined,
  getTranscriptSelectionVersion = () => 0,
  getSelectedFollowup,
  getIsFollowupTabActive = () => true,
  onTranscriptSelectionIntent,
  getTranscriptText,
  getRedactedCopySource,
  flushTranscriptDraft,
  getActiveIngestionMode,
  getIsLiveCaptureUiActive,
  getIsRecordingSwitchBlocked,
  getIsTelehealthSelected,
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
  syncGenerationAvailability,
  persistUserAppPreferences,
  handleOutputTemplateChange,
  setMicButtons,
  setTab,
  structuredEditor,
  saveWorkingNoteBeforeGeneration,
  saveDictationBeforeGeneration,
  clearWorkingNote,
}) {
  const FOLLOWUP_HISTORY_OPEN_KEY = 'openscribe:transcribe:followup-history-open';
  let followupSubmitting = false;
  let followupRegenerating = false;
  let quickActionComboboxOpen = false;
  let pendingWholeFileUpload = null;
  let quickActionCaptureLeaseId = null;
  let quickActionCaptureLeaseTimer = null;
  const pendingAudioRetryOwner = 'file-upload';
  const sharedPendingAudioRetry = () => dom.pendingAudioRetryButton?._openscribePendingAudioRetry || null;
  const releaseQuickActionCaptureLease = async (leaseId = quickActionCaptureLeaseId) => {
    if (!leaseId || quickActionCaptureLeaseId !== leaseId) return;
    if (quickActionCaptureLeaseTimer) window.clearInterval(quickActionCaptureLeaseTimer);
    quickActionCaptureLeaseTimer = null;
    quickActionCaptureLeaseId = null;
    try { await csrfFetch(`/api/v1/capture-activity/${encodeURIComponent(leaseId)}`, { method: 'DELETE', credentials: 'include', keepalive: true }); } catch (_) {}
  };
  const beginQuickActionCaptureLease = async (transcriptId) => {
    const response = await csrfFetch('/api/v1/capture-activity', {
      method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ transcript_id: transcriptId, source: 'quick_action' }),
    });
    if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not start audio capture.'));
    const lease = await response.json();
    if (!lease?.id) throw new Error('The server did not confirm audio capture.');
    quickActionCaptureLeaseId = lease.id;
    const leaseId = lease.id;
    quickActionCaptureLeaseTimer = window.setInterval(async () => {
      if (quickActionCaptureLeaseId !== leaseId) return;
      const controller = new AbortController();
      const timeoutId = window.setTimeout(() => controller.abort(), 10000);
      try {
        const renewed = await csrfFetch(`/api/v1/capture-activity/${encodeURIComponent(leaseId)}/renew`, {
          method: 'POST', credentials: 'include', signal: controller.signal,
        });
        if (!renewed.ok) throw new Error('Capture lease renewal failed.');
      } catch (_) {
        if (quickActionCaptureLeaseId !== leaseId) return;
        if (quickActionContextRecorder && quickActionContextRecorder.state !== 'inactive') {
          window.clearInterval(quickActionCaptureLeaseTimer);
          quickActionCaptureLeaseTimer = null;
          stopQuickActionContextRecording();
        } else {
          quickActionContextStarting = false;
          void releaseQuickActionCaptureLease(leaseId);
          syncQuickActionContextRecorderControls();
        }
        setQuickActionContextStatus('Recording stopped because the server could not confirm it.', 'error');
      } finally {
        window.clearTimeout(timeoutId);
      }
    }, 15000);
    return leaseId;
  };

  const newUploadIdempotencyKey = () => {
    if (window.crypto?.randomUUID) return window.crypto.randomUUID();
    if (!window.crypto?.getRandomValues) return null;
    const bytes = window.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  };
  const isRecoverableUploadResponse = (response) => response.status === 429 || response.status >= 500;
  const uploadRetryDelayMs = (attempt, response = null) => {
    const retryAfterSeconds = Number(response?.headers?.get?.('Retry-After'));
    if (Number.isFinite(retryAfterSeconds) && retryAfterSeconds > 0) return Math.min(retryAfterSeconds * 1000, 10000);
    return Math.min(2000 * (2 ** Math.max(0, attempt - 1)), 10000);
  };
  const clearPendingWholeFileUpload = () => {
    pendingWholeFileUpload = null;
    if (sharedPendingAudioRetry()?.owner === pendingAudioRetryOwner) {
      dom.pendingAudioRetryButton._openscribePendingAudioRetry = null;
    }
    if (dom.pendingAudioRetryRegion) dom.pendingAudioRetryRegion.hidden = true;
    if (dom.pendingAudioRetryMessage) dom.pendingAudioRetryMessage.textContent = '';
    if (dom.pendingAudioRetryButton) dom.pendingAudioRetryButton.disabled = false;
  };
  const showPendingWholeFileUpload = (message, retry, transcriptId) => {
    pendingWholeFileUpload = { retry, transcriptId };
    if (dom.pendingAudioRetryButton) {
      dom.pendingAudioRetryButton._openscribePendingAudioRetry = {
        owner: pendingAudioRetryOwner,
        retry,
        transcriptId,
        discard: () => {
          clearPendingWholeFileUpload();
          if (dom.fileInput) dom.fileInput.value = '';
          setSessionProgress('Pending audio discarded. Choose a replacement recording when ready.');
        },
      };
    }
    if (dom.pendingAudioRetryMessage) dom.pendingAudioRetryMessage.textContent = `${message} Audio is still available in this tab.`;
    if (dom.pendingAudioRetryRegion) dom.pendingAudioRetryRegion.hidden = false;
    if (dom.pendingAudioRetryButton) dom.pendingAudioRetryButton.disabled = false;
  };

  const noteRegenerationController = createGeneratedNoteRegenerationController({
    root: dom.noteSelector,
    showFlash,
    queueRegeneration: async ({ generatedDocumentId, steeringText, steeringPreset }) => {
      if (!generatedDocumentId) return null;
      if (persistPendingEditorsBeforeWorkspaceSwitch
        && !(await persistPendingEditorsBeforeWorkspaceSwitch())) return null;
      const response = await csrfFetch(`/api/v1/generated-documents/${generatedDocumentId}/regenerate`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          steering_text: steeringText || null,
          steering_preset: steeringPreset || null,
        }),
      });
      if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not regenerate the note.'));
      const queued = await response.json();
      showFlash('Note regeneration started.', 'success');
      await fetchWorkspace();
      if (queued?.id) await selectDocumentFromUi('note', queued.id);
      scheduleWorkspaceRefreshBurst();
      return queued;
    },
  });

  const followupCopyText = () => {
    const node = dom.latestFollowupOutput?.querySelector('[data-followup-copy-body]');
    if (node instanceof HTMLTextAreaElement || node instanceof HTMLInputElement) {
      return node.value.trim();
    }
    return node?.textContent?.trim() || '';
  };

  const filteredQuickActionOptions = () => (dom.quickActionOptions || []).filter((option) => !option.hidden);

  const setQuickActionComboboxOpen = (open, { focusSearch = false } = {}) => {
    const next = Boolean(open && dom.quickActionComboboxPanel && !dom.quickActionComboboxToggle?.disabled);
    quickActionComboboxOpen = next;
    if (dom.quickActionComboboxPanel) dom.quickActionComboboxPanel.hidden = !next;
    dom.quickActionComboboxToggle?.setAttribute('aria-expanded', next ? 'true' : 'false');
    dom.quickActionSearchInput?.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (!next) dom.quickActionSearchInput?.removeAttribute('aria-activedescendant');
    if (next && focusSearch) {
      dom.quickActionSearchInput?.focus();
      dom.quickActionSearchInput?.select();
    }
  };

  const filterQuickActionOptions = () => {
    const query = String(dom.quickActionSearchInput?.value || '').trim().toLowerCase();
    let visibleCount = 0;
    (dom.quickActionOptions || []).forEach((option) => {
      const haystack = `${option.dataset.quickActionName || ''} ${option.dataset.quickActionDescription || ''}`.toLowerCase();
      option.hidden = Boolean(query && !haystack.includes(query));
      if (!option.hidden) visibleCount += 1;
    });
    if (dom.quickActionNoResults) dom.quickActionNoResults.hidden = visibleCount > 0 || !query;
  };

  const syncQuickActionControl = () => {
    const selectedId = dom.runQuickActionSelect?.value || '';
    const selectedOption = dom.runQuickActionSelect?.selectedOptions?.[0] || null;
    const selectedLabel = selectedId
      ? (selectedOption?.dataset.quickActionName || selectedOption?.textContent?.trim() || 'Quick action')
      : 'Choose a quick action';
    if (dom.quickActionComboboxLabel) dom.quickActionComboboxLabel.textContent = selectedLabel;
    if (dom.clearQuickActionButton) dom.clearQuickActionButton.hidden = !selectedId;
    (dom.quickActionOptions || []).forEach((option) => {
      const isSelected = (option.dataset.quickActionId || '') === selectedId;
      option.setAttribute('aria-selected', isSelected ? 'true' : 'false');
      option.classList.toggle('is-selected', isSelected);
    });
    const hiddenIdInput = dom.runQuickActionForm?.querySelector('[data-quick-action-id-input]');
    if (hiddenIdInput) hiddenIdInput.value = selectedId;
    syncGenerationAvailability?.();
  };

  const setFollowupSubmitting = (submitting) => {
    followupSubmitting = Boolean(submitting);
    if (dom.followupGenerateLabel) dom.followupGenerateLabel.textContent = followupSubmitting ? 'Starting…' : 'Generate';
    syncFollowupRequest();
  };

  const clearSteeringAfterQueue = () => {
    if (!dom.quickActionContextInput) return;
    dom.quickActionContextInput.value = '';
    dom.quickActionContextInput.dispatchEvent(new Event('input', { bubbles: true }));
  };

  let quickActionContextRecorder = null;
  let quickActionContextStream = null;
  let quickActionContextChunks = [];
  let quickActionContextRecording = false;
  let quickActionContextStarting = false;
  let quickActionContextTranscribing = false;

  const setQuickActionContextStatus = (message = '') => {
    if (dom.quickActionContextStatus) {
      dom.quickActionContextStatus.textContent = message;
    }
  };

  const syncQuickActionContextRecorderControls = () => {
    if (dom.quickActionContextRecordButton) {
      const voiceUnavailable = dom.quickActionContextRecordButton.dataset.voiceUnavailable === 'true';
      dom.quickActionContextRecordButton.disabled = !quickActionContextRecording && (
        voiceUnavailable || quickActionContextStarting || quickActionContextTranscribing || !getTranscriptId() || Boolean(dom.quickActionContextInput?.disabled)
      );
      dom.quickActionContextRecordButton.dataset.state = quickActionContextTranscribing
        ? 'transcribing'
        : (quickActionContextRecording ? 'recording' : 'idle');
      const icon = dom.quickActionContextRecordButton.querySelector('[data-lucide]');
      if (icon) icon.setAttribute('data-lucide', quickActionContextTranscribing ? 'loader-circle' : (quickActionContextRecording ? 'square' : 'mic'));
      dom.quickActionContextRecordButton.setAttribute('aria-label', quickActionContextRecording ? 'Stop recording' : (voiceUnavailable ? 'Voice input unavailable' : 'Record context'));
      dom.quickActionContextRecordButton.title = voiceUnavailable ? 'Voice input unavailable' : (quickActionContextRecording ? 'Stop recording' : 'Record context');
    }
    if (dom.quickActionContextRecordLabel) {
      dom.quickActionContextRecordLabel.textContent = quickActionContextRecording ? 'Stop recording' : 'Record context';
    }
    window.lucide?.createIcons?.({ attrs: { 'aria-hidden': 'true' } });
    if (!dom.quickActionContextInput && quickActionContextRecording) stopQuickActionContextRecording();
  };

  const appendTextToField = (field, text) => {
    if (!field) return;
    const next = String(text || '').trim();
    if (!next) return;
    const start = Number.isInteger(field.selectionStart) ? field.selectionStart : field.value.length;
    const end = Number.isInteger(field.selectionEnd) ? field.selectionEnd : start;
    const before = field.value.slice(0, start);
    const after = field.value.slice(end);
    const prefix = before && !/\s$/.test(before) ? ' ' : '';
    const suffix = after && !/^\s/.test(after) ? ' ' : '';
    field.value = `${before}${prefix}${next}${suffix}${after}`;
    const caret = before.length + prefix.length + next.length;
    field.setSelectionRange?.(caret, caret);
    field.dispatchEvent(new Event('input', { bubbles: true }));
    field.focus();
  };

  const uploadQuickActionContextAudio = async (blob) => {
    const transcriptId = getTranscriptId();
    if (!transcriptId || !blob) return;
    const formData = new FormData();
    formData.append('audio', blob, 'quick-action-context.webm');
    quickActionContextTranscribing = true;
    setQuickActionContextStatus('Turning recording into text…');
    syncQuickActionContextRecorderControls();
    const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/quick-action-context/preview-audio-file`, {
      method: 'POST',
      credentials: 'include',
      body: formData,
    });
    if (!response.ok) {
      throw new Error(await parseErrorMessage(response, 'Could not transcribe quick-action context.'));
    }
    const body = await response.json();
    const text = String(body.text || '').trim();
    if (text) {
      appendTextToField(dom.quickActionContextInput, text);
      setQuickActionContextStatus('Text added.');
    } else {
      setQuickActionContextStatus('No speech heard.');
    }
    quickActionContextTranscribing = false;
    syncQuickActionContextRecorderControls();
  };

  const stopQuickActionContextStream = () => {
    quickActionContextStream?.getTracks?.().forEach((track) => track.stop());
    quickActionContextStream = null;
  };

  const startQuickActionContextRecording = async () => {
    if (quickActionContextStarting || quickActionContextRecording) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      showFlash('Context recording is not supported in this browser.', 'error');
      return;
    }
    quickActionContextStarting = true;
    syncQuickActionContextRecorderControls();
    let captureLeaseId = null;
    try {
      const transcriptId = getTranscriptId();
      if (!transcriptId) throw new Error('Open a consultation before recording context.');
      captureLeaseId = await beginQuickActionCaptureLease(transcriptId);
      quickActionContextChunks = [];
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!quickActionContextStarting || quickActionCaptureLeaseId !== captureLeaseId) {
        stream.getTracks?.().forEach((track) => track.stop());
        await releaseQuickActionCaptureLease(captureLeaseId);
        return;
      }
      quickActionContextStream = stream;
      quickActionContextRecorder = new MediaRecorder(quickActionContextStream);
      quickActionContextRecorder.addEventListener('dataavailable', (event) => {
        if (event.data && event.data.size > 0) {
          quickActionContextChunks.push(event.data);
        }
      });
      quickActionContextRecorder.addEventListener('stop', async () => {
        quickActionContextRecording = false;
        syncQuickActionContextRecorderControls();
        const type = quickActionContextRecorder?.mimeType || 'audio/webm';
        const blob = quickActionContextChunks.length ? new Blob(quickActionContextChunks, { type }) : null;
        stopQuickActionContextStream();
        quickActionContextRecorder = null;
        if (!blob) {
          setQuickActionContextStatus('No speech heard.');
          await releaseQuickActionCaptureLease(captureLeaseId);
          return;
        }
        try {
          await uploadQuickActionContextAudio(blob);
        } catch (error) {
          quickActionContextTranscribing = false;
          const message = error instanceof Error ? error.message : 'Could not transcribe quick-action context.';
          setQuickActionContextStatus('');
          showFlash(message, 'error');
        } finally {
          await releaseQuickActionCaptureLease(captureLeaseId);
          syncQuickActionContextRecorderControls();
        }
      });
      quickActionContextStarting = false;
      quickActionContextRecording = true;
      quickActionContextRecorder.start();
      setQuickActionContextStatus('Recording…');
      syncQuickActionContextRecorderControls();
    } catch (_) {
      quickActionContextStarting = false;
      await releaseQuickActionCaptureLease(captureLeaseId);
      quickActionContextRecording = false;
      stopQuickActionContextStream();
      setQuickActionContextStatus('');
      syncQuickActionContextRecorderControls();
      showFlash('Microphone access was denied or unavailable.', 'error');
    }
  };

  const stopQuickActionContextRecording = () => {
    if (!quickActionContextRecorder || quickActionContextRecorder.state === 'inactive') return;
    setQuickActionContextStatus('Turning recording into text…');
    quickActionContextRecorder.stop();
  };

  const deleteGeneratedDocument = async ({ documentId, confirmMessage, fallbackMessage, successMessage }) => {
    if (!documentId || !window.confirm(confirmMessage)) return;
    try {
      const response = await csrfFetch(`/api/v1/generated-documents/${documentId}`, {
        method: 'DELETE',
        credentials: 'include',
      });
      if (!response.ok) {
        throw new Error(await parseErrorMessage(response, fallbackMessage));
      }
      showFlash(successMessage, 'success');
      await fetchWorkspace();
    } catch (error) {
      showFlash(error instanceof Error ? error.message : fallbackMessage, 'error');
    }
  };

  const deleteSelectedNote = async () => {
    const generatedDocumentId = dom.latestGeneratedOutput?.dataset.latestGeneratedId || '';
    const selectedKind = dom.latestGeneratedOutput?.dataset.latestGeneratedKind || '';
    if (selectedKind === 'working_note') {
      await clearWorkingNote?.();
      return;
    }
    await deleteGeneratedDocument({
      documentId: generatedDocumentId,
      confirmMessage: 'Delete this note permanently?',
      fallbackMessage: 'Could not delete the note.',
      successMessage: 'Note deleted.',
    });
  };

  dom.noteSelector?.addEventListener('click', (event) => {
    if (event.target instanceof Element && event.target.closest('[data-note-regenerate]')) {
      return;
    }
    const hoverDeleteButton = event.target.closest('[data-note-hover-delete]');
    if (hoverDeleteButton) {
      event.preventDefault();
      event.stopPropagation();
      const documentId = hoverDeleteButton.dataset.documentId || '';
      void selectDocumentFromUi('note', documentId).then((selected) => {
        if (selected !== false) {
          void deleteSelectedNote();
        }
      });
      return;
    }
    const button = event.target.closest('[data-document-id]');
    if (!button) return;
    selectDocumentFromUi('note', button.dataset.documentId || '');
  });

  dom.followupSelector?.addEventListener('click', (event) => {
    const button = event.target.closest('[data-document-id]');
    if (!button) return;
    selectDocumentFromUi('followup', button.dataset.documentId || '');
  });

  dom.followupHistory?.addEventListener('click', async (event) => {
    const editButton = event.target.closest('[data-followup-history-edit]');
    if (editButton) {
      event.preventDefault();
      event.stopPropagation();
      if (followupRegenerating || followupSubmitting || editButton.disabled) return;
      const documentId = editButton.closest('[data-document-id]')?.dataset.documentId;
      const transcriptId = getTranscriptId();
      const transcriptSelectionVersion = getTranscriptSelectionVersion();
      if (!documentId || !(await selectDocumentFromUi('followup', documentId))) return;
      if (getTranscriptId() !== transcriptId || getTranscriptSelectionVersion() !== transcriptSelectionVersion
        || getSelectedFollowup?.()?.id !== documentId || !getIsFollowupTabActive()) return;
      if (historyMobileMedia.matches && !dom.followupHistoryRail?.hidden) {
        closeHistoryRail({ restoreFocus: false });
      }
      const historyMenu = dom.followupHistory?.querySelector('[data-followup-history-menu][open]');
      if (historyMenu) historyMenu.open = false;
      openFollowupRequestEditor();
      return;
    }

    const copyButton = event.target.closest('[data-followup-copy]');
    if (copyButton) {
      event.preventDefault();
      event.stopPropagation();
      const card = copyButton.closest('[data-document-id]');
      const documentId = card?.dataset.documentId || '';
      if (!documentId || !(await selectDocumentFromUi('followup', documentId))) return;
      const text = followupCopyText();
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showCopyToast();
      } catch (_) {
        showFlash('Could not copy the follow-up.', 'error');
      }
      return;
    }

    const deleteButton = event.target.closest('[data-followup-delete]');
    if (deleteButton) {
      event.preventDefault();
      event.stopPropagation();
      const generatedDocumentId = deleteButton.dataset.generatedDocumentId || '';
      await deleteGeneratedDocument({
        documentId: generatedDocumentId,
        confirmMessage: 'Delete this follow-up permanently? This cannot be undone.',
        fallbackMessage: 'Could not delete the follow-up.',
        successMessage: 'Follow-up deleted.',
      });
      return;
    }

    const button = event.target.closest('[data-followup-history-select]');
    if (!button) return;
    const card = button.closest('[data-document-id]');
    selectDocumentFromUi('followup', card?.dataset.documentId || '');
  });

  dom.copyLatestFollowupButton?.addEventListener('click', async () => {
    const text = followupCopyText();
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      showCopyToast();
    } catch (_) {
      showFlash('Could not copy the follow-up.', 'error');
    }
  });

  dom.deleteLatestFollowupButton?.addEventListener('click', async () => {
    const generatedDocumentId = dom.latestFollowupOutput?.dataset.latestFollowupId || '';
    await deleteGeneratedDocument({
      documentId: generatedDocumentId,
      confirmMessage: 'Delete this follow-up permanently? This cannot be undone.',
      fallbackMessage: 'Could not delete the follow-up.',
      successMessage: 'Follow-up deleted.',
    });
  });

  const followupWorkspace = dom.followupWorkspace;
  const followupRequestView = followupWorkspace?.querySelector('[data-followup-request-view]');
  const followupRequestText = followupWorkspace?.querySelector('[data-followup-request-text]');
  const followupRequestExtra = followupWorkspace?.querySelector('[data-followup-request-extra]');
  const followupRequestExtraText = followupWorkspace?.querySelector('[data-followup-request-extra-text]');
  const followupRequestEditor = followupWorkspace?.querySelector('[data-followup-request-editor]');
  const followupRequestInputWrap = followupWorkspace?.querySelector('[data-followup-request-input-wrap]');
  const followupRequestInput = followupWorkspace?.querySelector('[data-followup-request-input]');
  const followupContextInputWrap = followupWorkspace?.querySelector('[data-followup-context-input-wrap]');
  const followupContextEditLabel = followupWorkspace?.querySelector('[data-followup-context-edit-label]');
  const followupContextEdit = followupWorkspace?.querySelector('[data-followup-context-edit]');
  const followupRequestSubmit = followupWorkspace?.querySelector('[data-followup-request-submit]');
  const followupRequestCancel = followupWorkspace?.querySelector('[data-followup-request-cancel]');
  const followupEditSubtitle = followupWorkspace?.querySelector('[data-followup-edit-subtitle]');
  const followupEditButton = followupWorkspace?.querySelector('[data-followup-edit-latest]');
  const followupRegenerateButton = dom.regenerateLatestFollowupButton;
  const followupRegenerateLabel = followupRegenerateButton?.querySelector('[data-followup-regenerate-label]');
  let displayedFollowupId = '';
  let followupSelectionVersion = 0;
  let followupRequestEdit = null;
  const followupCanEditInstructions = (selected) => (
    selected?.content_hydrated !== false && ['ready', 'failed'].includes(selected?.status)
  );
  const followupComposerBlocked = () => Boolean(followupRequestEdit || followupRegenerating || followupSubmitting);

  const syncFollowupRequest = () => {
    if (!followupRequestEditor) {
      syncGenerationAvailability?.();
      return;
    }
    const selected = getSelectedFollowup?.();
    const selectedId = selected?.id || '';
    const isQuickAction = selected?.generator_type === 'quick_action';
    const editable = followupCanEditInstructions(selected);
    const contextText = selected?.follow_up_context_text || '';
    if (selectedId !== displayedFollowupId) {
      displayedFollowupId = selectedId;
      followupSelectionVersion += 1;
      followupRequestEdit = null;
      followupRequestView.open = false;
    }
    const editing = Boolean(followupRequestEdit && editable);
    if (!editing) {
      followupRequestEdit = null;
      followupRequestInput.value = '';
      followupContextEdit.value = '';
    }
    followupRequestText.textContent = isQuickAction
      ? (contextText || 'No context added.')
      : (selected?.follow_up_prompt_text || 'No saved request available.');
    followupRequestExtra.hidden = isQuickAction || !contextText;
    followupRequestExtraText.textContent = isQuickAction ? '' : contextText;
    followupRequestView.hidden = !selectedId || editing;
    dom.latestFollowupOutput.hidden = editing;
    if (dom.followupOutputTitle) dom.followupOutputTitle.readOnly = editing;
    if (dom.followupOutputSubtitle) dom.followupOutputSubtitle.hidden = editing;
    if (followupEditSubtitle) followupEditSubtitle.hidden = !editing;
    followupRequestEditor.hidden = !editing;
    followupRequestEditor.setAttribute('aria-busy', editing && followupRegenerating ? 'true' : 'false');
    followupRequestInputWrap.hidden = isQuickAction;
    followupRequestInput.disabled = !editing || isQuickAction || followupRegenerating;
    followupContextInputWrap.hidden = !isQuickAction && !contextText;
    followupContextEdit.disabled = !editing || followupContextInputWrap.hidden || followupRegenerating;
    followupContextEditLabel.textContent = isQuickAction ? 'Context and instructions (optional)' : 'Additional instructions (optional)';
    followupRequestSubmit.hidden = !editing;
    followupRequestSubmit.disabled = !editing || followupRegenerating || (!isQuickAction && !followupRequestInput.value.trim());
    followupRequestSubmit.textContent = editing && followupRegenerating ? 'Starting…' : 'Generate';
    followupRequestCancel.hidden = !editing;
    followupRequestCancel.disabled = followupRegenerating;
    followupRegenerateButton.hidden = editing;
    followupRegenerateButton.disabled = !editable || followupComposerBlocked() || (!isQuickAction && !selected?.follow_up_prompt_text?.trim());
    if (followupRegenerateLabel) followupRegenerateLabel.textContent = followupRegenerating && !editing ? 'Starting…' : 'Regenerate';
    followupEditButton.hidden = editing;
    followupEditButton.disabled = !editable || followupComposerBlocked();
    followupEditButton.setAttribute('aria-expanded', editing ? 'true' : 'false');
    if (dom.copyLatestFollowupButton) dom.copyLatestFollowupButton.hidden = editing;
    if (dom.deleteLatestFollowupButton) dom.deleteLatestFollowupButton.hidden = editing;
    const composerBlocked = followupComposerBlocked() ? 'true' : 'false';
    if (followupWorkspace.dataset.followupComposerBlocked !== composerBlocked) {
      followupWorkspace.dataset.followupComposerBlocked = composerBlocked;
      syncGenerationAvailability?.();
    }
  };

  const openFollowupRequestEditor = () => {
    const selected = getSelectedFollowup?.();
    if (!followupRequestEditor || !followupCanEditInstructions(selected) || followupRegenerating || followupSubmitting) return;
    if (followupRequestEdit?.documentId === selected.id) {
      (followupRequestEdit.isQuickAction ? followupContextEdit : followupRequestInput).focus();
      return;
    }
    followupRequestEdit = { documentId: selected.id, isQuickAction: selected.generator_type === 'quick_action' };
    followupRequestInput.value = selected.follow_up_prompt_text || '';
    followupContextEdit.value = selected.follow_up_context_text || '';
    syncFollowupRequest();
    (followupRequestEdit.isQuickAction ? followupContextEdit : followupRequestInput).focus();
  };
  followupEditButton?.addEventListener('click', openFollowupRequestEditor);

  followupRequestInput?.addEventListener('input', syncFollowupRequest);
  followupRequestCancel?.addEventListener('click', () => {
    if (followupRegenerating) return;
    followupRequestEdit = null;
    syncFollowupRequest();
    followupEditButton.focus();
  });
  const queueFollowupRegeneration = async ({ documentId, payload, edit = null }) => {
    const transcriptId = getTranscriptId();
    if (!transcriptId || followupRegenerating || followupSubmitting) return;
    const transcriptSelectionVersion = getTranscriptSelectionVersion();
    const documentSelectionVersion = followupSelectionVersion;
    const sameSelection = () => (
      getTranscriptId() === transcriptId
      && getTranscriptSelectionVersion() === transcriptSelectionVersion
      && followupSelectionVersion === documentSelectionVersion
      && getSelectedFollowup?.()?.id === documentId
      && getIsFollowupTabActive()
    );
    const sameAction = () => sameSelection() && followupRequestEdit === edit;
    followupRegenerating = true;
    syncFollowupRequest();
    try {
      if (persistPendingEditorsBeforeWorkspaceSwitch
        && !(await persistPendingEditorsBeforeWorkspaceSwitch())) return;
      if (!sameAction()) return;
      await saveWorkingNoteBeforeGeneration?.(transcriptId);
      if (!sameAction()) return;
      await saveDictationBeforeGeneration?.(transcriptId);
      if (!sameAction()) return;
      const response = await csrfFetch(`/api/v1/generated-documents/${documentId}/regenerate`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(await parseErrorMessage(response, 'We couldn’t regenerate the follow-up.'));
      const queued = await response.json();
      if (!sameAction()) return;
      followupRequestEdit = null;
      await finishQueuedFollowup(queued, { transcriptId, canPresent: sameSelection });
    } catch (error) {
      if (sameAction()) {
        showFlash(error instanceof Error ? error.message : 'We couldn’t regenerate the follow-up.', 'error');
      }
    } finally {
      followupRegenerating = false;
      syncFollowupRequest();
    }
  };
  followupRegenerateButton?.addEventListener('click', () => {
    const selected = getSelectedFollowup?.();
    if (!followupCanEditInstructions(selected) || followupRegenerateButton.disabled) return;
    void queueFollowupRegeneration({
      documentId: selected.id,
      payload: { steering_text: selected.follow_up_context_text || null },
    });
  });
  followupRequestEditor?.addEventListener('submit', (event) => {
    event.preventDefault();
    const edit = followupRequestEdit;
    if (!edit || followupRequestSubmit.disabled) return;
    const payload = { steering_text: followupContextEdit.value.trim() || null };
    if (!edit.isQuickAction) payload.follow_up_prompt_text = followupRequestInput.value.trim();
    void queueFollowupRegeneration({ documentId: edit.documentId, payload, edit });
  });

  if (dom.copyTranscriptButton) {
    dom.copyTranscriptButton.addEventListener('click', async () => {
      const text = (
        getTranscriptText?.()
        || (dom.activeDraft instanceof HTMLTextAreaElement || dom.activeDraft instanceof HTMLInputElement
          ? dom.activeDraft.value
          : dom.activeDraft?.textContent)
      )?.trim() || '';
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showCopyToast();
      } catch (_) {
        showFlash('Could not copy the transcript.', 'error');
      }
    });
  }

  if (dom.copyRedactedTranscriptButton) {
    dom.copyRedactedTranscriptButton.addEventListener('click', async () => {
      const transcriptId = getTranscriptId?.();
      if (!transcriptId) {
        showFlash('Select a consultation before copying its redacted transcript.', 'error');
        return;
      }
      const requestedTranscriptId = transcriptId;
      const source = getRedactedCopySource?.();
      if (source && !source.available) {
        showFlash('Wait for the transcript to save and the redaction check to finish before copying.', 'warning');
        return;
      }
      const revisionQuery = source?.revision != null ? `?expected_revision=${source.revision}` : '';
      try {
        const response = await csrfFetch(`/api/v1/transcripts/${requestedTranscriptId}/copy-redacted${revisionQuery}`, {
          method: 'POST',
          credentials: 'include',
        });
        if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not copy the redacted transcript.'));
        const payload = await response.json();
        const currentSource = getRedactedCopySource?.();
        if (getTranscriptId?.() !== requestedTranscriptId || (source
          && (!currentSource?.available || currentSource.revision !== source.revision
            || currentSource.structuredRevision !== source.structuredRevision
            || currentSource.selection !== source.selection))) return;
        if (!payload || typeof payload.text !== 'string' || !payload.text.trim()) {
          throw new Error('A non-empty redacted transcript is not available yet.');
        }
        await navigator.clipboard.writeText(payload.text);
        showCopyToast();
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not copy the redacted transcript.', 'error');
      }
    });
  }

  if (dom.copyStructuredLinesButton) {
    dom.copyStructuredLinesButton.addEventListener('click', async () => {
      const checkedRows = structuredEditor.collectSelectedNoteLines();
      if (checkedRows.length === 0) {
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = 'Select at least one note line to copy.';
        }
        return;
      }
      const copyReviewBlocker = structuredEditor.noteCopyReviewBlocker?.({ lines: checkedRows });
      if (copyReviewBlocker) {
        showFlash(copyReviewBlocker, 'error');
        return;
      }
      const grouped = new Map();
      checkedRows.forEach(({ label, text }) => {
        const lines = grouped.get(label) || [];
        lines.push(text);
        grouped.set(label, lines);
      });
      const textToCopy = [...grouped.entries()].map(([label, lines]) => {
        const body = lines.join('\n');
        return label ? `${label}:\n${body}` : body;
      }).join('\n\n');
      try {
        await navigator.clipboard.writeText(textToCopy);
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = `Copied ${checkedRows.length} selected statement${checkedRows.length === 1 ? '' : 's'} to the clipboard.`;
        }
        showCopyToast();
      } catch (_) {
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = 'Could not copy the selected statements.';
        } else {
          showFlash('Could not copy the selected statements.', 'error');
        }
      }
    });
  }

  if (dom.generatedStructuredPanel) {
    dom.generatedStructuredPanel.addEventListener('click', async (event) => {
      const copyButton = event.target.closest('[data-copy-structured-section]');
      if (!copyButton) return;
      event.preventDefault();
      event.stopPropagation();

      const section = copyButton.closest('[data-generated-structured-section]');
      const label = section?.dataset?.sectionLabel || '';
      const copyReviewBlocker = structuredEditor.noteCopyReviewBlocker?.({ section });
      if (copyReviewBlocker) {
        showFlash(copyReviewBlocker, 'error');
        return;
      }
      const lines = structuredEditor.collectStructuredSectionLines(section);
      if (lines.length === 0) {
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = label ? `No ${label} lines to copy.` : 'No section lines to copy.';
        }
        return;
      }
      const textToCopy = lines.join('\n');
      try {
        await navigator.clipboard.writeText(textToCopy);
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = `Copied ${label || 'section'} section to the clipboard.`;
        }
        showCopyToast();
      } catch (_) {
        if (dom.structuredCopyStatus) {
          dom.structuredCopyStatus.textContent = 'Could not copy the section.';
        } else {
          showFlash('Could not copy the section.', 'error');
        }
      }
    });
  }

  if (dom.clearStructuredSelectionButton) {
    dom.clearStructuredSelectionButton.addEventListener('click', () => {
      structuredEditor.clearStructuredSelection();
    });
  }

  if (dom.selectStructuredSelectionButton) {
    dom.selectStructuredSelectionButton.addEventListener('click', () => {
      structuredEditor.selectStructuredSelection();
    });
  }

  if (dom.generateOutputTemplateSelect) {
    dom.generateOutputTemplateSelect.addEventListener('change', async () => {
      const canContinue = await handleOutputTemplateChange?.();
      if (canContinue === false) {
        return;
      }
      const templateId = dom.generateOutputTemplateSelect.value || '';
      if (!templateId || !persistUserAppPreferences) {
        return;
      }
      try {
        await persistUserAppPreferences({ default_template_id: templateId });
      } catch (_) {}
    });
  }

  dom.sessionList?.addEventListener('click', async (event) => {
    const target = event.target instanceof Element ? event.target : null;
    const link = target?.closest('[data-session-link]');
    if (!link || !dom.sessionList.contains(link)) return;
    event.preventDefault();
    const nextTranscriptId = link.dataset.transcriptId;
    if (!nextTranscriptId || nextTranscriptId === getTranscriptId()) {
      return;
    }
    if (getIsRecordingSwitchBlocked?.()) {
      showFlash('Stop recording before switching consultations.', 'warning');
      return;
    }
    if (waitForGenerationSubmission && !(await waitForGenerationSubmission())) return;
    if (persistPendingEditorsBeforeWorkspaceSwitch
      && !(await persistPendingEditorsBeforeWorkspaceSwitch())) return;
    onTranscriptSelectionIntent?.();
    const workspace = await fetchWorkspace(nextTranscriptId, { allowTranscriptSwitch: true });
    if (!workspace) {
      if (getIsRecordingSwitchBlocked?.()) {
        showFlash('Stop recording before switching consultations.', 'warning');
        return;
      }
      if (flushTranscriptDraft && !(await flushTranscriptDraft())) return;
      window.location.assign(link.href);
      return;
    }
    const url = new URL(window.location.href);
    url.searchParams.set('transcript_id', nextTranscriptId);
    window.history.pushState({}, '', url.toString());
    showFlash('', 'success');
  });

  if (dom.newSessionForm) {
    dom.newSessionForm.addEventListener('submit', async (event) => {
      if (event.submitter?.name === 'start_if_empty') return;
      event.preventDefault();
      if (getIsRecordingSwitchBlocked?.()) {
        showFlash('Stop recording before creating a new consultation.', 'warning');
        return;
      }
      try {
        if (waitForGenerationSubmission && !(await waitForGenerationSubmission())) return;
        if (persistPendingEditorsBeforeWorkspaceSwitch
          && !(await persistPendingEditorsBeforeWorkspaceSwitch())) return;
        onTranscriptSelectionIntent?.();
        const preferredMode = dom.newSessionForm.querySelector('input[name="ingestion_mode"]')?.value || 'whole_file';
        const response = await csrfFetch('/api/v1/transcripts/start', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'Untitled session', ingestion_mode: preferredMode }),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not create a new consultation.'));
        }
        const transcript = await response.json();
        if (getIsRecordingSwitchBlocked?.()) {
          showFlash('Stop recording before switching consultations.', 'warning');
          return;
        }
        if (flushTranscriptDraft && !(await flushTranscriptDraft())) return;
        window.location.assign(`${routeBase}?transcript_id=${transcript.id}`);
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not create a new consultation.', 'error');
      }
    });
  }

  if (dom.recordingModeSelect) {
    dom.recordingModeSelect.addEventListener('change', async () => {
      const transcriptId = getTranscriptId();
      const targetMode = dom.recordingModeSelect.value || 'whole_file';
      const previousMode = getActiveIngestionMode() || 'whole_file';
      if (dom.recordingModeSelect.dataset.modeChangeInFlight === 'true') {
        dom.recordingModeSelect.value = previousMode;
        return;
      }
      if (getIsTelehealthSelected?.()) {
        dom.recordingModeSelect.value = previousMode;
        return;
      }
      if (!transcriptId || targetMode === previousMode) {
        dom.recordingModeSelect.value = previousMode;
        return;
      }
      dom.recordingModeSelect.dataset.modeChangeInFlight = 'true';
      try {
        await syncTranscriptTitleIfNeeded();
        if (getIsTelehealthSelected?.()) throw new Error('Turn off Telehealth before changing the recording mode.');
        const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}`, {
          method: 'PATCH',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ ingestion_mode: targetMode }),
        });
        if (!response.ok) {
          throw new Error(await parseErrorMessage(response, 'Could not change the recording mode for this consultation.'));
        }
        if (persistUserAppPreferences) {
          try {
            await persistUserAppPreferences({ preferred_recording_mode: targetMode });
          } catch (_) {}
        }
        await fetchWorkspace();
        setMicButtons(getIsLiveCaptureUiActive());
        showFlash(`Recording mode changed to ${targetMode === 'live_chunked' ? 'live capture' : 'recorded upload'}.`, 'success');
      } catch (error) {
        dom.recordingModeSelect.value = previousMode;
        setMicButtons(getIsLiveCaptureUiActive());
        showFlash(error instanceof Error ? error.message : 'Could not change the recording mode for this consultation.', 'error');
      } finally {
        delete dom.recordingModeSelect.dataset.modeChangeInFlight;
      }
    });
  }

  if (dom.bulkDeleteForm) {
    dom.bulkDeleteForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const selectedBoxes = [
        ...(dom.sessionList || window.document).querySelectorAll('[data-session-select]'),
      ].filter((checkbox) => checkbox.checked);
      const selectedIds = selectedBoxes.map((checkbox) => checkbox.value);
      if (selectedIds.length === 0) return;
      if (selectedBoxes.some((checkbox) => checkbox.dataset.hasSavedContent === 'true')) {
        const message = selectedIds.length === 1
          ? 'This consultation has saved content. Delete it permanently?'
          : 'One or more selected consultations have saved content. Delete them permanently?';
        if (!window.confirm(message)) return;
      }
      try {
        await Promise.all(selectedIds.map(async (selectedId) => {
          const response = await csrfFetch(`/api/v1/transcripts/${selectedId}`, {
            method: 'DELETE',
            credentials: 'include',
          });
          if (!response.ok) {
            throw new Error(await parseErrorMessage(response, 'Could not delete the selected sessions.'));
          }
        }));
        showFlash(`Deleted ${selectedIds.length} consultation${selectedIds.length === 1 ? '' : 's'}.`, 'success');
        window.location.assign(routeBase);
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not delete the selected consultations.', 'error');
      }
    });
  }

  if (dom.titleForm) {
    dom.titleForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      try {
        await syncTranscriptTitleIfNeeded();
        showFlash('Consultation title updated.', 'success');
        await fetchWorkspace();
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not update the consultation title.', 'error');
      }
    });
  }

  if (dom.renameTitleInput) {
    dom.renameTitleInput.addEventListener('blur', async () => {
      try {
        await syncTranscriptTitleIfNeeded();
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not update the consultation title.', 'error');
      }
    });
    dom.renameTitleInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        dom.titleForm?.requestSubmit();
      }
    });
  }

  if (dom.uploadForm) {
    dom.uploadForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (getIsTelehealthSelected?.()) {
        showFlash('Turn off Telehealth before uploading a recording.', 'warning');
        return;
      }
      if (dom.uploadForm.dataset.uploadInFlight === 'true') return;
      const transcriptId = getTranscriptId();
      if (!transcriptId || !dom.fileInput?.files || dom.fileInput.files.length === 0) return;
      if (sharedPendingAudioRetry()) {
        showFlash('Retry the pending audio upload before choosing another recording.', 'error');
        return;
      }
      const file = dom.fileInput.files[0];
      const idempotencyKey = newUploadIdempotencyKey();
      const retry = async () => {
        if (getIsTelehealthSelected?.()) {
          showFlash('Turn off Telehealth before uploading a recording.', 'warning');
          return false;
        }
        dom.uploadForm.dataset.uploadInFlight = 'true';
        try {
        if (flushTranscriptDraft && !(await flushTranscriptDraft())) {
          if (dom.pendingAudioRetryButton) dom.pendingAudioRetryButton.disabled = false;
          showFlash('Save the transcript edits before uploading a recording.', 'error');
          await fetchWorkspace(transcriptId, { guardTranscriptId: transcriptId });
          return false;
        }
        if (transcriptId !== getTranscriptId()) return false;
        if (dom.pendingAudioRetryButton) dom.pendingAudioRetryButton.disabled = true;
        setVisibleStatus('uploading');
        setSessionProgress('Uploading your recording...');
        setRetryAvailability(false);
        let lastError = new Error('Could not send the recording.');
        const maxAttempts = idempotencyKey ? 3 : 1;
        for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
          let response = null;
          try {
            await syncTranscriptTitleIfNeeded();
            if (getIsTelehealthSelected?.()) throw new Error('Turn off Telehealth before uploading a recording.');
            const formData = new FormData();
            formData.append('audio', file, file.name);
            response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/audio-file`, {
              method: 'POST',
              body: formData,
              credentials: 'include',
              headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
            });
            if (response.ok) {
              clearPendingWholeFileUpload();
              showFlash('Recording sent to be turned into text.', 'success');
              dom.fileInput.value = '';
              await fetchWorkspace();
              scheduleWorkspaceRefreshBurst();
              return true;
            }
            lastError = new Error(await parseErrorMessage(response, 'Could not send the recording.'));
            if (!isRecoverableUploadResponse(response)) throw lastError;
          } catch (error) {
            lastError = error instanceof Error ? error : new Error('Could not send the recording.');
            if (response && !isRecoverableUploadResponse(response)) break;
          }
          if (attempt < maxAttempts) {
            setSessionProgress(`Recording upload was interrupted. Retrying automatically (${attempt} of 2)...`);
            await new Promise((resolve) => window.setTimeout(resolve, uploadRetryDelayMs(attempt, response)));
          }
        }
        const message = lastError.message || 'Could not send the recording.';
        showFlash(message, 'error');
        reflectBackendStatus('failed', message);
        setRetryAvailability(false);
        showPendingWholeFileUpload(message, retry, transcriptId);
        return false;
        } finally {
          delete dom.uploadForm.dataset.uploadInFlight;
        }
      };
      await retry();
    });
  }

  dom.pendingAudioRetryButton?.addEventListener('click', () => {
    const pending = sharedPendingAudioRetry();
    if (pending?.owner !== pendingAudioRetryOwner) return;
    const retry = pending.retry;
    if (typeof retry !== 'function' || pending.transcriptId !== getTranscriptId()) return;
    dom.pendingAudioRetryButton.disabled = true;
    void retry();
  });
  dom.pendingAudioDiscardButton?.addEventListener('click', () => {
    const pending = sharedPendingAudioRetry();
    if (pending?.owner !== pendingAudioRetryOwner || typeof pending.discard !== 'function') return;
    if (!window.confirm('Discard this pending audio? It cannot be recovered after you discard it.')) return;
    pending.discard();
  });
  document.addEventListener('transcribe:active-transcript-changed', () => {
    const pending = sharedPendingAudioRetry();
    if (pending?.owner !== pendingAudioRetryOwner || !dom.pendingAudioRetryRegion) return;
    dom.pendingAudioRetryRegion.hidden = pending.transcriptId !== getTranscriptId();
  });

  if (dom.retryIngestionForm) {
    dom.retryIngestionForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const transcriptId = getTranscriptId();
      if (!transcriptId) return;
      if (flushTranscriptDraft && !(await flushTranscriptDraft())) return;
      if (transcriptId !== getTranscriptId()) return;
      const retryJobId = dom.retryIngestionJobIdInput?.value || '';
      if (dom.retryIngestionTrigger) dom.retryIngestionTrigger.disabled = true;
      setVisibleStatus('uploading');
      setSessionProgress('Retrying the failed transcription with the retained audio...');
      try {
        const endpoint = retryJobId
          ? `/api/v1/transcripts/${transcriptId}/ingestion-jobs/${retryJobId}/retry-audio`
          : `/api/v1/transcripts/${transcriptId}/retry-audio`;
        const response = await csrfFetch(endpoint, {
          method: 'POST',
          credentials: 'include',
        });
        if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not retry the failed transcription.'));
        showFlash('Transcription retry started.', 'success');
        setRetryAvailability(false);
        await fetchWorkspace();
        scheduleWorkspaceRefreshBurst();
      } catch (error) {
        const message = error instanceof Error ? error.message : 'Could not retry the failed transcription.';
        showFlash(message, 'error');
        reflectBackendStatus('failed', message);
        if (dom.retryIngestionTrigger) dom.retryIngestionTrigger.disabled = false;
      }
    });
  }

  if (dom.generateOutputForm) {
    dom.generateOutputForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const transcriptId = getTranscriptId();
      if (!transcriptId) return;
      if (!enqueueTemplateGeneration) return;
      const templateId = dom.generateOutputTemplateSelect?.value || dom.generateOutputForm.querySelector('[data-generate-template-id]')?.value || '';
      if (!templateId) return;
      try {
        const queued = await enqueueTemplateGeneration({ transcriptId, templateId });
        if (!queued) return;
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not enqueue note generation.', 'error');
      }
    });
  }

  const finishQueuedFollowup = async (queued, { transcriptId, canPresent } = {}) => {
    if (canPresent && !canPresent()) return;
    if (!canPresent) {
      clearSteeringAfterQueue();
      setTab('followups');
    }
    showFlash('Follow-up started.', 'success');
    await fetchWorkspace(transcriptId);
    if (canPresent && !canPresent()) return;
    if (queued?.id) await selectDocumentFromUi('followup', queued.id);
    scheduleWorkspaceRefreshBurst();
  };

  if (dom.generateFollowupForm) {
    dom.generateFollowupForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const transcriptId = getTranscriptId();
      const promptText = dom.quickActionContextInput?.value?.trim() || '';
      if (!transcriptId || !promptText || followupComposerBlocked()) return;
      setFollowupSubmitting(true);
      try {
        await saveWorkingNoteBeforeGeneration?.(transcriptId);
        await saveDictationBeforeGeneration?.(transcriptId);
        if (getTranscriptId() !== transcriptId) return;
        const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/generate-followup`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ prompt_text: promptText, expected_source_revision: getExpectedSourceRevision() }),
        });
        if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not create the follow-up.'));
        await finishQueuedFollowup(await response.json());
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not create the follow-up.', 'error');
      } finally {
        setFollowupSubmitting(false);
      }
    });
  }

  dom.runQuickActionSelect?.addEventListener('change', syncQuickActionControl);
  dom.quickActionComboboxToggle?.addEventListener('click', () => {
    setQuickActionComboboxOpen(!quickActionComboboxOpen, { focusSearch: !quickActionComboboxOpen });
  });
  dom.quickActionSearchInput?.addEventListener('input', filterQuickActionOptions);
  const chooseQuickActionOption = (option) => {
    if (!option || !dom.runQuickActionSelect) return;
    dom.runQuickActionSelect.value = option.dataset.quickActionId || '';
    dom.runQuickActionSelect.dispatchEvent(new Event('change', { bubbles: true }));
    setQuickActionComboboxOpen(false);
    dom.quickActionContextInput?.focus();
  };
  dom.quickActionOptions?.forEach((option) => {
    option.addEventListener('click', () => chooseQuickActionOption(option));
  });
  const moveQuickActionSearchActiveOption = (delta) => {
    const options = filteredQuickActionOptions();
    if (!options.length) return;
    const activeId = dom.quickActionSearchInput?.getAttribute('aria-activedescendant') || '';
    const currentIndex = options.findIndex((option) => option.id === activeId);
    const nextIndex = currentIndex < 0
      ? (delta > 0 ? 0 : options.length - 1)
      : (currentIndex + delta + options.length) % options.length;
    const nextOption = options[nextIndex];
    if (!nextOption?.id) return;
    dom.quickActionSearchInput?.setAttribute('aria-activedescendant', nextOption.id);
    nextOption.scrollIntoView?.({ block: 'nearest' });
  };
  dom.quickActionSearchInput?.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      setQuickActionComboboxOpen(false);
      dom.quickActionComboboxToggle?.focus();
      return;
    }
    if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      if (!quickActionComboboxOpen) setQuickActionComboboxOpen(true);
      moveQuickActionSearchActiveOption(event.key === 'ArrowDown' ? 1 : -1);
      return;
    }
    if (event.key === 'Enter') {
      const activeId = dom.quickActionSearchInput?.getAttribute('aria-activedescendant') || '';
      const activeOption = (dom.quickActionOptions || []).find((option) => option.id === activeId && !option.hidden);
      if (!activeOption) return;
      event.preventDefault();
      event.stopPropagation();
      chooseQuickActionOption(activeOption);
    }
  });
  dom.quickActionCombobox?.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      setQuickActionComboboxOpen(false);
      dom.quickActionComboboxToggle?.focus();
      return;
    }
    if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
    event.preventDefault();
    if (!quickActionComboboxOpen) setQuickActionComboboxOpen(true);
    const options = filteredQuickActionOptions();
    if (!options.length) return;
    if (event.target === dom.quickActionComboboxToggle) {
      dom.quickActionSearchInput?.focus();
      moveQuickActionSearchActiveOption(event.key === 'ArrowDown' ? 1 : -1);
      return;
    }
    const currentIndex = options.indexOf(window.document.activeElement);
    const delta = event.key === 'ArrowDown' ? 1 : -1;
    const nextOption = options[(currentIndex + delta + options.length) % options.length];
    nextOption.focus();
    dom.quickActionSearchInput?.removeAttribute('aria-activedescendant');
  });
  window.document.addEventListener('click', (event) => {
    if (quickActionComboboxOpen && !dom.quickActionCombobox?.contains(event.target)) {
      setQuickActionComboboxOpen(false);
    }
  });

  const bindCharacterCounter = (input, counter, max) => {
    if (!input || !counter) return;
    const limit = Number(input.getAttribute('maxlength')) || max;
    const update = () => {
      counter.textContent = `${input.value.length} / ${limit}`;
    };
    input.addEventListener('input', update);
    update();
  };
  bindCharacterCounter(dom.quickActionContextInput, dom.contextCharCount, 4000);

  dom.clearQuickActionButton?.addEventListener('click', () => {
    if (dom.runQuickActionSelect) dom.runQuickActionSelect.value = '';
    dom.runQuickActionSelect?.dispatchEvent(new Event('change', { bubbles: true }));
    dom.quickActionContextInput?.focus();
  });

  dom.quickActionContextInput?.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing || !(event.ctrlKey || event.metaKey)) return;
    event.preventDefault();
    dom.runQuickActionTrigger?.click();
  });

  dom.generateFollowupTrigger?.addEventListener('click', () => {
    dom.generateFollowupForm?.requestSubmit?.();
  });

  dom.runQuickActionTrigger?.addEventListener('click', () => {
    if (followupComposerBlocked()) return;
    if (dom.runQuickActionSelect?.value) {
      dom.runQuickActionForm?.requestSubmit?.();
      return;
    }
    if (!dom.quickActionContextInput?.value?.trim()) {
      showFlash('Choose a quick action or add context.', 'warning');
      return;
    }
    dom.generateFollowupForm?.requestSubmit?.();
  });

  if (dom.runQuickActionForm) {
    syncQuickActionControl();
    dom.runQuickActionForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const transcriptId = getTranscriptId();
      if (!transcriptId || followupComposerBlocked()) return;
      const quickActionId = dom.runQuickActionSelect?.value
        || dom.runQuickActionForm.querySelector('[data-quick-action-id-input]')?.value
        || '';
      const quickActionContextText = dom.quickActionContextInput?.value?.trim()
        || dom.runQuickActionForm.querySelector('[data-quick-action-context-hidden]')?.value?.trim()
        || '';
      if (!quickActionId) {
        showFlash('Choose a quick action or add context.', 'warning');
        return;
      }
      const hiddenIdInput = dom.runQuickActionForm.querySelector('[data-quick-action-id-input]');
      if (hiddenIdInput) {
        hiddenIdInput.value = quickActionId;
      }
      const hiddenContextInput = dom.runQuickActionForm.querySelector('[data-quick-action-context-hidden]');
      if (hiddenContextInput) {
        hiddenContextInput.value = quickActionContextText;
      }
      setFollowupSubmitting(true);
      try {
        await saveWorkingNoteBeforeGeneration?.(transcriptId);
        await saveDictationBeforeGeneration?.(transcriptId);
        if (getTranscriptId() !== transcriptId) return;
        const response = await csrfFetch(`/api/v1/transcripts/${transcriptId}/run-quick-action`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            quick_action_id: quickActionId,
            context_text: quickActionContextText || null,
            expected_source_revision: getExpectedSourceRevision(),
          }),
        });
        if (!response.ok) throw new Error(await parseErrorMessage(response, 'Could not create the follow-up.'));
        await finishQueuedFollowup(await response.json());
      } catch (error) {
        showFlash(error instanceof Error ? error.message : 'Could not create the follow-up.', 'error');
      } finally {
        setFollowupSubmitting(false);
      }
    });
  }

  dom.quickActionContextRecordButton?.addEventListener('click', () => {
    if (quickActionContextRecording) {
      stopQuickActionContextRecording();
    } else {
      void startQuickActionContextRecording();
    }
  });

  const setHistoryRailOpen = (open, { persist = true } = {}) => {
    const next = Boolean(open);
    dom.followupWorkspace?.setAttribute('data-history-collapsed', next ? 'false' : 'true');
    if (dom.followupHistoryRail) {
      dom.followupHistoryRail.hidden = !next;
      dom.followupHistoryRail.inert = !next;
      if (historyMobileMedia.matches && next) {
        dom.followupHistoryRail.setAttribute('role', 'dialog');
        dom.followupHistoryRail.setAttribute('aria-modal', 'true');
      } else {
        dom.followupHistoryRail.removeAttribute('role');
        dom.followupHistoryRail.removeAttribute('aria-modal');
      }
    }
    if (dom.followupHistoryOpenButton) {
      dom.followupHistoryOpenButton.hidden = next;
      dom.followupHistoryOpenButton.setAttribute('aria-expanded', next ? 'true' : 'false');
    }
    if (dom.followupHistoryScrim) dom.followupHistoryScrim.hidden = !next;
    dom.followupHistoryToggle?.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (persist && !historyMobileMedia.matches) {
      try { window.localStorage.setItem(FOLLOWUP_HISTORY_OPEN_KEY, next ? 'true' : 'false'); } catch (_) {}
    }
  };
  const historyMobileMedia = window.matchMedia('(max-width: 1180px)');
  const storedDesktopHistoryOpen = () => {
    try {
      const saved = window.localStorage.getItem(FOLLOWUP_HISTORY_OPEN_KEY);
      return saved === null ? true : saved === 'true';
    } catch (_) {
      return true;
    }
  };
  const initialHistoryOpen = historyMobileMedia.matches ? false : storedDesktopHistoryOpen();
  let historyRailReturnFocus = null;
  setHistoryRailOpen(initialHistoryOpen, { persist: false });
  const openHistoryRail = () => {
    historyRailReturnFocus = window.document.activeElement;
    setHistoryRailOpen(true);
    if (historyMobileMedia.matches) dom.followupHistorySearch?.focus();
  };
  const closeHistoryRail = ({ restoreFocus = historyMobileMedia.matches } = {}) => {
    setHistoryRailOpen(false);
    if (restoreFocus) (historyRailReturnFocus || dom.followupHistoryOpenButton)?.focus?.();
  };
  dom.followupHistoryToggle?.addEventListener('click', () => closeHistoryRail());
  dom.followupHistoryOpenButton?.addEventListener('click', openHistoryRail);
  dom.followupHistoryScrim?.addEventListener('click', () => closeHistoryRail());
  historyMobileMedia.addEventListener?.('change', (event) => {
    setHistoryRailOpen(event.matches ? false : storedDesktopHistoryOpen(), { persist: false });
  });
  window.document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    if (quickActionComboboxOpen) {
      setQuickActionComboboxOpen(false);
      dom.quickActionComboboxToggle?.focus();
      return;
    }
    if (dom.followupHistory?.querySelector('[data-followup-history-menu][open]')) return;
    if (window.matchMedia?.('(max-width: 1180px)').matches && !dom.followupHistoryRail?.hidden) {
      closeHistoryRail();
    }
  });
  window.document.addEventListener('keydown', (event) => {
    if (event.key !== 'Tab' || !historyMobileMedia.matches || dom.followupHistoryRail?.hidden) return;
    const focusable = [...dom.followupHistoryRail.querySelectorAll('button:not(:disabled), input:not(:disabled), summary, [tabindex]:not([tabindex="-1"])')]
      .filter((element) => {
        if (element.closest('[hidden]')) return false;
        const closedDetails = element.closest('details:not([open])');
        return !closedDetails || element.tagName === 'SUMMARY';
      });
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && window.document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && window.document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  const filterFollowupHistory = () => {
    const query = String(dom.followupHistorySearch?.value || '').trim().toLowerCase();
    let visible = 0;
    dom.followupHistory?.querySelectorAll('[data-followup-search-text]').forEach((item) => {
      item.hidden = Boolean(query && !String(item.dataset.followupSearchText || '').toLowerCase().includes(query));
      if (!item.hidden) visible += 1;
    });
    const noResults = dom.followupHistory?.querySelector('[data-followup-history-no-results]') || dom.followupHistoryNoResults;
    if (noResults) noResults.hidden = !query || visible > 0;
  };
  dom.followupHistorySearch?.addEventListener('input', filterFollowupHistory);
  window.document.addEventListener('transcribe:followup-history-rendered', () => {
    syncFollowupRequest();
    filterFollowupHistory();
    positionOpenFollowupHistoryMenus();
  });
  const positionFollowupHistoryMenu = (details) => {
    const summary = details?.querySelector('summary');
    const menu = details?.querySelector('[role="menu"]');
    if (!details?.open || !summary || !menu) return;
    const viewportPadding = 8;
    const summaryRect = summary.getBoundingClientRect();
    const menuRect = menu.getBoundingClientRect();
    const menuWidth = menuRect.width;
    const menuHeight = menuRect.height;
    let left = summaryRect.right - menuWidth;
    let top = summaryRect.bottom + 4;
    if (left < viewportPadding) left = viewportPadding;
    if (left + menuWidth > window.innerWidth - viewportPadding) {
      left = Math.max(viewportPadding, window.innerWidth - menuWidth - viewportPadding);
    }
    if (top + menuHeight > window.innerHeight - viewportPadding) {
      top = Math.max(viewportPadding, summaryRect.top - menuHeight - 4);
    }
    details.style.setProperty('--followup-history-menu-top', `${Math.round(top)}px`);
    details.style.setProperty('--followup-history-menu-left', `${Math.round(left)}px`);
    details.classList.add('is-positioned');
  };
  const positionOpenFollowupHistoryMenus = () => {
    dom.followupHistory?.querySelectorAll('[data-followup-history-menu][open]').forEach(positionFollowupHistoryMenu);
  };
  dom.followupHistory?.addEventListener('toggle', (event) => {
    const details = event.target;
    if (!details?.matches?.('[data-followup-history-menu]')) return;
    const summary = details.querySelector('summary');
    if (!details.open) {
      details.classList.remove('is-positioned');
      summary?.setAttribute('aria-expanded', 'false');
      return;
    }
    dom.followupHistory?.querySelectorAll('[data-followup-history-menu][open]').forEach((other) => {
      if (other !== details) other.open = false;
    });
    summary?.setAttribute('aria-expanded', 'true');
    positionFollowupHistoryMenu(details);
  }, true);
  window.addEventListener('resize', positionOpenFollowupHistoryMenus);
  window.document.addEventListener('scroll', positionOpenFollowupHistoryMenus, true);
  window.document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const openMenu = dom.followupHistory?.querySelector('[data-followup-history-menu][open]');
    if (!openMenu) return;
    event.preventDefault();
    openMenu.open = false;
    const summary = openMenu.querySelector('summary');
    summary?.setAttribute('aria-expanded', 'false');
    summary?.focus();
  });
  syncQuickActionContextRecorderControls();
  syncFollowupRequest();
}
