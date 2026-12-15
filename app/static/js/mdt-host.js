(() => {
  "use strict";

  let coverageModule = null;

  const root = document.getElementById("mdt-host-app");
  if (!root) return;

  const $ = (id) => document.getElementById(id);
  const nodes = {
    status: $("host-status"), meetingList: $("meeting-list"), meetingEmpty: $("meetings-empty"),
    meetingCount: $("meeting-count"),
    prompt: $("select-prompt"), detail: $("meeting-detail"), heading: $("meeting-heading"),
    date: $("detail-date"), state: $("meeting-state"), connection: $("connection-copy"),
    capture: $("capture-state"), connect: $("connect-host"), agenda: $("agenda-list"),
    agendaEmpty: $("agenda-empty"), waiting: $("waiting-list"), waitingEmpty: $("waiting-empty"),
    invite: $("invite-link"), inviteField: $("invite-field"), copyInvite: $("copy-invite"),
    clearInvite: $("clear-invite"), close: $("close-meeting"), createInvite: $("create-invite"),
    refreshWaiting: $("refresh-waiting"), roster: $("roster-list"), rosterEmpty: $("roster-empty"),
    refreshRoster: $("refresh-roster"), rosterMore: $("roster-more"),
    discussionSelection: $("discussion-selection"), noPatient: $("select-no-patient"),
    sourceLabel: $("host-source-label"), sourceState: $("host-source-state"),
    sourceActivity: $("host-source-activity"),
    recordingCoverage: $("recording-coverage-status"),
    sourceDiarization: $("host-source-diarization"),
    captureStart: $("capture-start"), captureResume: $("capture-resume"),
    captureConnect: $("capture-connect"), capturePause: $("capture-pause"),
    captureStop: $("capture-stop"), captureMute: $("capture-mute"),
    captureHelp: $("capture-help"), microphones: $("participant-microphones"),
    microphonesStatus: $("participant-microphones-status"), refreshMicrophones: $("refresh-microphones"),
  };

  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  let transcriptId = root.dataset.transcriptId || "";
  let meetingId = root.dataset.meetingId || "";
  let generation = 0;
  let controllerEpoch = null;
  let heartbeatTimer = null;
  let inviteLocation = "";
  let loadController = null;
  let pageActive = true;
  let detailReady = false;
  let captureState = null;
  let transcriptReview = null;
  let agendaRows = [];
  let selection = null;
  let selectionPending = false;
  let duplicateWarningsById = new Map();
  let rosterItems = [];
  let rosterCursor = null;
  let rosterRequestGeneration = 0;
  let waitingRequestGeneration = 0;
  let waitingItems = [];
  let participantMutationPending = false;
  let hostSource = null;
  let participantMicrophones = [];
  let microphoneListRequest = 0;
  const pendingMicrophoneMutes = new Map();
  const pendingSourceDiarization = new Map();
  let captureClient = null;
  let captureAbort = null;
  let activeCaptureEpoch = null;
  let captureGeneration = 0;
  let captureEpoch = 0;
  let captureActionPending = false;
  let captureConnectPending = false;
  let controllerSyncPending = false;
  let controllerSyncGeneration = 0;
  let captureOperationGeneration = 0;
  let captureActionOwner = null;
  let captureProjectionGeneration = 0;
  let heartbeatProjectionRequest = 0;
  let hostSourceLoaded = false;
  let activityPoller = null;
  let activityPollKey = null;
  let activitySources = new Map();
  const activityStatusNodes = new Map();
  let activityCaptureState = "unknown";
  let activityPollerModule = null;
  let captureFailurePausePromise = null;
  const activeRequests = new Set();
  let hostDrafts = null;
  let hostGeneration = null;
  let noteViewOperation = 0;
  let coverageRequest = null;
  let meetingListRequest = 0;
  let meetingListController = null;
  let deleteTarget = null;
  let deletePending = false;

  function clearRecordingCoverage() {
    coverageRequest?.abort();
    coverageRequest = null;
    nodes.recordingCoverage.replaceChildren();
    nodes.recordingCoverage.textContent = "Recording coverage is not loaded.";
  }

  async function refreshRecordingCoverage(ticket, transcript, meeting) {
    if (!current(ticket, transcript, meeting) || coverageRequest) return;
    const controller = new AbortController();
    coverageRequest = controller;
    try {
      const { data } = await request(`/api/v1/mdt/meetings/${encodeURIComponent(transcript)}/${encodeURIComponent(meeting)}/recording-coverage`, {
        signal: controller.signal, deferTerminal: true,
      });
      if (!current(ticket, transcript, meeting) || coverageRequest !== controller) return;
      coverageModule ||= import("/static/js/mdt-coverage-presentation.js");
      const { renderMdtCoverage } = await coverageModule;
      if (!current(ticket, transcript, meeting) || coverageRequest !== controller) return;
      renderMdtCoverage(nodes.recordingCoverage, data);
    } catch {
      if (current(ticket, transcript, meeting) && coverageRequest === controller) {
        nodes.recordingCoverage.textContent = "Recording coverage is currently unavailable.";
      }
    } finally {
      if (coverageRequest === controller) coverageRequest = null;
    }
  }

  function current(ticket, transcript = transcriptId, meeting = meetingId) {
    return pageActive && ticket === generation && transcript === transcriptId && meeting === meetingId;
  }

  function setStatus(message, tone = "") {
    nodes.status.textContent = message;
    nodes.status.dataset.tone = tone;
  }

  function clearInvitation() {
    inviteLocation = "";
    nodes.invite.value = "";
    nodes.invite.hidden = true;
    nodes.inviteField.hidden = true;
    nodes.copyInvite.hidden = true;
    nodes.clearInvite.hidden = true;
  }

  function stopLocalCapture() {
    const sourceWasConnected = Boolean(captureClient || captureConnectPending);
    const stoppedSourceId = sourceWasConnected ? hostSource?.source_id : null;
    captureGeneration += 1;
    activeCaptureEpoch = null;
    captureConnectPending = false;
    if (captureAbort) captureAbort.abort();
    captureAbort = null;
    if (captureClient) captureClient.stop();
    captureClient = null;
    if (stoppedSourceId) {
      const previous = activitySources.get(stoppedSourceId);
      if (previous) activitySources.set(stoppedSourceId, { ...previous, active: null, status: "unavailable" });
      if (hostSource) nodes.sourceActivity.textContent = `${hostSource.label}: ${hostSource.host_muted ? "Microphone muted" : "Activity unavailable"}`;
      updateActivityStatusNodes();
    }
    syncActivityPolling();
  }

  function activityLabel(row, state = activityCaptureState) {
    if (row?.host_muted || row?.participant_muted) return "Microphone muted";
    if (state !== "recording") return state === "paused" ? "Recording paused" : state === "stopped" ? "Recording stopped" : "Activity unavailable";
    if (!row || row.status !== "fresh" || typeof row.active !== "boolean") return "Activity unavailable";
    return row.active ? "Speech detected" : "Quiet";
  }

  function renderSourceActivity(rows = [], state = activityCaptureState) {
    activitySources = new Map(rows.map((row) => [row.source_id, row]));
    activityCaptureState = state;
    if (hostSource) nodes.sourceActivity.textContent = `${hostSource.label}: ${activityLabel(activitySources.get(hostSource.source_id)
      || { host_muted: hostSource.host_muted }, state)}`;
    else nodes.sourceActivity.textContent = state === "paused" ? "Recording paused." : "Microphone activity unavailable.";
    updateActivityStatusNodes();
  }

  function updateActivityStatusNodes() {
    for (const [sourceId, node] of activityStatusNodes) node.textContent = activityLabel(activitySources.get(sourceId));
  }

  function stopActivityPolling(state = activityCaptureState) {
    activityPollKey = null;
    const old = activityPoller;
    activityPoller = null;
    old?.stop();
    renderSourceActivity([], state);
  }

  async function syncActivityPolling() {
    const eligible = pageActive && document.visibilityState === "visible" && controllerEpoch
      && detailReady && isRoomOpen() && captureState === "recording"
      && !captureActionPending && !controllerSyncPending;
    if (!eligible) {
      stopActivityPolling(captureState || "unknown");
      return;
    }
    const key = `${generation}:${controllerEpoch}:${captureGeneration}:${captureEpoch}`;
    if (key === activityPollKey) return;
    stopActivityPolling(captureState);
    activityPollKey = key;
    const ticket = generation, transcript = transcriptId, meeting = meetingId, epoch = controllerEpoch;
    const localCaptureGeneration = captureGeneration, localCaptureEpoch = captureEpoch;
    activityPollerModule ||= import("/static/js/mdt-activity-channel.js");
    try {
      const { createMdtActivityPoller } = await activityPollerModule;
      if (activityPollKey !== key || !current(ticket, transcript, meeting) || controllerEpoch !== epoch
          || captureGeneration !== localCaptureGeneration || captureEpoch !== localCaptureEpoch) return;
      activityPoller = createMdtActivityPoller({
        expectedCaptureEpoch: localCaptureEpoch,
        path: `/api/v1/mdt/meetings/${encodeURIComponent(transcript)}/${encodeURIComponent(meeting)}/speech-activity`,
        request: (path, options = {}) => request(path, { ...options, headers: {
          ...(options.headers || {}), "X-MDT-Controller-Epoch": String(epoch),
        } }),
        isCurrent: () => activityPollKey === key && current(ticket, transcript, meeting)
          && controllerEpoch === epoch && captureGeneration === localCaptureGeneration
          && captureEpoch === localCaptureEpoch && isRoomOpen() && document.visibilityState === "visible"
          && !captureActionPending && !controllerSyncPending,
        onSources: (rows, projection) => {
          if (activityPollKey === key) renderSourceActivity(rows, projection?.capture_state || captureState);
        },
      });
      activityPoller.start();
    } catch {
      if (activityPollKey === key) renderSourceActivity([], captureState);
    }
  }

  async function setSourceDiarization(source, enabled) {
    const ticket = generation;
    const transcript = transcriptId;
    const meeting = meetingId;
    const epoch = controllerEpoch;
    if (!epoch || !detailReady || !isRoomOpen() || captureState === "recording"
        || captureActionPending || pendingSourceDiarization.has(source.source_id)) return;
    const operation = {};
    pendingSourceDiarization.set(source.source_id, operation);
    microphoneListRequest += 1;
    updateCaptureControls();
    const stillCurrent = () => current(ticket, transcript, meeting) && controllerEpoch === epoch
      && pendingSourceDiarization.get(source.source_id) === operation && isRoomOpen();
    try {
      const { data } = await request(apiSource(source.source_id, "/diarization"), {
        method: "PATCH", headers: { "X-MDT-Controller-Epoch": String(epoch) },
        body: JSON.stringify({ diarization_enabled: enabled }), allowMissingSource: true,
      });
      if (!stillCurrent()) return;
      if (data?.source_id !== source.source_id || data.diarization_enabled !== enabled) {
        throw new Error("The microphone preference was not confirmed.");
      }
      if (hostSource?.source_id === source.source_id) {
        hostSource = { ...hostSource, diarization_enabled: enabled };
      }
      participantMicrophones = participantMicrophones.map((row) => row.source_id === source.source_id
        ? { ...row, diarization_enabled: enabled } : row);
      setStatus(enabled ? "Speaker labels enabled for this microphone." : "Speaker labels disabled for this microphone.", "success");
    } catch (error) {
      if (stillCurrent()) {
        if (error.code === "mdt_host_controller_stale") loseController(error.message);
        else setStatus(error.message || "The speaker-label preference could not be changed.", "error");
      }
    } finally {
      if (pendingSourceDiarization.get(source.source_id) === operation) pendingSourceDiarization.delete(source.source_id);
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) {
        renderParticipantMicrophones();
        updateCaptureControls();
      }
    }
  }

  nodes.sourceDiarization?.addEventListener("change", () => {
    if (hostSource) void setSourceDiarization(hostSource, nodes.sourceDiarization.checked);
  });

  function invalidateCaptureOperation() {
    captureOperationGeneration += 1;
    captureActionOwner = null;
    captureActionPending = false;
    captureConnectPending = false;
  }

  function clearSourceProjection() {
    microphoneListRequest += 1;
    participantMicrophones = [];
    pendingMicrophoneMutes.clear();
    pendingSourceDiarization.clear();
    nodes.microphones.replaceChildren();
    nodes.microphonesStatus.textContent = "Connect host control to see participant microphones.";
    stopLocalCapture();
    captureFailurePausePromise = null;
    hostSource = null;
    hostSourceLoaded = false;
    nodes.sourceLabel.value = "";
    if (nodes.sourceDiarization) nodes.sourceDiarization.checked = false;
    nodes.sourceLabel.disabled = true;
    nodes.sourceState.textContent = "Connect host control to manage the microphone.";
    nodes.captureHelp.textContent = "Recording starts only when you choose Start or Resume.";
    nodes.captureStart.hidden = false;
    nodes.captureResume.hidden = true;
    nodes.captureConnect.hidden = true;
    nodes.capturePause.hidden = true;
    nodes.captureStop.hidden = true;
    nodes.captureMute.hidden = true;
    updateCaptureControls();
  }

  function clearSensitiveProjection() {
    noteViewOperation += 1;
    hostDrafts?.close();
    hostGeneration?.close();
    clearTranscriptReview();
    invalidateParticipantViews();
    participantMutationPending = false;
    clearAgendaEditor();
    selection = null;
    selectionPending = false;
    renderSelection();
    nodes.waiting.replaceChildren();
    waitingItems = [];
    nodes.waitingEmpty.hidden = false;
    nodes.waitingEmpty.textContent = "Connect to host control to check for requests.";
    clearRoster();
    clearInvitation();
    clearSourceProjection();
  }

  function clearRoster(message = "Connect to host control to load participants.") {
    rosterItems = [];
    rosterCursor = null;
    nodes.roster.replaceChildren();
    nodes.rosterEmpty.hidden = false;
    nodes.rosterEmpty.textContent = message;
    nodes.rosterMore.hidden = true;
    nodes.refreshRoster.disabled = true;
  }

  function invalidateParticipantViews() {
    rosterRequestGeneration += 1;
    waitingRequestGeneration += 1;
  }

  function beginParticipantMutation() {
    if (participantMutationPending) return false;
    participantMutationPending = true;
    invalidateParticipantViews();
    nodes.refreshWaiting.disabled = true;
    nodes.refreshRoster.disabled = true;
    nodes.rosterMore.disabled = true;
    nodes.waiting.querySelectorAll("button").forEach((button) => { button.disabled = true; });
    return true;
  }

  async function reconcileParticipantViews(ticket, transcript, meeting, epoch) {
    const [waitingFresh] = await Promise.all([
      refreshWaiting({ allowMutation: true }),
      refreshRoster({ append: false, allowMutation: true }),
    ]);
    if (waitingFresh && current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
      participantMutationPending = false;
      updateControllerControls();
      renderWaiting(waitingItems, ticket, transcript, meeting);
    } else if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
      // The old waiting projection is no longer trustworthy after a mutation.
      waitingItems = [];
      nodes.waiting.replaceChildren();
      nodes.waitingEmpty.hidden = false;
      nodes.waitingEmpty.textContent = "Requests could not be refreshed. Refresh requests to try again.";
      participantMutationPending = false;
      updateControllerControls();
    }
  }

  function clearAgendaEditor() {
    $("add-patient").dataset.pending = "false";
    clearPatientEntryFields();
    nodes.agenda.replaceChildren();
    nodes.agendaEmpty.hidden = true;
    agendaRows = [];
    duplicateWarningsById.clear();
  }

  function clearPatientEntryFields() {
    for (const id of ["patient-name", "hospital-id", "nhs-number", "patient-dob"]) $(id).value = "";
    for (const id of ["patient-name", "hospital-id", "nhs-number", "patient-dob", "add-patient"]) $(id).disabled = true;
  }

  function freezeAgendaEditor() {
    clearPatientEntryFields();
    for (const item of nodes.agenda.querySelectorAll(".agenda-entry")) {
      const entry = agendaRows.find((row) => String(row.id) === item.dataset.patientId);
      if (entry) item.replaceWith(agendaRow(entry, generation, transcriptId, meetingId));
    }
    nodes.agenda.querySelectorAll(".agenda-entry .text-button").forEach((button) => { button.disabled = true; });
  }

  function clearAllSensitiveUi(message = "", { preservePath = false } = {}) {
    document.dispatchEvent(new CustomEvent("openscribe:recording-stopped", { detail: { source: "mdt-host" } }));
    clearHostState();
    nodes.meetingList.replaceChildren();
    nodes.meetingEmpty.hidden = false;
    nodes.meetingEmpty.textContent = "Meetings are not currently available.";
    nodes.meetingCount.textContent = "0 meetings";
    for (const id of ["patient-name", "hospital-id", "nhs-number", "patient-dob", "meeting-name", "meeting-date"]) $(id).value = "";
    if ($("create-meeting-panel").open) $("create-meeting-panel").close();
    if ($("delete-meeting-panel").open) $("delete-meeting-panel").close();
    $("create-toggle").setAttribute("aria-expanded", "false");
    nodes.prompt.hidden = false;
    nodes.detail.hidden = true;
    transcriptId = "";
    meetingId = "";
    root.dataset.transcriptId = "";
    root.dataset.meetingId = "";
    if (!preservePath && window.location.pathname.startsWith("/mdt/")) history.replaceState(null, "", "/mdt");
    if (message) setStatus(message, "error");
  }

  function invalidatePage() {
    pageActive = false;
    generation += 1;
    if (loadController) loadController.abort();
    abortActiveRequests();
    setController(null);
    clearAllSensitiveUi("", { preservePath: true });
  }

  function abortActiveRequests() {
    for (const requestController of activeRequests) requestController.abort();
    activeRequests.clear();
  }

  function restoreIdsFromPath() {
    const match = window.location.pathname.match(/^\/mdt\/([0-9a-f-]{36})\/([0-9a-f-]{36})$/i);
    transcriptId = match && uuidPattern.test(match[1]) ? match[1] : "";
    meetingId = match && uuidPattern.test(match[2]) ? match[2] : "";
    root.dataset.transcriptId = transcriptId;
    root.dataset.meetingId = meetingId;
  }

  function terminalResponse(status) {
    if ([401, 403, 404].includes(status)) {
      generation += 1;
      if (loadController) loadController.abort();
      abortActiveRequests();
      setController(null);
      clearAllSensitiveUi("This session or meeting is no longer available. Sign in again, then refresh meetings.");
    }
  }

  function setController(epoch) {
    const changed = controllerEpoch !== epoch;
    if (changed) {
      clearTranscriptReview();
      invalidateCaptureOperation();
      captureProjectionGeneration += 1;
      stopLocalCapture();
      hostSource = null;
      hostSourceLoaded = false;
      nodes.sourceLabel.value = "";
      if (epoch !== null) {
        clearInvitation();
        nodes.waiting.replaceChildren();
        waitingItems = [];
        nodes.waitingEmpty.hidden = false;
        nodes.waitingEmpty.textContent = "Refresh requests after host control connects.";
      }
    }
    controllerEpoch = epoch;
    if (epoch === null) {
      controllerSyncGeneration += 1;
      controllerSyncPending = false;
    }
    const connected = Number.isSafeInteger(epoch) && epoch > 0;
    nodes.connect.textContent = connected ? "Host control connected" : "Open host control";
    nodes.connection.textContent = connected
      ? "This page holds the active host controller. Keep it open to manage room access."
      : "Connect to manage room access. Another host tab can take control and disconnect this one.";
    updateControllerControls();
    if (!connected) {
      stopLocalCapture();
      hostSource = null;
      hostSourceLoaded = false;
      nodes.sourceLabel.value = "";
      nodes.sourceLabel.disabled = true;
      clearInvitation();
      clearRoster();
    }
    void syncActivityPolling();
    if (heartbeatTimer !== null) window.clearInterval(heartbeatTimer);
    heartbeatTimer = null;
    if (connected) heartbeatTimer = window.setInterval(() => void heartbeat(), 15000);
    updateCaptureControls();
  }

  function isRoomOpen() {
    return nodes.state.dataset.open === "true";
  }

  function updateControllerControls() {
    const ready = detailReady && isRoomOpen();
    const connected = Number.isSafeInteger(controllerEpoch) && controllerEpoch > 0;
    nodes.createInvite.disabled = !connected || !ready;
    nodes.refreshWaiting.disabled = !connected || !ready || participantMutationPending;
    nodes.refreshRoster.disabled = !connected || !ready || participantMutationPending;
    nodes.rosterMore.disabled = !connected || !ready || participantMutationPending || !rosterCursor;
    nodes.close.disabled = !connected || !ready;
    renderSelection();
    nodes.sourceLabel.disabled = !connected || !ready || Boolean(hostSource);
    updateCaptureControls();
  }

  function updateRoomState(meeting) {
    const open = meeting.status === "open";
    nodes.state.dataset.open = open ? "true" : "false";
    nodes.state.textContent = open ? "Open" : "Closed";
    nodes.state.classList.toggle("is-closed", !open);
    updateControllerControls();
    void syncActivityPolling();
    $("add-patient").disabled = !detailReady || !open;
    if (!open) {
      setController(null);
      clearInvitation();
      $("discussion-patient-name").textContent = "Meeting closed";
      $("discussion-patient-meta").textContent = "Guest access has ended.";
      $("discussion-position").textContent = "";
      nodes.connection.textContent = meeting.closed_at
        ? `Closed ${new Date(meeting.closed_at).toLocaleString()}. Guest access has ended.`
        : "This meeting is closed. Guest access has ended.";
    }
  }

  async function request(path, {
    allowMissingResult = false, allowMissingDraft = false, allowMissingSource = false,
    deferTerminal = false, agendaWrite = false, captureWrite = false, ...options
  } = {}) {
    const requestGeneration = generation;
    const requestTranscript = transcriptId;
    const requestMeeting = meetingId;
    const requestController = new AbortController();
    const externalSignal = options.signal;
    const abortFromCaller = () => requestController.abort();
    if (externalSignal) {
      if (externalSignal.aborted) requestController.abort();
      else externalSignal.addEventListener("abort", abortFromCaller, { once: true });
    }
    activeRequests.add(requestController);
    const headers = new Headers(options.headers || {});
    headers.set("Accept", "application/json");
    if (options.body !== undefined && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
    try {
      const response = await fetch(path, {
        ...options,
        headers,
        signal: requestController.signal,
        cache: "no-store",
        credentials: "same-origin",
        redirect: "error",
      });
      if (response.status === 204) return { response, data: null };
      let data = null;
      try { data = await response.json(); } catch { /* response details are never rendered */ }
      if (!response.ok) {
        const missingResult = allowMissingResult && response.status === 404 && data?.error?.code === "mdt_result_unavailable";
        const missingDraft = allowMissingDraft && response.status === 404
          && ["mdt_draft_unavailable", "mdt_patient_not_found", "mdt_patient_entry_not_found",
            "mdt_template_unavailable"].includes(data?.error?.code);
        const missingSource = allowMissingSource && response.status === 404 && data?.error?.code === "mdt_source_not_found";
        if (!deferTerminal && !missingResult && !missingDraft && !missingSource
            && current(requestGeneration, requestTranscript, requestMeeting)) terminalResponse(response.status);
        const error = new Error(response.status === 409
          ? "The room changed or this host tab is out of date. Reconnect host control and try again."
          : response.status === 429
            ? "Too many requests. Wait a moment and try again."
            : response.status >= 500
              ? "The service is temporarily unavailable. Try again shortly."
              : "This action could not be completed. Check the meeting state and try again.");
        error.status = response.status;
        error.code = data?.error?.code;
        if (agendaWrite) applyAgendaWriteFeedback(error, data?.error?.message);
        if (captureWrite) applyCaptureSetupFeedback(error, data?.error?.message);
        if (data?.error?.details && typeof data.error.details === "object" && !Array.isArray(data.error.details)) {
          error.details = data.error.details;
        }
        throw error;
      }
      return { response, data };
    } finally {
      activeRequests.delete(requestController);
      if (externalSignal) externalSignal.removeEventListener("abort", abortFromCaller);
    }
  }

  function applyAgendaWriteFeedback(error, serverMessage) {
    if (error.status === 409 && error.code === "mdt_patient_scope_conflict") {
      error.message = "Pause recording or select No patient before changing the agenda.";
      return;
    }
    if (error.status !== 422 || error.code !== "validation_error") return;
    // Match only known validation reasons. Display fixed copy without echoing patient input.
    switch (serverMessage) {
      case "NHS number must contain ten digits":
        error.message = "Enter a 10-digit NHS number or leave the field blank.";
        error.field = "nhs_number";
        break;
      case "NHS number check digit is invalid":
        error.message = "Check the NHS number. The check digit is invalid.";
        error.field = "nhs_number";
        break;
      default:
        error.message = "Check the patient details and try again. Only the name is required.";
    }
  }

  function applyCaptureSetupFeedback(error, serverMessage) {
    if (error.status === 422 && error.code === "business_rule_violation"
        && serverMessage === "No active STT selection for team and purpose") {
      error.message = "No speech-to-text provider is selected for this team. Configure one before recording.";
    } else if (error.status === 409 && error.code === "stt_config_secret_missing") {
      error.message = "The speech-to-text provider is missing its saved credential. Ask an administrator to update it.";
    } else if (error.status === 409 && error.code === "mdt_diarization_unavailable") {
      error.message = "The selected speech-to-text provider does not support speaker labels. Turn off speaker labels or select a compatible provider.";
    } else {
      return;
    }
    error.captureSetup = true;
  }

  function apiMeeting(transcript, suffix = "") {
    return `/api/v1/mdt/meetings/${encodeURIComponent(transcript)}${suffix}`;
  }

  function apiControl(suffix = "") {
    return `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}/host-control${suffix}`;
  }

  function apiCapture(suffix = "") {
    return `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}/capture${suffix}`;
  }

  function apiSources() {
    return `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}/sources`;
  }

  function apiSource(sourceId, suffix = "") {
    return `${apiSources()}/${encodeURIComponent(sourceId)}${suffix}`;
  }

  function selectionPath(transcript, meeting) {
    return apiMeeting(transcript, `/${encodeURIComponent(meeting)}/selection`);
  }

  function epochHeaders() {
    return controllerEpoch ? { "X-MDT-Controller-Epoch": String(controllerEpoch) } : {};
  }

  function addText(parent, tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    node.textContent = value == null ? "" : String(value);
    parent.append(node);
    return node;
  }

  function renderMeetings(items) {
    nodes.meetingList.replaceChildren();
    const rows = Array.isArray(items) ? [...items] : [];
    rows.sort((a, b) => String(b.meeting_date).localeCompare(String(a.meeting_date)));
    for (const meeting of rows) {
      if (!uuidPattern.test(String(meeting.transcript_id)) || !uuidPattern.test(String(meeting.meeting_id))) continue;
      const item = document.createElement("tr");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "meeting-choice";
      button.dataset.transcriptId = String(meeting.transcript_id);
      button.dataset.meetingId = String(meeting.meeting_id);
      button.setAttribute("aria-current", meeting.transcript_id === transcriptId && meeting.meeting_id === meetingId ? "page" : "false");
      addText(button, "span", "meeting-choice-name", meeting.name);
      button.addEventListener("click", () => void selectMeeting(meeting.transcript_id, meeting.meeting_id));
      const nameCell = document.createElement("td");
      const dateCell = document.createElement("td");
      const deletionDateCell = document.createElement("td");
      const statusCell = document.createElement("td");
      const actionsCell = document.createElement("td");
      nameCell.setAttribute("headers", "meeting-column");
      dateCell.setAttribute("headers", "date-column");
      deletionDateCell.setAttribute("headers", "deletion-date-column");
      statusCell.setAttribute("headers", "status-column");
      actionsCell.setAttribute("headers", "actions-column");
      const status = addText(statusCell, "span", "meeting-status", meeting.status === "open" ? "Open" : "Closed");
      status.dataset.status = meeting.status === "open" ? "open" : "closed";
      nameCell.append(button);
      const dateValue = String(meeting.meeting_date);
      const date = addText(dateCell, "time", "meeting-date-cell", dateValue ? new Date(`${dateValue}T12:00:00`).toLocaleDateString("en-GB") : "");
      date.dateTime = dateValue;
      const expiryValue = meeting.retention_expires_at;
      const expiry = document.createElement("time");
      expiry.className = "meeting-deletion-date";
      if (typeof expiryValue === "string" && Number.isFinite(Date.parse(expiryValue))) {
        const expiryDate = new Date(expiryValue);
        expiry.dateTime = expiryValue;
        expiry.textContent = expiryDate.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
        expiry.title = expiryDate.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
      } else {
        expiry.textContent = "Unavailable";
        expiry.setAttribute("aria-label", "Deletion date unavailable");
      }
      deletionDateCell.append(expiry);
      const deleteButton = document.createElement("button");
      deleteButton.type = "button";
      deleteButton.className = "meeting-delete-button";
      const deleteLabel = `Delete ${String(meeting.name || "meeting")}`;
      deleteButton.setAttribute("aria-label", deleteLabel);
      deleteButton.title = deleteLabel;
      const bin = document.createElement("i");
      bin.setAttribute("data-lucide", "trash-2");
      bin.setAttribute("aria-hidden", "true");
      deleteButton.append(bin);
      deleteButton.addEventListener("click", () => openDeleteDialog({
        transcriptId: String(meeting.transcript_id), meetingId: String(meeting.meeting_id), name: String(meeting.name || "meeting"),
      }));
      actionsCell.append(deleteButton);
      item.append(nameCell, dateCell, statusCell, deletionDateCell, actionsCell);
      item.className = "meeting-row";
      nodes.meetingList.append(item);
    }
    window.lucide?.createIcons({ root: nodes.meetingList });
    const visibleCount = nodes.meetingList.children.length;
    nodes.meetingCount.textContent = `${visibleCount} ${visibleCount === 1 ? "meeting" : "meetings"}`;
    nodes.meetingEmpty.hidden = visibleCount !== 0;
    nodes.meetingEmpty.textContent = "No MDT meetings yet. Create one to prepare an agenda.";
    nodes.meetingList.hidden = visibleCount === 0;
  }

  async function loadMeetings() {
    meetingListController?.abort();
    const controller = new AbortController();
    meetingListController = controller;
    const listRequest = ++meetingListRequest;
    const ticket = generation;
    try {
      const { data } = await request("/api/v1/mdt/meetings", { signal: controller.signal });
      if (listRequest !== meetingListRequest || !current(ticket, transcriptId, meetingId)) return;
      renderMeetings(data?.items);
      $("refresh-meetings").disabled = false;
    } catch {
      if (listRequest === meetingListRequest && current(ticket, transcriptId, meetingId)) {
        nodes.meetingCount.textContent = "Meetings unavailable";
        nodes.meetingEmpty.textContent = "Meetings are not currently available.";
        nodes.meetingEmpty.hidden = false;
        nodes.meetingList.hidden = true;
        setStatus("Meetings could not be loaded. Refresh to try again.", "error");
      }
    } finally {
      if (meetingListController === controller) meetingListController = null;
    }
  }

  function clearDeleteDialog() {
    deleteTarget = null;
    deletePending = false;
    $("delete-meeting-name").textContent = "";
    $("delete-meeting-error").textContent = "";
    $("delete-meeting-error").hidden = true;
    $("confirm-delete-meeting").disabled = false;
    $("cancel-delete-meeting").disabled = false;
  }

  function openDeleteDialog(target) {
    clearDeleteDialog();
    deleteTarget = target;
    $("delete-meeting-name").textContent = target.name;
    $("delete-meeting-panel").showModal();
    $("cancel-delete-meeting").focus();
  }

  function removeMeetingRow(target) {
    nodes.meetingList.querySelectorAll(".meeting-row").forEach((row) => {
      const choice = row.querySelector(".meeting-choice");
      if (choice?.dataset.transcriptId === target.transcriptId && choice.dataset.meetingId === target.meetingId) row.remove();
    });
    const count = nodes.meetingList.children.length;
    nodes.meetingCount.textContent = `${count} ${count === 1 ? "meeting" : "meetings"}`;
    nodes.meetingEmpty.hidden = count !== 0;
    nodes.meetingList.hidden = count === 0;
  }

  function clearDeletedMeetingDetail(target) {
    if (transcriptId !== target.transcriptId || meetingId !== target.meetingId) return;
    generation += 1;
    loadController?.abort();
    clearSensitiveProjection();
    root.classList.remove("is-room-open");
    transcriptId = "";
    meetingId = "";
    root.dataset.transcriptId = "";
    root.dataset.meetingId = "";
    history.replaceState(null, "", "/mdt");
    nodes.detail.hidden = true;
    nodes.prompt.hidden = false;
  }

  async function deleteMeeting() {
    if (deletePending || !deleteTarget) return;
    deletePending = true;
    const target = deleteTarget;
    $("confirm-delete-meeting").disabled = true;
    $("cancel-delete-meeting").disabled = true;
    try {
      await request(`/api/v1/mdt/meetings/${encodeURIComponent(target.transcriptId)}/${encodeURIComponent(target.meetingId)}`, { method: "DELETE", deferTerminal: true });
      if (deleteTarget !== target) return;
      meetingListRequest += 1;
      meetingListController?.abort();
      removeMeetingRow(target);
      clearDeletedMeetingDetail(target);
      $("delete-meeting-panel").close();
      $("create-toggle").focus();
      setStatus("Meeting deleted.", "success");
      void loadMeetings();
    } catch (error) {
      if (deleteTarget === target) {
        if (error.status === 401 || error.status === 403) {
          terminalResponse(error.status);
          return;
        }
        if (error.status === 404) {
          meetingListRequest += 1;
          meetingListController?.abort();
          removeMeetingRow(target);
          clearDeletedMeetingDetail(target);
          $("delete-meeting-panel").close();
          $("create-toggle").focus();
          setStatus("This meeting is no longer available.", "error");
          void loadMeetings();
          return;
        }
        const errorNode = $("delete-meeting-error");
        errorNode.textContent = error.message || "The meeting could not be deleted. Try again.";
        errorNode.hidden = false;
        deletePending = false;
        $("confirm-delete-meeting").disabled = false;
        $("cancel-delete-meeting").disabled = false;
      }
    }
  }

  $("cancel-delete-meeting").addEventListener("click", () => $("delete-meeting-panel").close());
  $("delete-meeting-panel").addEventListener("cancel", (event) => {
    if (deletePending) event.preventDefault();
  });
  $("delete-meeting-panel").addEventListener("close", clearDeleteDialog);
  $("delete-meeting-form").addEventListener("submit", (event) => {
    event.preventDefault();
    void deleteMeeting();
  });

  function clearHostState() {
    clearRecordingCoverage();
    root.classList.remove("is-room-open");
    clearTranscriptReview();
    captureState = null;
    captureEpoch = 0;
    captureActionPending = false;
    captureConnectPending = false;
    controllerSyncPending = false;
    clearSourceProjection();
    invalidateParticipantViews();
    participantMutationPending = false;
    detailReady = false;
    selection = null;
    selectionPending = false;
    setController(null);
    clearAgendaEditor();
    nodes.waiting.replaceChildren();
    waitingItems = [];
    nodes.waitingEmpty.hidden = false;
    nodes.waitingEmpty.textContent = "Connect to host control to check for requests.";
    nodes.detail.hidden = true;
    nodes.prompt.hidden = false;
    nodes.heading.textContent = "";
    nodes.date.textContent = "";
    nodes.capture.textContent = "";
    nodes.state.textContent = "";
    nodes.state.dataset.open = "false";
    nodes.connection.textContent = "Connect to manage room access.";
    nodes.connect.disabled = true;
    nodes.refreshWaiting.disabled = true;
    nodes.createInvite.disabled = true;
    nodes.close.disabled = true;
  }

  async function loadRoomProjection(ticket, transcript, meetingKey, signal) {
    const [meetingResult, agendaResult, selectionResult] = await Promise.all([
      request(apiMeeting(transcript), signal ? { signal } : {}),
      request(apiMeeting(transcript, "/patients"), signal ? { signal } : {}),
      request(selectionPath(transcript, meetingKey), signal ? { signal } : {}),
    ]);
    if (!current(ticket, transcript, meetingKey)) return false;
    if (meetingResult.data.transcript_id !== transcript || meetingResult.data.meeting_id !== meetingKey) {
      throw new Error("Meeting was not found.");
    }
    nodes.heading.textContent = meetingResult.data.name;
    nodes.date.textContent = meetingResult.data.meeting_date;
    updateRoomState(meetingResult.data);
    if (!controllerEpoch) {
      captureState = null;
      nodes.capture.textContent = "Connect to see capture status.";
    }
    detailReady = true;
    updateSelectionProjection(selectionResult.data, meetingKey);
    setHostTab("agenda");
    renderAgenda(agendaResult.data?.items || [], ticket, transcript, meetingKey);
    nodes.detail.hidden = false;
    root.classList.add("is-room-open");
    mountTranscriptReview(transcript, meetingKey);
    for (const id of ["patient-name", "hospital-id", "nhs-number", "patient-dob", "add-patient"]) $(id).disabled = !isRoomOpen();
    updateControllerControls();
    nodes.connect.disabled = !isRoomOpen();
    updateCaptureControls();
    void refreshRecordingCoverage(ticket, transcript, meetingKey);
    return true;
  }

  async function selectMeeting(nextTranscriptId, nextMeetingId, { updateUrl = true } = {}) {
    if (!uuidPattern.test(String(nextTranscriptId)) || !uuidPattern.test(String(nextMeetingId))) return;
    generation += 1;
    const ticket = generation;
    abortActiveRequests();
    if (loadController) loadController.abort();
    loadController = new AbortController();
    transcriptId = String(nextTranscriptId);
    meetingId = String(nextMeetingId);
    root.dataset.transcriptId = transcriptId;
    root.dataset.meetingId = meetingId;
    if (updateUrl) history.replaceState(null, "", `/mdt/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}`);
    clearHostState();
    nodes.prompt.hidden = true;
    renderMeetingsCurrent();
    setStatus("Loading meeting and agenda…");
    const transcript = transcriptId;
    const meetingKey = meetingId;
    try {
      await loadRoomProjection(ticket, transcript, meetingKey, loadController.signal);
      if (!current(ticket, transcript, meetingKey)) return;
      setStatus("");
    } catch (error) {
      if (!current(ticket, transcript, meetingKey)) return;
      clearSensitiveProjection();
      setStatus(error.message || "Meeting could not be loaded.", "error");
    }
    renderMeetingsCurrent();
  }

  function renderMeetingsCurrent() {
    nodes.meetingList.querySelectorAll(".meeting-choice").forEach((button) => {
      const active = button.dataset.transcriptId === transcriptId && button.dataset.meetingId === meetingId;
      button.setAttribute("aria-current", active ? "page" : "false");
    });
  }

  function patientActionAvailable(patientId, { requireController = false, write = false } = {}) {
    if (!detailReady || selectionPending || captureActionPending || controllerSyncPending) return false;
    if (!isRoomOpen()) return !write;
    if (requireController && !controllerEpoch) return false;
    if (controllerEpoch && !["idle", "recording", "paused", "stopped"].includes(captureState)) return false;
    return captureState !== "recording" || (selection?.selection_known
      && (selection.selected_patient_id === null || selection.selected_patient_id === patientId));
  }

  function updatePatientActions() {
    hostDrafts?.update();
    hostGeneration?.update();
    const canAdd = patientActionAvailable(null, { write: true });
    for (const id of ["patient-name", "hospital-id", "nhs-number", "patient-dob"]) $(id).disabled = !canAdd;
    $("add-patient").disabled = !canAdd || $("add-patient").dataset.pending === "true";
    $("mdt-default-template").disabled = !patientActionAvailable(null, { requireController: true, write: true });
    for (const row of nodes.agenda.querySelectorAll("[data-patient-id]")) {
      const target = row.dataset.patientId;
      const canWrite = patientActionAvailable(target, { write: true });
      for (const control of row.querySelectorAll("[data-edit-agenda], [data-save-agenda], .edit-fields input")) {
        control.disabled = !canWrite || control.dataset.pending === "true";
      }
      const drafts = row.querySelector("[data-open-drafts]");
      if (drafts) drafts.disabled = !patientActionAvailable(target);
    }
    const next = $("next-patient");
    const switchPatient = $("switch-patient");
    const selectedIndex = agendaRows.findIndex((row) => String(row.id) === selection?.selected_patient_id);
    const nextIndex = selectedIndex < 0 && selection?.selected_patient_id === null ? 0 : selectedIndex + 1;
    if (next) next.disabled = !canChooseDiscussion() || nextIndex < 0 || nextIndex >= agendaRows.length;
    if (switchPatient) switchPatient.disabled = !canChooseDiscussion() || agendaRows.length === 0;
  }

  function renderNotesWorklist() {
    const list = $("notes-patient-list");
    if (!list) return;
    list.replaceChildren();
    for (const entry of agendaRows) {
      const item = document.createElement("li");
      item.className = "agenda-entry";
      item.dataset.patientId = String(entry.id);
      const body = document.createElement("div");
      body.className = "agenda-entry-body";
      addText(body, "span", "patient-name", entry.patient_name);
      const identifiers = [];
      if (entry.hospital_id) identifiers.push(`Hospital ID: ${entry.hospital_id}`);
      if (entry.date_of_birth) identifiers.push(`Date of birth: ${entry.date_of_birth}`);
      if (identifiers.length) addText(body, "p", "patient-identifiers", identifiers.join(" · "));
      const actions = document.createElement("div");
      actions.className = "row-actions";
      const view = document.createElement("button");
      view.type = "button";
      view.className = "button button-secondary button-small";
      view.textContent = "View drafts";
      view.setAttribute("aria-label", `View drafts for ${entry.patient_name}`);
      view.disabled = !patientActionAvailable(String(entry.id));
      view.addEventListener("click", () => void openNotePanels(entry, generation, transcriptId, meetingId));
      const discuss = document.createElement("button");
      discuss.type = "button";
      discuss.className = "text-button";
      discuss.textContent = "Discuss";
      discuss.setAttribute("aria-label", `Discuss ${entry.patient_name}`);
      discuss.disabled = !canChooseDiscussion() || selection?.selected_patient_id === String(entry.id);
      discuss.addEventListener("click", () => void chooseDiscussion(String(entry.id)));
      actions.append(view, discuss);
      item.append(body, actions);
      list.append(item);
    }
  }

  function setHostTab(name, focus = false) {
    if (!["agenda", "notes", "transcript", "people"].includes(name)) return;
    for (const tab of document.querySelectorAll("[data-host-tab]")) {
      const active = tab.dataset.hostTab === name;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
      if (active && focus) tab.focus();
    }
    for (const panel of document.querySelectorAll(".host-tab-panel")) panel.hidden = panel.id !== `host-panel-${name}`;
  }

  function confirmDiscardDraft() {
    return !hostDrafts?.hasUnsavedChanges() || window.confirm("Discard unsaved draft edits?");
  }

  async function openNotePanels(entry, ticket, transcript, meeting) {
    const target = entry?.id ?? null;
    if (!confirmDiscardDraft()) return;
    const scope = { ticket, transcript, meeting, controllerEpoch };
    const requestOrder = ++noteViewOperation;
    function currentNotes(context, patientId) {
      return current(context.ticket, context.transcript, context.meeting)
        && context.controllerEpoch === controllerEpoch && patientActionAvailable(patientId ?? null);
    }
    if (!entry && !controllerEpoch) return;
    if (!currentNotes(scope, target)) return;
    try {
      if (!hostDrafts || !hostGeneration) {
        const [draftModule, generationModule] = await Promise.all([
          import("/static/js/mdt-host-drafts.js"), import("/static/js/mdt-host-generation.js"),
        ]);
        if (requestOrder !== noteViewOperation || !currentNotes(scope, target)) return;
        hostDrafts = draftModule.createMdtHostDraftReview({
          panel: $("mdt-host-drafts"), request, isCurrent: currentNotes,
          canEdit: (context, patientId) => currentNotes(context, patientId)
            && patientActionAvailable(patientId, { requireController: true, write: true }),
          onControllerLost: () => loseController("Host control was lost. Reconnect to edit this draft."),
        });
        hostGeneration = generationModule.createMdtHostGeneration({
          panel: $("mdt-host-generation"), request,
          isCurrent: (context, patientId) => isRoomOpen() && currentNotes(context, patientId),
          canWrite: (context, patientId) => currentNotes(context, patientId)
            && patientActionAvailable(patientId, { requireController: true, write: true }),
          canGenerateAll: (context) => currentNotes(context, null)
            && patientActionAvailable(null, { requireController: true, write: true })
            && ["paused", "stopped", "recording"].includes(captureState),
          onReady: () => void hostDrafts.refresh(),
        });
      }
      if (requestOrder !== noteViewOperation || !currentNotes(scope, target)) return;
      if (entry) hostDrafts.open(entry, scope);
      else hostDrafts.close();
      if (isRoomOpen() && controllerEpoch) hostGeneration.open(entry, scope);
      else hostGeneration.close();
      setHostTab("notes");
    } catch {
      if (requestOrder === noteViewOperation && currentNotes(scope, target)) {
        setStatus("Draft controls could not be opened.", "error");
      }
    }
  }

  function agendaRow(entry, ticket, transcript, meeting) {
    const item = document.createElement("li");
    item.className = "agenda-entry";
    item.dataset.patientId = String(entry.id);
    const body = document.createElement("div");
    body.className = "agenda-entry-body";
    addText(body, "span", "patient-name", entry.patient_name);
    const identifiers = [];
    if (entry.hospital_id) identifiers.push(`Hospital ID: ${entry.hospital_id}`);
    if (entry.nhs_number) identifiers.push(`NHS number: ${entry.nhs_number}`);
    if (entry.date_of_birth) identifiers.push(`Date of birth: ${entry.date_of_birth}`);
    if (identifiers.length) addText(body, "p", "patient-identifiers", identifiers.join(" · "));
    if (Array.isArray(entry.duplicate_warnings) && entry.duplicate_warnings.length) {
      addText(body, "p", "duplicate-warning", "Possible identifier match. Check this entry against the agenda.");
    }
    const note = document.createElement("div");
    note.className = "agenda-note-action";
    const drafts = document.createElement("button");
    drafts.type = "button";
    drafts.className = "text-button";
    drafts.textContent = "View drafts";
    drafts.dataset.openDrafts = "";
    drafts.setAttribute("aria-label", `View drafts for ${entry.patient_name}`);
    drafts.addEventListener("click", () => void openNotePanels(entry, ticket, transcript, meeting));
    note.append(drafts);
    const actions = document.createElement("div");
    actions.className = "row-actions agenda-discussion-action";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "text-button";
    edit.textContent = "Edit";
    edit.dataset.editAgenda = "";
    edit.setAttribute("aria-label", `Edit ${entry.patient_name}`);
    edit.disabled = !detailReady || !isRoomOpen();
    edit.addEventListener("click", () => editAgendaEntry(item, entry, ticket, transcript, meeting));
    const discuss = document.createElement("button");
    discuss.type = "button";
    discuss.className = "text-button";
    discuss.dataset.discuss = "";
    discuss.addEventListener("click", () => {
      if (current(ticket, transcript, meeting)) void chooseDiscussion(String(entry.id));
    });
    actions.append(discuss, edit);
    updateDiscussButton(discuss, entry);
    item.append(body, note, actions);
    return item;
  }

  function renderAgenda(entries, ticket, transcript, meeting) {
    nodes.agenda.replaceChildren();
    const rows = Array.isArray(entries) ? [...entries].sort((a, b) => Number(a.position) - Number(b.position)) : [];
    agendaRows = rows.map((entry) => {
      const warnings = duplicateWarningsById.get(String(entry.id));
      return warnings ? { ...entry, duplicate_warnings: warnings } : entry;
    });
    nodes.agendaEmpty.hidden = rows.length !== 0;
    for (const entry of agendaRows) nodes.agenda.append(agendaRow(entry, ticket, transcript, meeting));
    renderNotesWorklist();
    renderSelection();
  }

  function canChooseDiscussion() {
    return detailReady && isRoomOpen() && controllerEpoch && selection
      && !selectionPending && !controllerSyncPending && !captureActionPending;
  }

  function updateDiscussButton(button, patient) {
    const selected = selection?.selection_known && selection.selected_patient_id === String(patient.id);
    button.textContent = selected ? "Selected" : "Discuss";
    button.setAttribute("aria-label", selected ? `Selected for discussion: ${patient.patient_name}` : `Discuss ${patient.patient_name}`);
    button.setAttribute("aria-pressed", String(Boolean(selected)));
    button.disabled = !canChooseDiscussion() || Boolean(selected);
  }

  function renderSelection() {
    const patient = agendaRows.find((entry) => String(entry.id) === selection?.selected_patient_id);
    const noPatient = Boolean(selection?.selection_known && selection.selected_patient_id === null);
    if (patient) nodes.discussionSelection.textContent = `Discussion selection: ${patient.patient_name}`;
    else if (noPatient) nodes.discussionSelection.textContent = "Discussion selection: No patient selected";
    else nodes.discussionSelection.textContent = selection ? "Choose a patient to discuss" : "Discussion selection unavailable";
    const bannerName = $("discussion-patient-name");
    const bannerMeta = $("discussion-patient-meta");
    const bannerPosition = $("discussion-position");
    if (bannerName && bannerMeta && bannerPosition) {
      if (patient) {
        bannerName.textContent = patient.patient_name;
        const details = [];
        if (patient.hospital_id) details.push(`Hospital ID: ${patient.hospital_id}`);
        if (patient.date_of_birth) details.push(`Date of birth: ${patient.date_of_birth}`);
        bannerMeta.textContent = details.join(" · ");
        const position = agendaRows.findIndex((row) => String(row.id) === String(patient.id));
        bannerPosition.textContent = `Agenda ${position + 1} of ${agendaRows.length}`;
      } else {
        bannerName.textContent = noPatient ? "General discussion" : "Discussion selection unavailable";
        bannerMeta.textContent = "No patient is selected for new speech.";
        bannerPosition.textContent = "";
      }
    }
    nodes.noPatient.disabled = !canChooseDiscussion() || noPatient;
    nodes.noPatient.setAttribute("aria-pressed", String(noPatient));
    for (const button of nodes.agenda.querySelectorAll("[data-discuss]")) {
      const id = button.closest("[data-patient-id]").dataset.patientId;
      const entry = agendaRows.find((row) => String(row.id) === id);
      if (entry) updateDiscussButton(button, entry);
    }
    for (const row of nodes.agenda.querySelectorAll(".agenda-entry")) {
      row.classList.toggle("is-selected", row.dataset.patientId === selection?.selected_patient_id);
    }
    renderNotesWorklist();
    transcriptReview?.refreshControls();
    updatePatientActions();
  }

  function clearTranscriptReview() {
    transcriptReview?.dispose();
    transcriptReview = null;
    $("mdt-review-mount").replaceChildren();
  }

  function mountTranscriptReview(transcript, meeting) {
    const roomTicket = generation;
    clearTranscriptReview();
    const mount = $("mdt-review-mount");
    mount.append($("mdt-review-template").content.cloneNode(true));
    transcriptReview = window.mountMdtTranscriptReview(mount.firstElementChild, {
      request: (path, options) => request(path, { ...options, allowMissingResult: true }),
      transcriptId: transcript,
      meetingId: meeting,
      getControllerEpoch: () => controllerEpoch,
      getCaptureState: () => selectionPending || captureActionPending || controllerSyncPending ? null : captureState,
      getSelection: () => selection,
      getAgendaRows: () => agendaRows,
      getRoomGeneration: () => generation,
      onControllerLost: () => loseController("Host control was lost. Reconnect to review speech."),
      onParticipantDeletionStart: () => {
        if (!controllerEpoch || !detailReady || !isRoomOpen() || participantMutationPending) return false;
        return beginParticipantMutation();
      },
      onParticipantDeletionFinish: async () => {
        const epoch = controllerEpoch;
        if (!epoch || !current(roomTicket, transcript, meeting) || !isRoomOpen()) return;
        if (participantMutationPending) await reconcileParticipantViews(roomTicket, transcript, meeting, epoch);
        if (current(roomTicket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
          await refreshParticipantMicrophones();
        }
      },
      onDeletionComplete: async () => {
        const epoch = controllerEpoch;
        if (!epoch || !current(roomTicket, transcript, meeting) || !isRoomOpen()) return;
        await hostDrafts?.refresh?.();
        if (current(roomTicket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
          await refreshParticipantMicrophones();
        }
      },
    });
  }

  function updateSelectionProjection(data, meeting, { requireNewer = false } = {}) {
    if (data?.meeting_id !== meeting || typeof data.selection_known !== "boolean" ||
        !Number.isSafeInteger(data.revision) || data.revision < 0 ||
        (data.selected_patient_id !== null && !uuidPattern.test(String(data.selected_patient_id)))) {
      throw new Error("Discussion selection could not be verified. Reopen the meeting to try again.");
    }
    const previousRevision = selection?.meeting_id === meeting ? selection.revision : null;
    if (requireNewer && (previousRevision === null || data.revision <= previousRevision)) {
      throw new Error("Discussion selection did not advance. Reconnect host control and try again.");
    }
    if (previousRevision !== null && data.revision < previousRevision) return false;
    selection = data;
    renderSelection();
    return true;
  }

  async function chooseDiscussion(patientId) {
    if (!canChooseDiscussion() || !confirmDiscardDraft()) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    const revision = selection.revision;
    selectionPending = true;
    renderSelection();
    try {
      const { data } = await request(selectionPath(transcript, meeting), {
        method: "PATCH", headers: epochHeaders(),
        body: JSON.stringify({ selected_patient_id: patientId, expected_revision: revision }),
      });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      updateSelectionProjection(data, meeting, { requireNewer: true });
    } catch (error) {
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch) return;
      selection = null;
      loseController(error.message);
    } finally {
      if (current(ticket, transcript, meeting)) {
        selectionPending = false;
        renderSelection();
      }
    }
  }

  function field(parent, labelText, type, value, maxLength, id) {
    const wrapper = document.createElement("div");
    wrapper.className = "field";
    const label = document.createElement("label");
    label.textContent = labelText;
    const input = document.createElement("input");
    input.type = type;
    input.value = value || "";
    input.maxLength = maxLength;
    input.autocomplete = "off";
    if (id) input.id = id;
    label.htmlFor = input.id;
    wrapper.append(label, input);
    parent.append(wrapper);
    return input;
  }

  function editAgendaEntry(item, entry, ticket, transcript, meeting) {
    if (!patientActionAvailable(String(entry.id), { write: true }) || !current(ticket, transcript, meeting)) return;
    item.classList.add("is-editing");
    item.replaceChildren();
    const grid = document.createElement("div");
    grid.className = "field-grid patient-fields edit-fields";
    const name = field(grid, "Patient name", "text", entry.patient_name, 255, `edit-name-${entry.id}`);
    const hospital = field(grid, "Hospital ID", "text", entry.hospital_id, 128, `edit-hospital-${entry.id}`);
    const nhs = field(grid, "NHS number", "text", entry.nhs_number, 32, `edit-nhs-${entry.id}`);
    nhs.inputMode = "numeric";
    const dob = field(grid, "Date of birth", "date", entry.date_of_birth, 10, `edit-dob-${entry.id}`);
    item.append(grid);
    const actions = document.createElement("div");
    actions.className = "row-actions";
    const save = document.createElement("button");
    save.type = "button";
    save.className = "button button-secondary";
    save.textContent = "Save changes";
    save.dataset.saveAgenda = "";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "text-button";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", () => { if (current(ticket, transcript, meeting) && detailReady && isRoomOpen()) item.replaceWith(agendaRow(entry, ticket, transcript, meeting)); });
    save.addEventListener("click", async () => {
      if (!patientActionAvailable(String(entry.id), { write: true }) || !current(ticket, transcript, meeting)) return;
      if (!name.value.trim()) { name.focus(); setStatus("Enter a patient name before saving.", "error"); return; }
      const changes = {};
      if (name.value.trim() !== String(entry.patient_name || "")) changes.patient_name = name.value.trim();
      if ((hospital.value.trim() || null) !== (entry.hospital_id || null)) changes.hospital_id = hospital.value.trim() || null;
      if ((nhs.value.trim() || null) !== (entry.nhs_number || null)) changes.nhs_number = nhs.value.trim() || null;
      if ((dob.value || null) !== (entry.date_of_birth || null)) changes.date_of_birth = dob.value || null;
      if (Object.keys(changes).length === 0) {
        item.replaceWith(agendaRow(entry, ticket, transcript, meeting));
        setStatus("No changes to save.");
        return;
      }
      save.dataset.pending = "true";
      save.disabled = true;
      cancel.disabled = true;
      try {
        const { data } = await request(apiMeeting(transcript, `/patients/${encodeURIComponent(entry.id)}`), {
          method: "PATCH", body: JSON.stringify(changes), agendaWrite: true,
        });
        if (!current(ticket, transcript, meeting) || !detailReady || !isRoomOpen()) return;
        if (Array.isArray(data?.duplicate_warnings) && data.duplicate_warnings.length) duplicateWarningsById.set(String(data.id), data.duplicate_warnings);
        else duplicateWarningsById.delete(String(data.id));
        const updated = duplicateWarningsById.has(String(data.id))
          ? { ...data, duplicate_warnings: duplicateWarningsById.get(String(data.id)) }
          : data;
        let matched = false;
        agendaRows = agendaRows.map((row) => {
          if (String(row.id) !== String(data.id)) return row;
          matched = true;
          return updated;
        });
        if (!matched) agendaRows.push(updated);
        if (item.isConnected && nodes.agenda.contains(item)) item.replaceWith(agendaRow(updated, ticket, transcript, meeting));
        else renderAgenda(agendaRows, ticket, transcript, meeting);
        renderSelection();
        setStatus("Agenda entry updated.", "success");
      } catch (error) {
        if (current(ticket, transcript, meeting) && detailReady && isRoomOpen() && item.isConnected && nodes.agenda.contains(item)) {
          setStatus(error.message, "error");
          save.dataset.pending = "false";
          cancel.disabled = false;
          updatePatientActions();
          if (error.field === "nhs_number") nhs.focus();
        }
      }
    });
    actions.append(save, cancel);
    item.append(actions);
    name.focus();
  }

  async function addPatient() {
    if (!transcriptId || !patientActionAvailable(null, { write: true })) return;
    const name = $("patient-name");
    if (!name.value.trim()) { name.focus(); setStatus("Enter a patient name to add this agenda entry.", "error"); return; }
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    $("add-patient").dataset.pending = "true";
    $("add-patient").disabled = true;
    try {
      const { data: created } = await request(apiMeeting(transcript, "/patients"), {
        method: "POST", agendaWrite: true,
        body: JSON.stringify({ patient_name: name.value.trim(), hospital_id: $("hospital-id").value.trim() || null, nhs_number: $("nhs-number").value.trim() || null, date_of_birth: $("patient-dob").value || null }),
      });
      if (!current(ticket, transcript, meeting) || !detailReady || !isRoomOpen()) return;
      if (Array.isArray(created?.duplicate_warnings) && created.duplicate_warnings.length) {
        duplicateWarningsById.set(String(created.id), created.duplicate_warnings);
      }
      renderAgenda([...agendaRows, created], ticket, transcript, meeting);
      $("patient-name").value = "";
      $("hospital-id").value = "";
      $("nhs-number").value = "";
      $("patient-dob").value = "";
      const { data } = await request(apiMeeting(transcript, "/patients"));
      if (!current(ticket, transcript, meeting) || !detailReady || !isRoomOpen()) return;
      renderAgenda(data?.items || [], ticket, transcript, meeting);
      setStatus("Patient added to the agenda.", "success");
    } catch (error) {
      if (current(ticket, transcript, meeting)) {
        setStatus(error.message, "error");
        if (error.field === "nhs_number") $("nhs-number").focus();
      }
    } finally {
      if (current(ticket, transcript, meeting)) {
        $("add-patient").dataset.pending = "false";
        updatePatientActions();
      }
    }
  }

  function renderWaiting(items, ticket, transcript, meeting) {
    nodes.waiting.replaceChildren();
    const rows = Array.isArray(items) ? items : [];
    waitingItems = rows;
    nodes.waitingEmpty.hidden = rows.length !== 0;
    nodes.waitingEmpty.textContent = rows.length ? "" : "No one is waiting for admission.";
    for (const row of rows) {
      const item = document.createElement("li");
      item.className = "waiting-entry";
      addText(item, "span", "waiting-name", row.display_name);
      const actions = document.createElement("div");
      actions.className = "row-actions";
      const admit = document.createElement("button");
      admit.type = "button";
      admit.className = "button button-primary button-small";
      admit.textContent = "Admit";
      admit.disabled = participantMutationPending;
      admit.setAttribute("aria-describedby", "admission-notice");
      admit.addEventListener("click", () => void approve(row.waiting_entry_id, ticket, transcript, meeting, admit));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "text-button danger-link";
      remove.textContent = "Remove";
      remove.setAttribute("aria-label", `Remove ${row.display_name} from the waiting list`);
      remove.addEventListener("click", () => void revoke(row.waiting_entry_id, ticket, transcript, meeting));
      actions.append(admit, remove);
      item.append(actions);
      nodes.waiting.append(item);
    }
  }

  const participantStateLabels = {
    waiting: "Waiting for admission",
    approved: "Approved · waiting to join",
    admitted: "Admitted · live room access",
    left: "Left the meeting",
    revoked: "Access removed",
    expired: "Access expired",
  };

  function participantDeletionSource(participantId) {
    if (!Array.isArray(participantMicrophones)) return null;
    const owned = participantMicrophones.filter((source) => source.owner_waiting_entry_id === participantId);
    if (owned.length !== 1) return null;
    const source = owned[0];
    if (!uuidPattern.test(String(source.source_id)) || typeof source.shared_microphone !== "boolean") return null;
    return source;
  }

  function beginParticipantContributionDeletion(attendee, ticket, transcript, meeting) {
    if (!current(ticket, transcript, meeting) || !controllerEpoch || !isRoomOpen()) return;
    const source = participantDeletionSource(String(attendee.participant_id));
    if (!source) {
      setStatus("Microphone ownership is unavailable or ambiguous. Refresh source details before deleting a contribution.", "error");
      void refreshParticipantMicrophones();
      return;
    }
    if (!transcriptReview?.openForDeletion?.({
      sourceId: String(source.source_id), participantId: String(attendee.participant_id),
      displayName: String(attendee.display_name), exclusive: false, shared: source.shared_microphone,
    })) {
      setStatus("Transcript review could not open this microphone contribution. Refresh and try again.", "error");
    }
  }

  function renderRoster(items, ticket, transcript, meeting) {
    rosterItems = Array.isArray(items) ? items : [];
    nodes.roster.replaceChildren();
    nodes.rosterEmpty.hidden = rosterItems.length !== 0;
    if (!rosterItems.length) nodes.rosterEmpty.textContent = "No participant requests or attendees yet.";
    for (const attendee of rosterItems) {
      if (!uuidPattern.test(String(attendee.participant_id))) continue;
      const item = document.createElement("li");
      item.className = "roster-entry";
      item.dataset.participantId = String(attendee.participant_id);
      const person = document.createElement("div");
      person.className = "roster-person";
      addText(person, "span", "roster-name", attendee.display_name);
      const state = addText(person, "span", "roster-state", participantStateLabels[attendee.state] || "Status unavailable");
      state.dataset.state = participantStateLabels[attendee.state] ? attendee.state : "unknown";
      item.append(person);
      const actions = document.createElement("div");
      actions.className = "roster-actions";
      if (["waiting", "approved", "admitted"].includes(attendee.state)) {
        const rename = document.createElement("button");
        rename.type = "button";
        rename.className = "text-button";
        rename.textContent = "Rename";
        rename.setAttribute("aria-label", `Rename ${attendee.display_name}`);
        rename.addEventListener("click", () => editParticipantName(item, attendee, ticket, transcript, meeting));
        const kick = document.createElement("button");
        kick.type = "button";
        kick.className = "text-button roster-kick";
        kick.textContent = "Remove";
        kick.setAttribute("aria-label", `Remove ${attendee.display_name} from the meeting`);
        kick.addEventListener("click", () => void kickParticipant(attendee, ticket, transcript, meeting, kick));
        actions.append(rename, kick);
      }
      const hasOwnedSource = participantMicrophones.some((source) => source.owner_waiting_entry_id === String(attendee.participant_id));
      if (["waiting", "approved", "admitted"].includes(attendee.state) || hasOwnedSource) {
        const deleteContribution = document.createElement("button");
        deleteContribution.type = "button";
        deleteContribution.className = "text-button danger-link";
        deleteContribution.textContent = "Remove and delete contribution";
        deleteContribution.setAttribute("aria-label", `Remove ${attendee.display_name} and delete their contribution`);
        const source = participantDeletionSource(String(attendee.participant_id));
        deleteContribution.disabled = participantMutationPending || !source || !controllerEpoch || !isRoomOpen();
        if (!source) deleteContribution.title = "Microphone ownership is missing or ambiguous; refresh source details before deleting.";
        deleteContribution.addEventListener("click", () => beginParticipantContributionDeletion(attendee, ticket, transcript, meeting));
        actions.append(deleteContribution);
      }
      item.append(actions);
      nodes.roster.append(item);
    }
  }

  function editParticipantName(item, attendee, ticket, transcript, meeting) {
    const epoch = controllerEpoch;
    if (!epoch || participantMutationPending || !current(ticket, transcript, meeting) || !isRoomOpen()) return;
    item.replaceChildren();
    const edit = document.createElement("div");
    edit.className = "roster-edit";
    const wrapper = document.createElement("div");
    wrapper.className = "field";
    const label = document.createElement("label");
    const input = document.createElement("input");
    const inputId = `participant-name-${attendee.participant_id}`;
    label.htmlFor = inputId;
    label.textContent = "Participant display name";
    input.id = inputId;
    input.type = "text";
    input.maxLength = 120;
    input.autocomplete = "off";
    input.value = attendee.display_name;
    wrapper.append(label, input);
    const actions = document.createElement("div");
    actions.className = "roster-actions";
    const save = document.createElement("button");
    save.type = "button";
    save.className = "button button-secondary button-small";
    save.textContent = "Save name";
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "text-button";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", () => {
      if (!participantMutationPending && current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
        renderRoster(rosterItems, ticket, transcript, meeting);
      }
    });
    save.addEventListener("click", async () => {
      if (!input.value.trim()) { input.focus(); setStatus("Enter a participant display name.", "error"); return; }
      if (!beginParticipantMutation()) return;
      save.disabled = true;
      cancel.disabled = true;
      try {
        const { data } = await request(apiMeeting(transcript, `/participants/${encodeURIComponent(attendee.participant_id)}`), {
          method: "PATCH",
          headers: { "X-MDT-Controller-Epoch": String(epoch) },
          body: JSON.stringify({ display_name: input.value.trim() }),
        });
        if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
        if (String(data.participant_id) !== String(attendee.participant_id)) {
          await reconcileParticipantViews(ticket, transcript, meeting, epoch);
          return;
        }
        const updated = { ...attendee, display_name: data.display_name, state: data.state };
        rosterItems = rosterItems.map((row) => String(row.participant_id) === String(updated.participant_id) ? updated : row);
        renderRoster(rosterItems, ticket, transcript, meeting);
        await reconcileParticipantViews(ticket, transcript, meeting, epoch);
        if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) setStatus("Participant name updated.", "success");
      } catch (error) {
        if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
          if (error.status === 409) {
            loseController(error.message);
            return;
          }
          await reconcileParticipantViews(ticket, transcript, meeting, epoch);
          if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
          setStatus(error.message, "error");
          if (item.isConnected && nodes.roster.contains(item)) {
            save.disabled = false;
            cancel.disabled = false;
          }
        }
      }
    });
    actions.append(save, cancel);
    edit.append(wrapper, actions);
    item.append(edit);
    input.focus();
  }

  async function kickParticipant(attendee, ticket, transcript, meeting, button) {
    const epoch = controllerEpoch;
    if (!epoch || participantMutationPending || !current(ticket, transcript, meeting) || !isRoomOpen()) return;
    if (!beginParticipantMutation()) return;
    button.disabled = true;
    try {
      await request(apiMeeting(transcript, `/participants/${encodeURIComponent(attendee.participant_id)}`), {
        method: "DELETE", headers: { "X-MDT-Controller-Epoch": String(epoch) },
      });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      setStatus("Participant access removed.", "success");
      await reconcileParticipantViews(ticket, transcript, meeting, epoch);
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
        if (error.status === 409) loseController(error.message);
        else {
          await reconcileParticipantViews(ticket, transcript, meeting, epoch);
          if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) setStatus(error.message, "error");
        }
        button.disabled = false;
      }
    }
  }

  async function refreshRoster({ append = false, allowMutation = false } = {}) {
    if (!controllerEpoch || !detailReady || !isRoomOpen() || !transcriptId || (participantMutationPending && !allowMutation)) return false;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    const viewGeneration = ++rosterRequestGeneration;
    const cursor = append ? rosterCursor : null;
    const params = new URLSearchParams({ limit: "50" });
    if (cursor) params.set("after", cursor);
    nodes.refreshRoster.disabled = true;
    nodes.rosterMore.disabled = true;
    try {
      const { data } = await request(apiMeeting(transcript, `/participants?${params.toString()}`));
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen() || viewGeneration !== rosterRequestGeneration) return false;
      const allowedStates = ["waiting", "approved", "admitted", "left", "revoked", "expired"];
      if (!Array.isArray(data?.items) || data.items.length > 50
          || data.items.some((row) => !uuidPattern.test(String(row?.participant_id))
            || typeof row.display_name !== "string" || !row.display_name.trim() || row.display_name.length > 120
            || !allowedStates.includes(row.state))
          || (data.next_cursor !== null && data.next_cursor !== undefined && !uuidPattern.test(String(data.next_cursor)))) {
        throw new Error("Participant roster response was invalid. Refresh and try again.");
      }
      const combined = append ? [...rosterItems, ...data.items] : [...data.items];
      const ids = new Set();
      const distinct = combined.filter((row) => {
        const id = String(row.participant_id || "");
        if (!uuidPattern.test(id) || ids.has(id)) return false;
        ids.add(id);
        return true;
      });
      rosterCursor = data.next_cursor || null;
      renderRoster(distinct, ticket, transcript, meeting);
      nodes.rosterMore.hidden = !rosterCursor;
      return true;
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen() && viewGeneration === rosterRequestGeneration) {
        clearRoster("Participant roster could not be loaded. Reconnect host control and refresh.");
        if (error.status === 409) loseController(error.message);
        else setStatus(error.message, "error");
      }
      return false;
    } finally {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen() && viewGeneration === rosterRequestGeneration) {
        nodes.refreshRoster.disabled = participantMutationPending;
        nodes.rosterMore.disabled = participantMutationPending;
      }
    }
  }

  async function refreshWaiting({ allowMutation = false } = {}) {
    if (!controllerEpoch || !isRoomOpen() || !transcriptId || (participantMutationPending && !allowMutation)) return false;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    const viewGeneration = ++waitingRequestGeneration;
    try {
      const { data } = await request(apiMeeting(transcript, "/waiting"));
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen() && viewGeneration === waitingRequestGeneration) {
        renderWaiting(data?.items || [], ticket, transcript, meeting);
        return true;
      }
      return false;
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen() && viewGeneration === waitingRequestGeneration) {
        nodes.waiting.replaceChildren();
        waitingItems = [];
        nodes.waitingEmpty.hidden = false;
        nodes.waitingEmpty.textContent = "Requests could not be loaded. Reconnect host control and refresh.";
        if (error.status === 409) loseController(error.message);
      }
      return false;
    }
  }

  async function approve(waitingId, ticket, transcript, meeting, button) {
    if (!current(ticket, transcript, meeting) || !controllerEpoch || participantMutationPending) return;
    const epoch = controllerEpoch;
    if (!beginParticipantMutation()) return;
    button.disabled = true;
    try {
      await request(apiMeeting(transcript, `/waiting/${encodeURIComponent(waitingId)}/approve`), { method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) }, body: "{}" });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      setStatus("Participant admitted.", "success");
      await reconcileParticipantViews(ticket, transcript, meeting, epoch);
    } catch (error) {
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch) return;
      if (error.status === 409 && controllerEpoch === epoch) loseController(error.message);
      else {
        await reconcileParticipantViews(ticket, transcript, meeting, epoch);
        if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) {
          setStatus(error.message, "error");
          button.disabled = false;
        }
      }
    }
  }

  async function revoke(waitingId, ticket, transcript, meeting) {
    const epoch = controllerEpoch;
    if (!epoch || participantMutationPending || !current(ticket, transcript, meeting) || !isRoomOpen()) return;
    if (!beginParticipantMutation()) return;
    try {
      await request(apiMeeting(transcript, `/participants/${encodeURIComponent(waitingId)}`), {
        method: "DELETE", headers: { "X-MDT-Controller-Epoch": String(epoch) },
      });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      setStatus("Participant access removed.", "success");
      await reconcileParticipantViews(ticket, transcript, meeting, epoch);
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) {
        if (error.status === 409) loseController(error.message);
        else {
          await reconcileParticipantViews(ticket, transcript, meeting, epoch);
          if (current(ticket, transcript, meeting) && controllerEpoch === epoch && isRoomOpen()) setStatus(error.message, "error");
        }
      }
    }
  }

  function loseController(message) {
    document.dispatchEvent(new CustomEvent("openscribe:recording-stopped", { detail: { source: "mdt-host" } }));
    generation += 1;
    if (loadController) loadController.abort();
    abortActiveRequests();
    setController(null);
    detailReady = false;
    clearSensitiveProjection();
    nodes.agendaEmpty.hidden = false;
    nodes.agendaEmpty.textContent = "Reconnect host control to reload the patient agenda.";
    nodes.heading.textContent = "";
    nodes.date.textContent = "";
    nodes.meetingList.replaceChildren();
    nodes.meetingEmpty.hidden = false;
    nodes.meetingEmpty.textContent = "Reconnect host control to reload meetings.";
    $("refresh-meetings").disabled = true;
    nodes.connect.disabled = !isRoomOpen();
    setStatus(message || "Host control expired. Reconnect before managing access.", "error");
  }

  async function acquireController() {
    if (!transcriptId || !meetingId || !isRoomOpen()) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const previousEpoch = controllerEpoch;
    const syncGeneration = ++controllerSyncGeneration;
    controllerSyncPending = true;
    captureProjectionGeneration += 1;
    if (previousEpoch !== null) stopLocalCapture();
    updateCaptureControls();
    void syncActivityPolling();
    transcriptReview?.refreshControls();
    nodes.connect.disabled = true;
    try {
      const { data } = await request(apiControl(), { method: "POST", body: "{}" });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== previousEpoch || !isRoomOpen()) return;
      if (data.meeting_id !== meeting) throw new Error("Host control returned a different meeting. Reopen this meeting and retry.");
      const acquiredEpoch = Number(data.controller_epoch);
      setController(acquiredEpoch);
      updateCaptureProjection(data);
      await loadMeetings();
      if (!current(ticket, transcript, meeting) || controllerEpoch !== acquiredEpoch || !isRoomOpen()) return;
      const projectionLoaded = await loadRoomProjection(ticket, transcript, meeting);
      if (!projectionLoaded || !current(ticket, transcript, meeting) || controllerEpoch !== acquiredEpoch || !isRoomOpen()) return;
      let sourceLoadFailed = false;
      try {
        await loadHostSource(ticket, transcript, meeting, acquiredEpoch);
        if (!current(ticket, transcript, meeting) || controllerEpoch !== acquiredEpoch || !isRoomOpen()) return;
        if (!hostSourceLoaded) throw new Error("Microphone source state could not be verified. Reconnect host control and retry.");
      } catch (sourceError) {
        if (!current(ticket, transcript, meeting) || controllerEpoch !== acquiredEpoch) return;
        sourceLoadFailed = true;
        setStatus(sourceError.message || "Microphone sources could not be loaded.", "error");
      }
      if (!sourceLoadFailed) setStatus("Host control is connected in this tab.", "success");
      await refreshWaiting();
      if (!current(ticket, transcript, meeting) || controllerEpoch !== acquiredEpoch || !isRoomOpen()) return;
      await refreshRoster({ append: false });
    } catch (error) {
      if (current(ticket, transcript, meeting) && syncGeneration === controllerSyncGeneration) {
        if (controllerEpoch !== previousEpoch && controllerEpoch !== null) loseController(error.message);
        else if (controllerEpoch === previousEpoch && previousEpoch !== null && error.status === 409) loseController(error.message);
        else if (controllerEpoch === previousEpoch) setStatus(error.message, "error");
      }
    } finally {
      if (current(ticket, transcript, meeting) && syncGeneration === controllerSyncGeneration) {
        controllerSyncPending = false;
        nodes.connect.disabled = false;
        updateCaptureControls();
        transcriptReview?.refreshControls();
        void syncActivityPolling();
      }
    }
  }

  function updateCaptureControls() {
    const connected = Number.isSafeInteger(controllerEpoch) && controllerEpoch > 0;
    const ready = detailReady && isRoomOpen() && connected && hostSourceLoaded && !controllerSyncPending;
    const recording = captureState === "recording";
    const paused = captureState === "paused";
    const idle = captureState === "idle";
    const canStop = ["idle", "recording", "paused"].includes(captureState);
    nodes.captureStart.hidden = !idle;
    nodes.captureResume.hidden = !paused;
    nodes.captureConnect.hidden = !recording || Boolean(captureClient) || Boolean(hostSource && hostSource.host_muted);
    nodes.capturePause.hidden = !recording;
    nodes.captureStop.hidden = !canStop || captureState === "stopped";
    nodes.captureMute.hidden = !hostSource;
    nodes.captureStart.disabled = !ready || captureActionPending || pendingSourceDiarization.size > 0;
    nodes.captureResume.disabled = !ready || captureActionPending || pendingSourceDiarization.size > 0;
    nodes.captureConnect.disabled = !ready || captureActionPending || captureConnectPending || !recording || Boolean(hostSource && hostSource.host_muted);
    nodes.capturePause.disabled = !ready || captureActionPending || !recording;
    nodes.captureStop.disabled = !ready || captureActionPending || !canStop;
    nodes.captureMute.disabled = !ready || captureActionPending;
    nodes.refreshMicrophones.disabled = !connected || !detailReady || !isRoomOpen();
    nodes.captureMute.textContent = hostSource && hostSource.host_muted ? "Unmute microphone" : "Mute microphone";
    nodes.captureMute.setAttribute("aria-pressed", String(Boolean(hostSource && hostSource.host_muted)));
    nodes.sourceLabel.disabled = !ready || Boolean(hostSource);
    if (nodes.sourceDiarization) {
      nodes.sourceDiarization.disabled = !ready || recording || captureActionPending || pendingSourceDiarization.size > 0;
      if (hostSource) nodes.sourceDiarization.checked = hostSource.diarization_enabled === true;
    }
    for (const button of nodes.microphones.querySelectorAll("[data-source-diarization]")) {
      button.disabled = !ready || recording || captureActionPending || pendingSourceDiarization.has(button.dataset.sourceDiarization);
    }
    if (!connected || !detailReady) {
      nodes.sourceState.textContent = "Connect host control to manage the microphone.";
    } else if (!hostSourceLoaded || controllerSyncPending) {
      nodes.sourceState.textContent = "Loading the host microphone source.";
    } else if (!hostSource) {
      nodes.sourceState.textContent = "No microphone source is registered. Starting or connecting creates one.";
    } else if (hostSource.host_muted) {
      nodes.sourceState.textContent = "This microphone is muted by host control. Unmuting will not reconnect it.";
    } else if (captureClient && activeCaptureEpoch === captureEpoch) {
      nodes.sourceState.textContent = "This tab's microphone is connected for the current recording epoch.";
    } else if (recording) {
      nodes.sourceState.textContent = "Recording is active, but this tab's microphone is not connected.";
    } else if (paused) {
      nodes.sourceState.textContent = "Capture is paused. The microphone stays disconnected until you resume.";
    } else if (captureState === "stopped") {
      nodes.sourceState.textContent = "Recording has stopped for this meeting.";
    } else {
      nodes.sourceState.textContent = "The microphone is ready. Recording starts only after an explicit action.";
    }
    nodes.captureHelp.textContent = hostSource && hostSource.host_muted
      ? "Microphone data is blocked. Unmute, then explicitly connect the microphone when recording."
      : "Starting or resuming recording requests microphone access. Reconnecting after a pause requires an explicit action.";
    renderSelection();
  }

  function updateCaptureProjection(projection, {
    source = "direct", operation = null, projectionGeneration = null, requestId = null,
  } = {}) {
    if (source === "heartbeat" && (
      projectionGeneration !== captureProjectionGeneration
      || requestId !== heartbeatProjectionRequest
      || captureActionPending || controllerSyncPending
    )) return false;
    if (source === "action" && operation !== captureActionOwner) return false;
    if (!projection || !["idle", "recording", "paused", "stopped"].includes(projection.capture_state)
        || !Number.isSafeInteger(projection.capture_epoch) || projection.capture_epoch < 0) {
      stopLocalCapture();
      captureProjectionGeneration += 1;
      captureState = "unknown";
      nodes.capture.textContent = "Capture status unavailable.";
      updateCaptureControls();
      transcriptReview?.refreshControls();
      return false;
    }
    const stateChanged = captureState !== projection.capture_state || captureEpoch !== projection.capture_epoch;
    if (stateChanged) {
      captureProjectionGeneration += 1;
      if (captureClient || captureConnectPending) stopLocalCapture();
    }
    captureState = projection.capture_state;
    if (stateChanged && ["recording", "paused", "stopped"].includes(captureState)) {
      const eventName = captureState === "recording" ? "openscribe:recording-started" : "openscribe:recording-stopped";
      document.dispatchEvent(new CustomEvent(eventName, { detail: { source: "mdt-host" } }));
    }
    if (stateChanged && captureState === "idle") {
      document.dispatchEvent(new CustomEvent("openscribe:recording-stopped", { detail: { source: "mdt-host" } }));
    }
    captureEpoch = projection.capture_epoch;
    const label = { idle: "Capture: not started", recording: "Capture: recording", paused: "Capture: paused", stopped: "Capture: stopped" };
    nodes.capture.textContent = label[captureState];
    if ((captureClient || captureConnectPending)
        && (captureState !== "recording" || activeCaptureEpoch !== null && activeCaptureEpoch !== captureEpoch)) {
      stopLocalCapture();
    }
    void syncActivityPolling();
    if (stateChanged || !captureClient) updateCaptureControls();
    transcriptReview?.refreshControls();
    return true;
  }

  async function loadHostSource(ticket, transcript, meeting, epoch) {
    const requestId = ++microphoneListRequest;
    const { data } = await request(apiSources(), {
      headers: { "X-MDT-Controller-Epoch": String(epoch) },
    });
    if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
        || requestId !== microphoneListRequest) return;
    if (!Array.isArray(data?.items) || data.items.length > 16
        || data.items.some((row) => !uuidPattern.test(String(row?.source_id))
          || !["host", "participant"].includes(row.source_kind)
          || typeof row.label !== "string" || !row.label.trim() || row.label.length > 120
          || typeof row.host_muted !== "boolean" || typeof row.participant_muted !== "boolean"
          || !Array.isArray(row.roster) || row.roster.length > 64
          || row.roster.some((name) => typeof name !== "string" || name.length > 240)
          || (row.source_kind === "participant" && (typeof row.participant_name !== "string" || !row.participant_name.trim())))) {
      throw new Error("Microphone source projection was invalid. Reconnect host control and retry.");
    }
    const firstLoad = !hostSourceLoaded;
    hostSource = data.items.find((row) => row.source_kind === "host") || null;
    if (hostSource?.host_muted && (captureClient || captureConnectPending)) stopLocalCapture();
    hostSourceLoaded = true;
    if (hostSource || firstLoad) nodes.sourceLabel.value = hostSource ? hostSource.label : "Host microphone";
    if (firstLoad && !hostSource && nodes.sourceDiarization) nodes.sourceDiarization.checked = false;
    const remote = data.items.filter(({ source_kind }) => source_kind === "participant");
    if (JSON.stringify(remote) !== JSON.stringify(participantMicrophones) || firstLoad) {
      participantMicrophones = remote;
      renderParticipantMicrophones();
      if (Array.isArray(rosterItems) && rosterItems.length) renderRoster(rosterItems, ticket, transcript, meeting);
    }
    updateCaptureControls();
    if (hostSource) nodes.sourceActivity.textContent = `${hostSource.label}: ${activityLabel(activitySources.get(hostSource.source_id)
      || { host_muted: hostSource.host_muted })}`;
  }

  async function refreshParticipantMicrophones() {
    const ticket = generation;
    const transcript = transcriptId;
    const meeting = meetingId;
    const epoch = controllerEpoch;
    if (!epoch || !detailReady || !isRoomOpen() || pendingMicrophoneMutes.size || pendingSourceDiarization.size) return;
    try {
      await loadHostSource(ticket, transcript, meeting, epoch);
    } catch (error) {
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch) return;
      if (error.code === "mdt_host_controller_stale") loseController(error.message);
      else nodes.microphonesStatus.textContent = "Microphone sources could not be refreshed.";
    }
  }

  function renderParticipantMicrophones() {
    const focused = document.activeElement?.dataset?.microphoneMute;
    const focusedDiarization = document.activeElement?.dataset?.sourceDiarization;
    nodes.microphones.replaceChildren();
    activityStatusNodes.clear();
    nodes.microphonesStatus.textContent = participantMicrophones.length ? "" : "No participant microphones have been enabled.";
    for (const source of participantMicrophones) {
      const item = document.createElement("li");
      item.className = "roster-entry";
      const person = document.createElement("div");
      person.className = "roster-person";
      addText(person, "span", "roster-name", source.participant_name);
      const status = [source.host_muted ? "Muted by host" : null, source.participant_muted ? "Self-muted" : null].filter(Boolean);
      addText(person, "span", "roster-state", status.join(" · ") || "Microphone available");
      if (source.roster.length) addText(person, "span", "section-copy", `Sharing a microphone with ${source.roster.join(", ")}`);
      const activityStatus = addText(person, "span", "roster-state", activityLabel(activitySources.get(source.source_id)));
      activityStatusNodes.set(source.source_id, activityStatus);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "text-button";
      button.dataset.microphoneMute = source.source_id;
      button.textContent = source.host_muted ? "Remove host mute" : "Mute microphone";
      button.disabled = pendingMicrophoneMutes.has(source.source_id);
      button.setAttribute("aria-label", `${button.textContent} for ${source.participant_name}`);
      button.addEventListener("click", () => void toggleParticipantMicrophone(source));
      item.append(person, button);
      const diarization = document.createElement("button");
      diarization.type = "button";
      diarization.className = "text-button";
      diarization.dataset.sourceDiarization = source.source_id;
      diarization.textContent = source.diarization_enabled ? "Disable speaker labels" : "Enable speaker labels";
      diarization.setAttribute("aria-pressed", String(source.diarization_enabled === true));
      diarization.setAttribute("aria-label", `${diarization.textContent} for ${source.participant_name}'s microphone`);
      diarization.disabled = captureState === "recording" || captureActionPending || pendingSourceDiarization.has(source.source_id);
      diarization.addEventListener("click", () => void setSourceDiarization(source, !source.diarization_enabled));
      item.append(diarization);
      nodes.microphones.append(item);
      if (focused === source.source_id && !button.disabled) button.focus();
      if (focusedDiarization === source.source_id && !diarization.disabled) diarization.focus();
    }
  }

  async function toggleParticipantMicrophone(source) {
    const ticket = generation;
    const transcript = transcriptId;
    const meeting = meetingId;
    const epoch = controllerEpoch;
    if (!epoch || !isRoomOpen() || !detailReady || pendingMicrophoneMutes.has(source.source_id)) return;
    const operation = {};
    pendingMicrophoneMutes.set(source.source_id, operation);
    microphoneListRequest += 1;
    renderParticipantMicrophones();
    const muted = !source.host_muted;
    const stillCurrent = () => current(ticket, transcript, meeting) && controllerEpoch === epoch
      && pendingMicrophoneMutes.get(source.source_id) === operation && isRoomOpen();
    try {
      const { data } = await request(apiSource(source.source_id, "/mute"), {
        method: "PATCH", headers: { "X-MDT-Controller-Epoch": String(epoch) },
        body: JSON.stringify({ host_muted: muted }), allowMissingSource: true,
      });
      if (!stillCurrent()) return;
      if (data?.source_id !== source.source_id || data.host_muted !== muted || typeof data.participant_muted !== "boolean") {
        throw new Error("Invalid microphone response");
      }
      participantMicrophones = participantMicrophones.map((row) => row.source_id === source.source_id
        ? { ...row, host_muted: data.host_muted, participant_muted: data.participant_muted } : row);
      setStatus(muted ? "Participant microphone muted." : "Host mute removed.", "success");
    } catch (error) {
      if (stillCurrent()) {
        if (error.code === "mdt_host_controller_stale") loseController(error.message);
        else setStatus("The microphone setting could not be changed. Refresh microphones and try again.", "error");
      }
    } finally {
      if (stillCurrent()) {
        pendingMicrophoneMutes.delete(source.source_id);
        renderParticipantMicrophones();
      }
    }
  }

  async function ensureHostSource(ticket, transcript, meeting, epoch) {
    if (hostSource) return hostSource;
    const label = nodes.sourceLabel.value.trim();
    if (!label) {
      nodes.sourceLabel.focus();
      throw new Error("Enter a microphone source label before recording.");
    }
    const { data } = await request(apiSources(), {
      method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) },
      captureWrite: true,
      body: JSON.stringify({ source_label: label, roster: [], diarization_enabled: nodes.sourceDiarization?.checked === true }),
    });
    if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) {
      throw new DOMException("Meeting changed before the microphone was registered.", "AbortError");
    }
    if (data?.meeting_id !== meeting || !uuidPattern.test(String(data?.source_id))
        || data.source_kind !== "host" || data.host_muted !== false) {
      throw new Error("The server did not confirm this meeting's microphone source.");
    }
    hostSource = {
      source_id: data.source_id, source_kind: "host", label,
      host_muted: data.host_muted, participant_muted: data.participant_muted,
      diarization_enabled: data.diarization_enabled === true,
    };
    updateCaptureControls();
    return hostSource;
  }

  async function connectHostMicrophone(ticket, transcript, meeting, epoch) {
    if (captureConnectPending || !current(ticket, transcript, meeting) || controllerEpoch !== epoch
        || captureState !== "recording" || !isRoomOpen() || (hostSource && hostSource.host_muted)) return;
    stopLocalCapture();
    const operation = captureGeneration;
    const requestedCaptureEpoch = captureEpoch;
    captureConnectPending = true;
    const abort = new AbortController();
    captureAbort = abort;
    updateCaptureControls();
    try {
      const source = await ensureHostSource(ticket, transcript, meeting, epoch);
      if (abort.signal.aborted || operation !== captureGeneration || !current(ticket, transcript, meeting)) return;
      const { connectMdtCapture } = await import("/static/js/mdt-capture-client.js");
      if (abort.signal.aborted || operation !== captureGeneration || !current(ticket, transcript, meeting)) return;
      setStatus("Requesting microphone access and synchronising this source…");
      const captureRequest = (path, options = {}) => {
        if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || abort.signal.aborted) {
          return Promise.reject(new DOMException("Meeting capture is no longer active.", "AbortError"));
        }
        const headers = new Headers(options.headers || {});
        headers.set("X-MDT-Controller-Epoch", String(epoch));
        return request(path, {
          ...options,
          headers,
          captureWrite: true,
        });
      };
      const client = await connectMdtCapture({
        request: captureRequest,
        sourcePath: apiSource(source.source_id),
        sourceId: source.source_id,
        captureEpoch: requestedCaptureEpoch,
        activityPath: `${apiSource(source.source_id)}`,
        signal: abort.signal,
        onStopped: (message) => captureFailed(message, operation, ticket, transcript, meeting, epoch),
      });
      if (abort.signal.aborted || operation !== captureGeneration || !current(ticket, transcript, meeting)
          || controllerEpoch !== epoch || captureState !== "recording" || captureEpoch !== requestedCaptureEpoch) {
        client.stop();
        return;
      }
      captureClient = client;
      activeCaptureEpoch = requestedCaptureEpoch;
      nodes.sourceState.textContent = "This tab's microphone is connected for the current recording epoch.";
      setStatus("Microphone connected. Audio is being sent as the meeting continues.", "success");
      updateCaptureControls();
    } catch (error) {
      if (error?.name === "AbortError" || abort.signal.aborted || operation !== captureGeneration) return;
      captureFailed(error.message || "The microphone could not be connected.", operation, ticket, transcript, meeting, epoch);
    } finally {
      if (operation === captureGeneration) {
        captureConnectPending = false;
        if (captureAbort === abort) captureAbort = null;
        updateCaptureControls();
      }
    }
  }

  function captureFailed(message, operation, ticket, transcript, meeting, epoch) {
    if (operation !== captureGeneration || !current(ticket, transcript, meeting) || controllerEpoch !== epoch) return;
    stopLocalCapture();
    setStatus((message || "Microphone connection stopped.") + " Capture is being paused.", "error");
    if (captureState === "recording" && !captureActionPending) {
      const pause = sendCaptureTransition("pause", {
        ticket, transcript, meeting, epoch, failurePause: true,
      });
      const guardedPause = pause.finally(() => {
        if (captureFailurePausePromise === guardedPause) captureFailurePausePromise = null;
      });
      captureFailurePausePromise = guardedPause;
    }
  }

  async function sendCaptureTransition(action, {
    ticket = generation, transcript = transcriptId, meeting = meetingId,
    epoch = controllerEpoch, failurePause = false, finishBeforeStop = false,
  } = {}) {
    if (!epoch || !current(ticket, transcript, meeting) || !isRoomOpen() || !detailReady || captureActionPending) return;
    const operation = ++captureOperationGeneration;
    captureActionOwner = operation;
    captureProjectionGeneration += 1;
    captureActionPending = true;
    updateCaptureControls();
    void syncActivityPolling();
    transcriptReview?.refreshControls();
    if (action === "pause") stopLocalCapture();
    let localTailComplete = true;
    if (finishBeforeStop) {
      const local = captureClient;
      const localAbort = captureAbort;
      const localGeneration = captureGeneration;
      if (local) {
        try {
          if (typeof local.finish !== "function") throw new Error("Local audio tail could not be confirmed.");
          await local.finish();
        } catch {
          localTailComplete = false;
          local.stop();
        }
        // A finish can outlive its page/room. Never let source A's completion
        // clear or abort a newer source B connection.
        if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
            || captureActionOwner !== operation) return;
        if (captureClient === local && captureGeneration === localGeneration) {
          captureClient = null;
          activeCaptureEpoch = null;
          captureGeneration += 1;
        }
      } else stopLocalCapture();
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
          || captureActionOwner !== operation) return;
      if (captureAbort && captureAbort === localAbort) captureAbort.abort();
      if (captureAbort === localAbort) captureAbort = null;
    }
    try {
      const { data } = await request(apiCapture(), {
        method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) },
        body: JSON.stringify({ action }),
      });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
          || captureActionOwner !== operation) return;
      if (data?.meeting_id !== meeting) throw new Error("Capture control returned a different meeting.");
      updateCaptureProjection(data, { source: "action", operation });
      let microphoneConnected = false;
      if ((action === "start" || action === "resume") && captureState === "recording") {
        captureActionPending = false;
        updateCaptureControls();
        await connectHostMicrophone(ticket, transcript, meeting, epoch);
        if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
            || captureActionOwner !== operation) return;
        if (captureFailurePausePromise) await captureFailurePausePromise;
        if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
            || captureActionOwner !== operation) return;
        microphoneConnected = Boolean(captureClient && activeCaptureEpoch === captureEpoch);
      }
      if (action === "stop" && !localTailComplete) {
        setStatus("Recording stopped. The final local audio could not be confirmed; coverage may have a gap.", "error");
      } else if (!failurePause) {
        const messages = {
          start: hostSource && hostSource.host_muted
            ? "Recording started. The host microphone is muted, so no audio was opened."
            : "Recording started. Microphone permission was requested.",
          resume: hostSource && hostSource.host_muted
            ? "Recording resumed. The host microphone remains muted."
            : "Recording resumed. The microphone was reconnected after your action.",
          pause: "Recording paused. The local microphone is disconnected.",
          stop: participantMicrophones.some((source) => !source.host_muted && !source.participant_muted)
            ? "Recording stopped. Some final guest audio may be missing."
            : "Recording stopped.",
        };
        if ((action === "start" || action === "resume") && !microphoneConnected
            && !(hostSource && hostSource.host_muted)) return;
        setStatus(messages[action] || "Capture state updated.", "success");
      }
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch
          && captureActionOwner === operation) {
        if (error.status === 409) loseController(error.message);
        else if (!failurePause) setStatus(error.message, "error");
      }
    } finally {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch
          && captureActionOwner === operation) {
        captureActionPending = false;
        captureActionOwner = null;
        updateCaptureControls();
        transcriptReview?.refreshControls();
        void syncActivityPolling();
      }
    }
  }

  async function toggleHostMute() {
    if (!hostSource || !controllerEpoch || !isRoomOpen() || captureActionPending) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    const operation = ++captureOperationGeneration;
    captureActionOwner = operation;
    captureProjectionGeneration += 1;
    const nextMuted = !hostSource.host_muted;
    if (nextMuted) stopLocalCapture();
    captureActionPending = true;
    updateCaptureControls();
    void syncActivityPolling();
    transcriptReview?.refreshControls();
    try {
      const { data } = await request(apiSource(hostSource.source_id, "/mute"), {
        method: "PATCH", headers: { "X-MDT-Controller-Epoch": String(epoch) },
        body: JSON.stringify({ host_muted: nextMuted }),
      });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()
          || captureActionOwner !== operation) return;
      if (data?.source_id !== hostSource.source_id || data.host_muted !== nextMuted) {
        throw new Error("The server did not confirm the microphone mute state.");
      }
      hostSource = { ...hostSource, host_muted: nextMuted, participant_muted: data.participant_muted };
      updateCaptureControls();
      void syncActivityPolling();
      setStatus(nextMuted
        ? "Microphone muted. Local capture stopped and audio acceptance is blocked."
        : "Microphone unmuted. Choose Connect microphone to resume local capture.", "success");
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch
          && captureActionOwner === operation) {
        if (error.status === 409) loseController(error.message);
        else setStatus(error.message, "error");
      }
    } finally {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch
          && captureActionOwner === operation) {
        captureActionPending = false;
        captureActionOwner = null;
        updateCaptureControls();
        void syncActivityPolling();
        transcriptReview?.refreshControls();
      }
    }
  }

  async function heartbeat() {
    if (!controllerEpoch || !transcriptId || !meetingId) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    const projectionGeneration = captureProjectionGeneration;
    const requestId = ++heartbeatProjectionRequest;
    try {
      const { data } = await request(apiControl("/heartbeat"), { method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) }, body: "{}", deferTerminal: true });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      if (requestId !== heartbeatProjectionRequest || projectionGeneration !== captureProjectionGeneration
          || captureActionPending || controllerSyncPending) return;
      if (data.meeting_id !== meeting) { loseController("Host control returned a different meeting. Reconnect before managing access."); return; }
      const applied = updateCaptureProjection(data, {
        source: "heartbeat", projectionGeneration, requestId,
      });
      if (applied) {
        void refreshParticipantMicrophones();
        void refreshRecordingCoverage(ticket, transcript, meeting);
      }
    } catch (error) {
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch) return;
      if (error.code === "mdt_host_controller_stale") { loseController(error.message); return; }
      if (requestId !== heartbeatProjectionRequest || projectionGeneration !== captureProjectionGeneration
          || captureActionPending || controllerSyncPending) return;
      terminalResponse(error.status);
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) loseController(error.message);
    }
  }

  async function createInvitation() {
    if (!detailReady || !controllerEpoch || !isRoomOpen()) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    nodes.createInvite.disabled = true;
    try {
      const { response } = await request(apiMeeting(transcript, "/invitations"), { method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) }, body: JSON.stringify({ expires_at: null }) });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      const target = new URL(response.headers.get("Location") || "", window.location.origin);
      if (target.origin !== window.location.origin || target.pathname !== "/mdt/join" || !target.hash) throw new Error("Invitation was created, but the link could not be displayed safely.");
      inviteLocation = target.href;
      nodes.invite.value = inviteLocation;
      nodes.invite.hidden = false;
      nodes.inviteField.hidden = false;
      nodes.copyInvite.hidden = false;
      nodes.clearInvite.hidden = false;
      nodes.invite.focus();
      nodes.invite.select();
      setStatus("Invitation link created. Share it only with the intended participant.", "success");
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) {
        if (error.status === 409) loseController(error.message);
        setStatus(error.message, "error");
      }
    } finally {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) nodes.createInvite.disabled = !controllerEpoch || !isRoomOpen();
    }
  }

  async function closeMeeting() {
    if (!detailReady || !controllerEpoch || !isRoomOpen()) return;
    const closeWarning = "Close this MDT meeting? Guest access will end and the room cannot be reopened.";
    const unsavedWarning = hostDrafts?.hasUnsavedChanges() ? " Unsaved draft edits will be lost." : "";
    if (!window.confirm(closeWarning + unsavedWarning)) return;
    const transcript = transcriptId;
    const meeting = meetingId;
    const ticket = generation;
    const epoch = controllerEpoch;
    nodes.close.disabled = true;
    try {
      const { data } = await request(`/api/v1/mdt/meetings/${encodeURIComponent(transcript)}/${encodeURIComponent(meeting)}/close`, { method: "POST", headers: { "X-MDT-Controller-Epoch": String(epoch) }, body: "{}" });
      if (!current(ticket, transcript, meeting) || controllerEpoch !== epoch || !isRoomOpen()) return;
      if (data.meeting_id !== meeting) throw new Error("The close response did not match this meeting. Refresh before continuing.");
      generation += 1;
      const closedGeneration = generation;
      invalidateParticipantViews();
      participantMutationPending = false;
      abortActiveRequests();
      clearRecordingCoverage();
      nodes.state.dataset.open = "false";
      nodes.state.textContent = "Closed";
      nodes.state.classList.add("is-closed");
      detailReady = false;
      freezeAgendaEditor();
      $("add-patient").disabled = true;
      setController(null);
      clearInvitation();
      nodes.waiting.replaceChildren();
      waitingItems = [];
      nodes.waitingEmpty.hidden = false;
      nodes.waitingEmpty.textContent = "This meeting is closed.";
      nodes.connection.textContent = data.closed_at ? `Closed ${new Date(data.closed_at).toLocaleString()}. Guest access has ended.` : "This meeting is closed. Guest access has ended.";
      setStatus("Meeting closed. Guest access has ended.", "success");
      void refreshRecordingCoverage(closedGeneration, transcript, meeting);
      await loadMeetings();
      renderMeetingsCurrent();
    } catch (error) {
      if (current(ticket, transcript, meeting) && controllerEpoch === epoch) {
        nodes.close.disabled = !controllerEpoch || !isRoomOpen();
        if (error.status === 409) loseController(error.message);
        setStatus(error.message, "error");
      }
    }
  }

  async function createMeeting() {
    if ($("create-meeting").disabled) return;
    const ticket = generation;
    const startingTranscript = transcriptId;
    const startingMeeting = meetingId;
    const name = $("meeting-name");
    const date = $("meeting-date");
    const errorNode = $("create-meeting-error");
    if (!name.value.trim()) { errorNode.textContent = "Enter a meeting name."; errorNode.hidden = false; name.focus(); return; }
    if (!date.value) { errorNode.textContent = "Choose a meeting date."; errorNode.hidden = false; date.focus(); return; }
    errorNode.hidden = true;
    errorNode.textContent = "";
    $("create-meeting").disabled = true;
    $("cancel-create").disabled = true;
    $("close-create").disabled = true;
    try {
      const { data } = await request("/api/v1/mdt/meetings", { method: "POST", body: JSON.stringify({ name: name.value.trim(), meeting_date: date.value }) });
      if (!current(ticket, startingTranscript, startingMeeting)) return;
      name.value = "";
      date.value = "";
      $("create-meeting-panel").close();
      $("create-toggle").setAttribute("aria-expanded", "false");
      await loadMeetings();
      if (!current(ticket, startingTranscript, startingMeeting)) return;
      await selectMeeting(data.transcript_id, data.meeting_id);
      setStatus("Meeting created. Add patients to the agenda, then open host control when ready.", "success");
    } catch (error) {
      if (current(ticket, startingTranscript, startingMeeting)) {
        errorNode.textContent = error.message || "The meeting could not be created. Try again.";
        errorNode.hidden = false;
      }
    } finally {
      $("create-meeting").disabled = false;
      $("cancel-create").disabled = false;
      $("close-create").disabled = false;
    }
  }

  async function copyInvitation() {
    if (!inviteLocation) return;
    const ticket = generation;
    const transcript = transcriptId;
    const meeting = meetingId;
    const invitation = inviteLocation;
    try {
      await navigator.clipboard.writeText(invitation);
      if (!current(ticket, transcript, meeting) || inviteLocation !== invitation) return;
      setStatus("Invitation link copied. Share it only with the intended participant.", "success");
    } catch {
      if (!current(ticket, transcript, meeting) || inviteLocation !== invitation) return;
      nodes.invite.focus();
      nodes.invite.select();
      setStatus("Copy was unavailable. The link is selected so you can copy it manually.", "error");
    }
  }

  $("create-toggle").addEventListener("click", () => {
    const panel = $("create-meeting-panel");
    $("create-meeting-error").hidden = true;
    $("create-meeting-error").textContent = "";
    if (!$("meeting-date").value) {
      const now = new Date();
      const localDate = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
      $("meeting-date").value = localDate;
    }
    panel.showModal();
    $("create-toggle").setAttribute("aria-expanded", "true");
    $("meeting-name").focus();
  });
  $("cancel-create").addEventListener("click", () => {
    $("create-meeting-panel").close();
    $("create-toggle").setAttribute("aria-expanded", "false");
  });
  $("close-create").addEventListener("click", () => $("cancel-create").click());
  $("create-meeting-panel").addEventListener("cancel", (event) => {
    if ($("create-meeting").disabled) { event.preventDefault(); return; }
    $("create-toggle").setAttribute("aria-expanded", "false");
  });
  $("create-meeting-panel").addEventListener("close", () => {
    $("create-toggle").setAttribute("aria-expanded", "false");
    if (!$("create-meeting").disabled) {
      $("cancel-create").disabled = false;
      $("close-create").disabled = false;
    }
  });
  $("create-meeting-form").addEventListener("submit", (event) => {
    event.preventDefault();
    void createMeeting();
  });
  $("refresh-meetings").addEventListener("click", () => void loadMeetings());
  $("mdt-default-template").addEventListener("click", () => void openNotePanels(null, generation, transcriptId, meetingId));
  $("add-patient").addEventListener("click", () => void addPatient());
  nodes.connect.addEventListener("click", () => void acquireController());
  nodes.createInvite.addEventListener("click", () => void createInvitation());
  nodes.copyInvite.addEventListener("click", () => void copyInvitation());
  nodes.clearInvite.addEventListener("click", clearInvitation);
  nodes.close.addEventListener("click", () => void closeMeeting());
  window.addEventListener("beforeunload", (event) => {
    if (hostDrafts?.hasUnsavedChanges()) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
  $("back-to-meetings").addEventListener("click", () => {
    if (["recording", "paused"].includes(captureState)) {
      setStatus("Stop recording before leaving the room view. The meeting stays open for review.", "error");
      return;
    }
    if (!confirmDiscardDraft()) return;
    generation += 1;
    loadController?.abort();
    abortActiveRequests();
    clearAllSensitiveUi("", { preservePath: true });
    history.replaceState(null, "", "/mdt");
    setStatus("");
    void loadMeetings();
  });
  nodes.refreshWaiting.addEventListener("click", () => void refreshWaiting());
  nodes.refreshRoster.addEventListener("click", () => void refreshRoster());
  nodes.refreshMicrophones.addEventListener("click", () => void refreshParticipantMicrophones());
  nodes.rosterMore.addEventListener("click", () => void refreshRoster({ append: true }));
  nodes.noPatient.addEventListener("click", () => void chooseDiscussion(null));
  $("switch-patient").addEventListener("click", () => { setHostTab("agenda"); $("agenda-heading").scrollIntoView({ block: "nearest" }); });
  $("next-patient").addEventListener("click", () => {
    const selectedIndex = agendaRows.findIndex((row) => String(row.id) === selection?.selected_patient_id);
    const nextIndex = selectedIndex < 0 && selection?.selected_patient_id === null ? 0 : selectedIndex + 1;
    const next = agendaRows[nextIndex];
    if (next) void chooseDiscussion(String(next.id));
  });
  document.querySelectorAll("[data-host-tab]").forEach((tab) => {
    tab.addEventListener("click", () => setHostTab(tab.dataset.hostTab));
    tab.addEventListener("keydown", (event) => {
      const tabs = [...document.querySelectorAll("[data-host-tab]")];
      const index = tabs.indexOf(tab);
      const nextIndex = event.key === "ArrowRight" ? (index + 1) % tabs.length
        : event.key === "ArrowLeft" ? (index - 1 + tabs.length) % tabs.length : index;
      if (nextIndex !== index) { event.preventDefault(); setHostTab(tabs[nextIndex].dataset.hostTab, true); }
    });
  });
  nodes.captureStart.addEventListener("click", () => void sendCaptureTransition("start"));
  nodes.captureResume.addEventListener("click", () => void sendCaptureTransition("resume"));
  nodes.captureConnect.addEventListener("click", () => {
    if (controllerEpoch) void connectHostMicrophone(generation, transcriptId, meetingId, controllerEpoch);
  });
  nodes.capturePause.addEventListener("click", () => void sendCaptureTransition("pause"));
  nodes.captureStop.addEventListener("click", () => void sendCaptureTransition("stop", { finishBeforeStop: true }));
  nodes.captureMute.addEventListener("click", () => void toggleHostMute());
  window.addEventListener("pagehide", invalidatePage);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && controllerEpoch) { void heartbeat(); void syncActivityPolling(); }
    else stopActivityPolling(captureState || "unknown");
  });

  async function bootPage() {
    const ticket = generation;
    await loadMeetings();
    if (!current(ticket, transcriptId, meetingId)) return;
    if (uuidPattern.test(transcriptId) && uuidPattern.test(meetingId)) {
      void selectMeeting(transcriptId, meetingId, { updateUrl: false });
    } else setStatus("");
  }

  window.addEventListener("pageshow", (event) => {
    if (!event.persisted) return;
    pageActive = true;
    generation += 1;
    restoreIdsFromPath();
    setStatus("Checking your session and reloading meeting data…");
    void bootPage();
  });

  void bootPage();
})();
