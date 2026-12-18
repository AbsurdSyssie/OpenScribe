import { mdtCoverageIdentity, renderMdtCoverage } from "./mdt-coverage-presentation.js";

(() => {
  "use strict";


  const root = document.getElementById("mdt-guest-app");
  if (!root) return;

  const joinPanel = document.getElementById("join-panel");
  const waitingPanel = document.getElementById("waiting-panel");
  const roomPanel = document.getElementById("room-panel");
  const prejoinIntro = document.getElementById("guest-prejoin-intro");
  const endedPanel = document.getElementById("ended-panel");
  const form = document.getElementById("join-form");
  const joinButton = document.getElementById("join-button");
  const pinField = document.getElementById("guest-pin-field");
  const pinInput = document.getElementById("invitation-pin");
  const roleField = document.getElementById("guest-role-field");
  const roleSelect = document.getElementById("guest-role");
  const nameInput = document.getElementById("display-name");
  const prejoinSummary = document.getElementById("prejoin-meeting-summary");
  const waitingMessage = document.getElementById("waiting-message");
  const statusNode = document.getElementById("guest-status");
  const agendaNode = document.getElementById("agenda");
  const agendaEmpty = document.getElementById("agenda-empty");
  const roomState = document.getElementById("room-state");
  const captureSummary = document.getElementById("capture-summary");
  const captureToolbar = document.querySelector(".guest-capture-toolbar");
  const discussionSelection = document.getElementById("discussion-selection");
  const discussionName = document.getElementById("discussion-name");
  const discussionLabel = document.getElementById("discussion-label");
  const discussionIdentifiers = document.getElementById("discussion-identifiers");
  const viewPosition = document.getElementById("view-position");
  const previousPatient = document.getElementById("view-previous");
  const nextPatient = document.getElementById("view-next");
  const returnToDiscussion = document.getElementById("return-to-discussion");
  const viewModeLabel = document.getElementById("view-mode-label");
  const viewIdentifiers = document.getElementById("view-identifiers");
  const agendaPanel = document.getElementById("agenda-panel");
  const toggleAgenda = document.getElementById("toggle-agenda");
  const draftPanel = document.getElementById("draft-review");
  const draftHeading = document.getElementById("draft-review-heading");
  const draftVersion = document.getElementById("draft-version");
  const draftStatus = document.getElementById("draft-review-status");
  const draftDocument = document.getElementById("draft-document");
  const draftCoverage = document.getElementById("guest-draft-coverage");
  const olderDrafts = document.getElementById("older-drafts");
  const retryLeaveButton = document.getElementById("retry-leave");
  const microphoneButton = document.getElementById("guest-microphone-button");
  const microphoneFeedback = document.getElementById("guest-microphone-feedback");
  const sharedMicrophoneNames = document.getElementById("guest-microphone-shared-names");
  const roomActivityStatus = document.getElementById("room-activity-status");
  const roomActivitySources = document.getElementById("room-activity-sources");
  const initialMicrophonePreference = document.getElementById("join-microphone");
  let microphone = null;
  let micProjection = null;
  let micLoad = null;
  let micCsrfToken = null;
  let micCsrfExpiry = 0;
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

  // Invitation material exists only in this closure for the initial join request.
  let invitation = null;
  let prejoinVerified = false;
  let prejoinRoles = [];
  let prejoinRetryTimer = null;
  let transcriptId = root.dataset.transcriptId || "";
  let meetingId = root.dataset.meetingId || "";
  let stopped = false;
  let networkPaused = false;
  let pollTimer = null;
  let pollController = null;
  let pollGeneration = 0;
  let retryDelay = 1500;
  let admitted = false;
  let redeemRaceRetries = 0;
  let pageHiddenForRestore = false;
  let roomSessionActive = Boolean(transcriptId && meetingId && !invitation);
  let draftPatient = null;
  let draftGeneration = 0;
  let draftListRequest = null;
  let draftBodyRequest = null;
  let draftVersions = new Map();
  let newestDraftIds = new Set();
  let nextDraftCursor = null;
  let pagedDraftVersions = false;
  let loadedDraft = null;
  let agendaSignature = null;
  let agendaEntries = [];
  let discussionPatientId = null;
  let reviewFocusPatientId = null;
  let viewedPatientId = null;
  let followDiscussion = true;
  let draftNextRefresh = 0;
  let activityPoller = null;
  let activityPollKey = null;
  let activityPollerModule = null;
  const locallyEndedActivitySources = new Set();

  if (window.location.hash) {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    const offeredTranscript = fragment.get("transcript_id") || "";
    const offeredMeeting = fragment.get("meeting_id") || "";
    const offeredInvite = fragment.get("invite") || "";
    if (uuidPattern.test(offeredTranscript) && uuidPattern.test(offeredMeeting) && /^[A-Za-z0-9_-]{10,120}\.[A-Za-z0-9_-]{20,120}$/.test(offeredInvite)) {
      transcriptId = offeredTranscript;
      meetingId = offeredMeeting;
      invitation = offeredInvite;
    }
    // Remove the fragment before rendering or making any request.
    window.history.replaceState(null, "", "/mdt/join");
  }

  const base = () => `/api/v1/mdt/access/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}`;

  function setStatus(message, tone = "") {
    if (statusNode.textContent === message && statusNode.dataset.tone === tone) return;
    statusNode.textContent = message;
    statusNode.dataset.tone = tone;
  }

  function clearClinicalContent() {
    stopActivityPolling("Activity unavailable while the room is disconnected.");
    micProjection = null;
    micCsrfToken = null;
    micCsrfExpiry = 0;
    if (admitted || stopped || networkPaused) initialMicrophonePreference.checked = false;
    microphone?.clear();
    locallyEndedActivitySources.clear();
    clearDraftReview();
    agendaNode.replaceChildren();
    agendaSignature = null;
    agendaEmpty.hidden = true;
    roomState.textContent = "";
    discussionSelection.textContent = "";
    discussionSelection.hidden = true;
    discussionName.textContent = "Meeting details unavailable";
    discussionLabel.textContent = "DISCUSSION STATUS";
    discussionIdentifiers.textContent = "";
    viewIdentifiers.textContent = "";
    document.getElementById("note-empty").hidden = false;
    agendaEntries = [];
    discussionPatientId = null;
    reviewFocusPatientId = null;
    viewedPatientId = null;
    followDiscussion = true;
    updateGuestNavigation();
  }

  function clearDraftReview() {
    draftGeneration += 1;
    draftListRequest?.abort();
    draftBodyRequest?.abort();
    draftListRequest = null;
    draftBodyRequest = null;
    draftPatient = null;
    nextDraftCursor = null;
    pagedDraftVersions = false;
    draftVersions = new Map();
    newestDraftIds = new Set();
    draftNextRefresh = 0;
    loadedDraft = null;
    draftHeading.textContent = "";
    draftStatus.textContent = "";
    draftVersion.replaceChildren();
    draftVersion.hidden = true;
    draftDocument.replaceChildren();
    draftCoverage.replaceChildren();
    olderDrafts.hidden = true;
    draftPanel.hidden = true;
  }

  function hostReviewPatientId() {
    return reviewFocusPatientId || discussionPatientId;
  }

  function openDraftReview(patient, { following = patient.id === hostReviewPatientId() } = {}) {
    if (!admitted || stopped || networkPaused || !uuidPattern.test(patient.id)) return;
    if (viewedPatientId !== patient.id) clearDraftReview();
    viewedPatientId = patient.id;
    followDiscussion = following;
    draftPatient = patient.id;
    draftHeading.textContent = `Drafts for ${patient.patient_name}`;
    draftPanel.hidden = false;
    document.getElementById("note-empty").hidden = true;
    viewIdentifiers.textContent = patientIdentifiers(patient);
    updateGuestNavigation();
    draftStatus.textContent = "Loading saved versions…";
    void refreshDraftVersions();
  }

  function patientIdentifiers(patient) {
    return [patient.hospital_id && `Hospital ID: ${patient.hospital_id}`,
      patient.nhs_number && `NHS number: ${patient.nhs_number}`,
      patient.date_of_birth && `Date of birth: ${patient.date_of_birth}`].filter(Boolean).join(" · ");
  }

  function updateGuestNavigation() {
    const index = agendaEntries.findIndex((entry) => entry.id === viewedPatientId);
    viewPosition.textContent = index < 0 ? `— / ${agendaEntries.length}` : `${index + 1} / ${agendaEntries.length}`;
    previousPatient.disabled = index <= 0;
    nextPatient.disabled = index < 0 ? agendaEntries.length === 0 : index >= agendaEntries.length - 1;
    const hostReviewPatient = hostReviewPatientId();
    returnToDiscussion.hidden = followDiscussion || !hostReviewPatient;
    viewModeLabel.textContent = followDiscussion
      ? (reviewFocusPatientId ? "FOLLOWING HOST REVIEW" : "FOLLOWING CURRENT DISCUSSION")
      : "VIEWING INDEPENDENTLY";
    for (const row of agendaNode.querySelectorAll("[data-patient-id]")) {
      row.classList.toggle("is-viewed", row.dataset.patientId === viewedPatientId);
      row.classList.toggle("is-discussion", row.dataset.patientId === discussionPatientId);
      row.classList.toggle("is-review-focus", row.dataset.patientId === reviewFocusPatientId);
    }
  }

  function browsePatient(direction) {
    const index = agendaEntries.findIndex((entry) => entry.id === viewedPatientId);
    const target = index < 0 ? (direction > 0 ? 0 : -1) : index + direction;
    if (target < 0 || target >= agendaEntries.length) return;
    openDraftReview(agendaEntries[target], { following: false });
  }

  function versionPath(patientId) {
    return `${base()}/patients/${encodeURIComponent(patientId)}/drafts`;
  }

  function isCurrentDraft(ticket) {
    return ticket === draftGeneration && Boolean(draftPatient) && admitted && !stopped && !networkPaused;
  }

  async function draftRequest(path, controller) {
    const cutoff = window.setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch(path, { credentials: "same-origin", cache: "no-store", redirect: "error",
        headers: { Accept: "application/json" }, signal: controller.signal });
      const data = await response.json().catch(() => null);
      return { response, data };
    } finally {
      window.clearTimeout(cutoff);
    }
  }

  function draftAccessEnded(response, data) {
    if (response.status === 401 || response.status === 403) return true;
    return response.status === 404 && !["mdt_draft_unavailable", "mdt_patient_not_found"].includes(data?.error?.code);
  }

  function clearDraftBody() {
    draftBodyRequest?.abort();
    draftBodyRequest = null;
    loadedDraft = null;
    draftDocument.replaceChildren();
    draftCoverage.replaceChildren();
  }

  function draftVersionKey(version) {
    return [version.id, version.edited_at || "", version.removed_participant_source === true,
      version.source_changed === true, version.patient_assignment_changed === true,
      version.contribution_deleted === true,
      version.source_status_unknown === true, mdtCoverageIdentity(version)].join("/");
  }

  async function refreshDraftVersions({ older = false } = {}) {
    if (!draftPatient || draftListRequest || (older && !nextDraftCursor)) return;
    if (!older && Date.now() < draftNextRefresh) return;
    draftNextRefresh = Date.now() + 10_000;
    const ticket = draftGeneration;
    const controller = new AbortController();
    draftListRequest = controller;
    olderDrafts.disabled = true;
    const suffix = older ? `?after=${encodeURIComponent(nextDraftCursor)}` : "";
    try {
      const { response, data } = await draftRequest(`${versionPath(draftPatient)}${suffix}`, controller);
      if (!isCurrentDraft(ticket)) return;
      if (draftAccessEnded(response, data)) { showEnded(); return; }
      if (response.status === 404 && data?.error?.code === "mdt_patient_not_found") { clearDraftReview(); return; }
      if (response.status === 429) draftNextRefresh = Date.now() + Math.max(10_000, retryAfterMs(response));
      if (!response.ok || !Array.isArray(data?.items) || data.items.length > 25
          || data.items.some((row) => !uuidPattern.test(row?.id) || !Number.isSafeInteger(row.version))) {
        throw new Error("Draft versions could not be refreshed.");
      }
      const wasSelected = draftVersion.value;
      const previousLatest = Math.max(0, ...[...draftVersions.values()].map((item) => item.version));
      const wasFollowingLatest = !wasSelected || draftVersions.get(wasSelected)?.version === previousLatest;
      const cursor = uuidPattern.test(data.next_cursor || "") ? data.next_cursor : null;
      if (!older) {
        if (!cursor) {
          draftVersions.clear();
        } else {
          const cutoffVersion = data.items.at(-1)?.version;
          for (const id of newestDraftIds) {
            if (draftVersions.get(id)?.version >= cutoffVersion) draftVersions.delete(id);
          }
        }
        newestDraftIds = new Set(data.items.map((item) => item.id));
      }
      for (const item of data.items) draftVersions.set(item.id, item);
      if (!cursor && !older) {
        nextDraftCursor = null;
        pagedDraftVersions = false;
      } else if (older || !pagedDraftVersions) {
        nextDraftCursor = cursor;
        pagedDraftVersions = older;
      }
      olderDrafts.hidden = !nextDraftCursor;
      const rows = [...draftVersions.values()].sort((left, right) => right.version - left.version);
      draftVersion.replaceChildren();
      draftVersion.hidden = rows.length === 0;
      if (!rows.length) {
        clearDraftBody();
        draftStatus.textContent = "No drafts are ready yet.";
        return;
      }
      rows.forEach((row, index) => {
        const option = document.createElement("option");
        option.value = row.id;
        option.textContent = `Draft ${row.version}${index === 0 ? " · latest" : ""}`;
        draftVersion.append(option);
      });
      if (wasFollowingLatest && rows.length) draftVersion.value = rows[0].id;
      else if (draftVersions.has(wasSelected)) draftVersion.value = wasSelected;
      if (wasSelected !== draftVersion.value) clearDraftBody();
      const shown = draftVersions.get(draftVersion.value);
      const versionKey = draftVersionKey(shown);
      if (!draftBodyRequest && loadedDraft !== versionKey) {
        void loadDraftBody(shown, versionKey);
      }
    } catch {
      if (!isCurrentDraft(ticket)) return;
      clearDraftBody();
      draftVersions.clear();
      newestDraftIds.clear();
      pagedDraftVersions = false;
      nextDraftCursor = null;
      olderDrafts.hidden = true;
      draftVersion.hidden = true;
      draftVersion.replaceChildren();
      draftStatus.textContent = "Draft versions are unavailable. The room will retry.";
    } finally {
      if (draftListRequest === controller) { draftListRequest = null; olderDrafts.disabled = false; }
    }
  }

  async function loadDraftBody(version, versionKey) {
    if (!draftPatient || !version) return;
    const ticket = draftGeneration;
    draftBodyRequest?.abort();
    const controller = new AbortController();
    draftBodyRequest = controller;
    loadedDraft = null;
    draftDocument.replaceChildren();
    draftCoverage.replaceChildren();
    draftStatus.textContent = "Loading draft…";
    try {
      const { response, data } = await draftRequest(`${versionPath(draftPatient)}/${encodeURIComponent(version.id)}`, controller);
      if (!isCurrentDraft(ticket) || draftBodyRequest !== controller || draftVersion.value !== version.id) return;
      if (draftAccessEnded(response, data)) { showEnded(); return; }
      if (response.status === 404) {
        draftVersions.delete(version.id);
        newestDraftIds.delete(version.id);
        for (const option of draftVersion.options) {
          if (option.value === version.id) { option.remove(); break; }
        }
        draftDocument.replaceChildren();
        draftStatus.textContent = "This draft is no longer available.";
        return;
      }
      if (!response.ok || data?.id !== version.id || !Array.isArray(data.sections)
          || data.sections.some((section) => typeof section?.label !== "string" || typeof section.text !== "string")) {
        throw new Error("Draft could not be loaded.");
      }
      if (!isCurrentDraft(ticket) || draftBodyRequest !== controller || draftVersion.value !== version.id) return;
      renderMdtCoverage(draftCoverage, {
        recording_coverage_warnings: data.recording_coverage_warnings,
        recording_coverage_status_unknown: data.recording_coverage_status_unknown,
        recording_coverage_warnings_truncated: data.recording_coverage_warnings_truncated,
      }, { draft: true });
      const warnings = [];
      if (data.removed_participant_source === true) warnings.push("A removed participant’s microphone contributed to this draft.");
      if (data.patient_assignment_changed === true) warnings.push("Patient assignment changed.");
      else if (data.source_changed === true) warnings.push("Source changed since generation.");
      if (data.contribution_deleted === true) warnings.push("A contribution used by this draft was deleted. The draft text is preserved for review.");
      if (data.source_status_unknown === true) warnings.push("Source change history is unavailable for this version.");
      if (warnings.length) {
        const list = document.createElement("ul");
        list.setAttribute("aria-label", "Draft warnings");
        for (const text of warnings) {
          const item = document.createElement("li");
          item.textContent = text;
          list.append(item);
        }
        draftDocument.append(list);
      }
      const appendBody = (text) => {
        const body = document.createElement("p");
        body.className = "draft-body";
        body.textContent = text;
        draftDocument.append(body);
      };
      if (typeof data.text === "string") appendBody(data.text);
      for (const section of data.sections) {
        const label = document.createElement("h4");
        label.textContent = section.label;
        draftDocument.append(label);
        appendBody(section.text);
      }
      loadedDraft = versionKey;
      draftStatus.textContent = "";
    } catch {
      if (!isCurrentDraft(ticket) || draftBodyRequest !== controller) return;
      draftDocument.replaceChildren();
      draftCoverage.replaceChildren();
      draftStatus.textContent = "Draft unavailable. The room will retry.";
    } finally {
      if (draftBodyRequest === controller) draftBodyRequest = null;
    }
  }

  function showEnded(message) {
    stopActivityPolling("Activity unavailable while the room is closed.");
    stopped = true;
    roomSessionActive = false;
    pollGeneration += 1;
    if (pollController) pollController.abort();
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
    if (prejoinRetryTimer !== null) window.clearTimeout(prejoinRetryTimer);
    prejoinRetryTimer = null;
    clearClinicalContent();
    joinPanel.hidden = true;
    waitingPanel.hidden = true;
    roomPanel.hidden = true;
    prejoinIntro.hidden = true;
    root.classList.remove("is-admitted", "guest-prejoin");
    endedPanel.hidden = false;
    document.getElementById("ended-copy").textContent = message || "This room is closed or your access is no longer active.";
    retryLeaveButton.hidden = true;
    setStatus("Room access ended.");
  }

  function isCurrent(generation) {
    return !stopped && !networkPaused && generation === pollGeneration;
  }

  function schedulePoll(delay, generation) {
    if (!isCurrent(generation)) return;
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(() => pollRoom(), delay);
  }

  function pauseForNetworkLoss() {
    if (stopped || networkPaused || (roomPanel.hidden && waitingPanel.hidden)) return;
    networkPaused = true;
    pollGeneration += 1;
    if (pollController) pollController.abort();
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
    clearClinicalContent();
    setStatus("Connection lost. Patient details are hidden until the room reconnects.", "error");
  }

  function validRoomIds() {
    return uuidPattern.test(transcriptId) && uuidPattern.test(meetingId);
  }

  async function bootstrap(signal) {
    const response = await fetch("/api/v1/mdt/access/bootstrap", {
      method: "GET", credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json" },
      signal,
    });
    if (!response.ok) throw new Error("Unable to prepare a secure room request.");
    const token = response.headers.get("X-CSRF-Token");
    if (!token) throw new Error("Unable to prepare a secure room request.");
    return token;
  }

  function applyPrejoin(data) {
    prejoinVerified = true;
    prejoinRoles = Array.isArray(data.roles) ? data.roles : [];
    roleSelect.replaceChildren(new Option("Choose a role", ""));
    for (const role of prejoinRoles) {
      if (!role || !uuidPattern.test(role.id) || typeof role.label !== "string") continue;
      roleSelect.add(new Option(role.label, role.id));
    }
    roleField.hidden = roleSelect.options.length <= 1;
    roleSelect.required = !roleField.hidden;
    nameInput.required = roleField.hidden;
    if (data.meeting_name || data.meeting_date) {
      const details = [data.meeting_name, data.meeting_date].filter(Boolean).join(" · ");
      prejoinSummary.textContent = `Meeting: ${details}`;
      prejoinSummary.hidden = false;
    }
    if (pinInput.value.trim()) pinField.hidden = true;
    prejoinIntro.hidden = false;
    root.classList.add("guest-prejoin");
    waitingPanel.hidden = true;
    joinPanel.hidden = false;
    joinButton.disabled = false;
    setStatus("Invitation verified. Choose your role and request admission.");
  }

  async function refreshPrejoin(pin = pinInput.value.trim()) {
    if (!validRoomIds() || !invitation || stopped) return "invalid";
    try {
      const token = await bootstrap();
      const response = await fetch(`${base()}/prejoin`, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {
          Accept: "application/json", "Content-Type": "application/json",
          Authorization: `MDTInvite ${invitation}`, "X-CSRF-Token": token,
        },
        body: JSON.stringify({ pin: pin || null }),
      });
      const data = await response.json().catch(() => null);
      if (response.ok && data?.status === "ready") {
        prejoinVerified = true;
        applyPrejoin(data);
        return "ready";
      }
      if (response.ok && data?.status === "waiting_for_host") {
        prejoinVerified = false;
        await showWaiting("Waiting for the host to restore access.");
        if (prejoinRetryTimer !== null) window.clearTimeout(prejoinRetryTimer);
        prejoinRetryTimer = window.setTimeout(() => {
          prejoinRetryTimer = null;
          void refreshPrejoin(pinInput.value.trim());
        }, 2500);
        return "waiting";
      }
      if (response.status === 403 && (data?.error?.code === "mdt_invitation_pin_invalid" || !pin)) {
        prejoinVerified = false;
        pinField.hidden = false;
        joinPanel.hidden = false;
        waitingPanel.hidden = true;
        joinButton.disabled = false;
        setStatus(pin ? "The PIN did not match. Check it and try again." : "Enter the six-digit PIN shared separately by the host.", "error");
        return "pin";
      }
      if (transientStatus(response.status)) {
        setStatus(response.status === 429 ? "Too many PIN attempts. Wait a moment before trying again." : "The invitation could not be checked. Try again shortly.", "error");
        return "transient";
      }
      invitation = null;
      showEnded("This invitation is invalid, expired, or no longer available. Ask the host for a new invitation.");
      return "invalid";
    } catch (_error) {
      setStatus("The invitation could not be checked. Try again shortly.", "error");
      return "transient";
    }
  }

  async function captureRequest(path, options = {}) {
    const headers = new Headers({ Accept: "application/json" });
    const deadline = AbortSignal.timeout(10_000);
    const signal = options.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
    if (options.method && options.method !== "GET") {
      if (!micCsrfToken || Date.now() >= micCsrfExpiry) {
        const freshToken = await bootstrap(signal);
        signal.throwIfAborted();
        micCsrfToken = freshToken;
        micCsrfExpiry = Date.now() + 60_000;
      }
      headers.set("X-CSRF-Token", micCsrfToken);
      if (typeof options.body === "string") headers.set("Content-Type", "application/json");
    }
    const response = await fetch(path, {
      ...options, headers, signal, cache: "no-store", credentials: "same-origin", redirect: "error",
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const code = data?.error?.code;
      if (response.status === 403) {
        micCsrfToken = null;
        micCsrfExpiry = 0;
      }
      if (["mdt_guest_credential_invalid", "mdt_room_credential_invalid", "mdt_room_not_found",
        "mdt_browser_binding_invalid"].includes(code)) showEnded();
      const error = new Error("The microphone request could not be completed.");
      error.status = response.status;
      error.code = code;
      throw error;
    }
    return { data };
  }

  async function enableMicrophone() {
    if (!micProjection || microphone || micLoad) return;
    microphoneButton.disabled = true;
    const generation = pollGeneration;
    micLoad = import("./mdt-guest-microphone.js");
    try {
      const { createMdtGuestMicrophone } = await micLoad;
      if (!isCurrent(generation) || !admitted || !micProjection) return;
      microphone = createMdtGuestMicrophone({
        button: microphoneButton, feedback: microphoneFeedback, sharedNames: sharedMicrophoneNames,
        route: (suffix) => base() + suffix, request: captureRequest,
        onActivityEnded: (sourceId) => {
          locallyEndedActivitySources.add(sourceId);
          const item = [...roomActivitySources.children].find((row) => row.dataset.sourceId === sourceId);
          if (item?.children[1]) item.children[1].textContent = "Activity unavailable";
        },
        onActivityStarted: (sourceId) => locallyEndedActivitySources.delete(sourceId),
      });
      microphone.refresh(micProjection);
      microphone.allow();
    } catch {
      if (isCurrent(generation) && micProjection) {
        microphoneFeedback.textContent = "This browser could not load the microphone controls.";
      }
    } finally {
      micLoad = null;
      microphoneButton.disabled = false;
    }
  }

  function requestFailure(response) {
    return response.status === 401 || response.status === 403 || response.status === 404 || response.status === 409;
  }

  function renderAgenda(entries) {
    const sorted = [...entries].sort((a, b) => a.position - b.position);
    agendaEntries = sorted;
    const signature = JSON.stringify(sorted);
    if (signature === agendaSignature) return;
    agendaSignature = signature;
    agendaNode.replaceChildren();
    agendaEmpty.hidden = sorted.length !== 0;
    for (const entry of sorted) {
      const item = document.createElement("li");
      item.className = "agenda-entry";
      item.dataset.patientId = entry.id;
      const name = document.createElement("div");
      name.className = "patient-name";
      name.textContent = String(entry.patient_name || "");
      item.append(name);

      const identifiers = [];
      if (entry.hospital_id) identifiers.push(`Hospital ID: ${entry.hospital_id}`);
      if (entry.nhs_number) identifiers.push(`NHS number: ${entry.nhs_number}`);
      if (entry.date_of_birth) identifiers.push(`Date of birth: ${entry.date_of_birth}`);
      if (identifiers.length) {
        const detail = document.createElement("p");
        detail.className = "patient-identifiers";
        detail.textContent = identifiers.join(" · ");
        item.append(detail);
      }
      if (uuidPattern.test(entry.id)) {
        const view = document.createElement("button");
        view.type = "button";
        view.className = "agenda-view";
        view.textContent = "View saved note";
        view.addEventListener("click", () => openDraftReview(entry, { following: false }));
        item.append(view);
      }
      agendaNode.append(item);
    }
    updateGuestNavigation();
  }

  function renderRoom(projection) {
    if (projection.room_status !== "open") {
      showEnded("The host has closed this meeting.");
      return;
    }
    joinPanel.hidden = true;
    waitingPanel.hidden = true;
    endedPanel.hidden = true;
    roomPanel.hidden = false;
    roomPanel.classList.add("is-admitted");
    prejoinIntro.hidden = true;
    root.classList.remove("guest-prejoin");
    root.classList.add("is-admitted");
    admitted = true;
    micProjection = { host_connected: projection.host_connected === true, capture_state: projection.capture_state,
      capture_epoch: projection.capture_epoch };
    microphone?.refresh(micProjection);
    syncActivityPolling();
    if (initialMicrophonePreference.checked) {
      initialMicrophonePreference.checked = false;
      void enableMicrophone();
    }
    const captureLabels = {
      idle: "capture not started",
      recording: "capture in progress",
      paused: "capture paused",
      stopped: "capture stopped",
    };
    const captureStatus = captureLabels[projection.capture_state] || "capture status unavailable";
    roomState.textContent = `${projection.host_connected ? "Host connected" : "Host disconnected"} · ${captureStatus}`;
    captureSummary.textContent = captureStatus;
    captureToolbar.dataset.captureState = projection.capture_state || "unknown";
    captureToolbar.dataset.hostConnected = String(projection.host_connected === true);
    const entries = Array.isArray(projection.agenda) ? projection.agenda : [];
    const selectedPatient = entries.find((entry) => entry.id === projection.selected_patient_id);
    let label = "";
    if (projection.selection_known === true) {
      if (selectedPatient) label = `Discussion selection: ${selectedPatient.patient_name}`;
      else if (projection.selected_patient_id === null) label = "No patient selected";
    }
    if (discussionSelection.textContent !== label) discussionSelection.textContent = label;
    discussionSelection.hidden = !label;
    discussionPatientId = projection.selection_known === true && selectedPatient ? selectedPatient.id : null;
    reviewFocusPatientId = projection.phase === "review" && entries.some((entry) => entry.id === projection.review_focus_patient_id)
      ? projection.review_focus_patient_id : null;
    const hostReviewPatient = hostReviewPatientId();
    discussionName.textContent = selectedPatient?.patient_name || (projection.selection_known ? "No patient selected" : "Discussion status unavailable");
    discussionLabel.textContent = selectedPatient ? "CURRENTLY DISCUSSING" : projection.selection_known ? "GENERAL DISCUSSION" : "DISCUSSION STATUS";
    discussionIdentifiers.textContent = selectedPatient ? patientIdentifiers(selectedPatient) : "";
    renderAgenda(entries);
    if (followDiscussion && hostReviewPatient) {
      const patient = entries.find((entry) => entry.id === hostReviewPatient);
      if (patient && viewedPatientId !== patient.id) openDraftReview(patient, { following: true });
      else if (patient && draftPatient === patient.id) {
        draftHeading.textContent = `Drafts for ${patient.patient_name}`;
        viewIdentifiers.textContent = patientIdentifiers(patient);
      }
    } else if (followDiscussion && !hostReviewPatient && viewedPatientId) {
      clearDraftReview();
      viewedPatientId = null;
      document.getElementById("note-empty").hidden = false;
    } else if (viewedPatientId && !entries.some((entry) => entry.id === viewedPatientId)) {
      clearDraftReview();
      viewedPatientId = null;
      followDiscussion = true;
      const current = entries.find((entry) => entry.id === hostReviewPatientId());
      if (current) openDraftReview(current, { following: true });
      else document.getElementById("note-empty").hidden = false;
    }
    updateGuestNavigation();
    if (draftPatient) {
      const reviewing = entries.find((entry) => entry.id === draftPatient);
      if (reviewing) {
        draftHeading.textContent = `Drafts for ${reviewing.patient_name}`;
        void refreshDraftVersions();
      } else clearDraftReview();
    }
    setStatus(projection.host_connected ? "You are admitted to the meeting." : "You remain admitted. The host is disconnected.", projection.host_connected ? "success" : "");
  }

  function renderActivitySources(rows, projection = {}) {
    if (!roomActivityStatus || !roomActivitySources) return;
    roomActivitySources.replaceChildren();
    const state = projection.capture_state || micProjection?.capture_state || "unknown";
    if (state !== "recording") {
      roomActivityStatus.textContent = state === "paused" ? "Recording paused." : state === "stopped"
        ? "Recording stopped." : "Microphone activity unavailable.";
      return;
    }
    if (!projection.enabled) {
      roomActivityStatus.textContent = "Microphone activity is unavailable.";
      return;
    }
    roomActivityStatus.textContent = rows.length ? "Microphones in this room:" : "No microphones are currently available.";
    for (const row of rows) {
      const item = document.createElement("li");
      item.className = "room-activity-source";
      item.dataset.sourceId = row.source_id;
      const label = document.createElement("strong");
      label.textContent = row.source_label;
      const status = document.createElement("span");
      if (locallyEndedActivitySources.has(row.source_id)) status.textContent = "Activity unavailable";
      else if (row.host_muted || row.participant_muted) status.textContent = "Microphone muted";
      else if (row.status !== "fresh" || typeof row.active !== "boolean") status.textContent = "Activity unavailable";
      else status.textContent = row.active ? "Speech detected" : "Quiet";
      item.append(label, status);
      if (row.roster_names.length) {
        const roster = document.createElement("span");
        roster.textContent = `Shared with: ${row.roster_names.join(", ")}`;
        item.append(roster);
      }
      roomActivitySources.append(item);
    }
  }

  function stopActivityPolling(message = "Microphone activity unavailable.") {
    activityPollKey = null;
    const old = activityPoller;
    activityPoller = null;
    old?.stop();
    renderActivitySources([], { capture_state: "unknown", enabled: false });
    if (roomActivityStatus) roomActivityStatus.textContent = message;
  }

  async function syncActivityPolling() {
    const eligible = !stopped && !networkPaused && admitted && !roomPanel.hidden
      && document.visibilityState === "visible" && micProjection?.host_connected
      && micProjection.capture_state === "recording";
    const key = eligible ? `${pollGeneration}:${micProjection.capture_epoch}:${micProjection.capture_state}` : null;
    if (!eligible) {
      stopActivityPolling(micProjection?.capture_state === "paused" ? "Recording paused."
        : micProjection?.capture_state === "stopped" ? "Recording stopped." : "Microphone activity unavailable.");
      return;
    }
    if (key === activityPollKey) return;
    stopActivityPolling();
    activityPollKey = key;
    const ticket = pollGeneration;
    const sourceEpoch = micProjection.capture_epoch;
    activityPollerModule ||= import("./mdt-activity-channel.js");
    try {
      const { createMdtActivityPoller } = await activityPollerModule;
      if (activityPollKey !== key || !isCurrent(ticket) || !admitted || !micProjection
          || micProjection.capture_epoch !== sourceEpoch) return;
      activityPoller = createMdtActivityPoller({
        expectedCaptureEpoch: sourceEpoch,
        path: `${base()}/speech-activity`, request: captureRequest,
        isCurrent: () => activityPollKey === key && isCurrent(ticket) && admitted && !roomPanel.hidden
          && document.visibilityState === "visible" && micProjection?.capture_epoch === sourceEpoch
          && micProjection?.capture_state === "recording",
        onSources: (rows, projection) => {
          if (activityPollKey === key) renderActivitySources(rows, projection);
        },
      });
      activityPoller.start();
    } catch {
      if (activityPollKey === key) renderActivitySources([], { capture_state: "recording", enabled: false });
    }
  }

  async function showWaiting(message = "The host will admit you when the meeting is ready.") {
    joinPanel.hidden = true;
    roomPanel.hidden = true;
    endedPanel.hidden = true;
    waitingPanel.hidden = false;
    roomPanel.classList.remove("is-admitted");
    root.classList.remove("is-admitted");
    waitingMessage.textContent = message;
    admitted = false;
    prejoinIntro.hidden = true;
    root.classList.remove("guest-prejoin");
    clearClinicalContent();
    setStatus(message.includes("restore") ? message : "Your request has been sent. Waiting for the host.");
  }

  function transientStatus(status) {
    return status === 429 || status >= 500;
  }

  function retryAfterMs(response) {
    const value = response.headers.get("Retry-After");
    if (!value) return 5000;
    const seconds = Number(value);
    const requested = Number.isFinite(seconds)
      ? seconds * 1000
      : Date.parse(value) - Date.now();
    if (!Number.isFinite(requested)) return 5000;
    return Math.min(15000, Math.max(1000, requested));
  }

  function scheduleRetry(generation, message, delay = retryDelay) {
    clearClinicalContent();
    setStatus(message, "error");
    schedulePoll(delay, generation);
    retryDelay = Math.min(retryDelay * 2, 15000);
  }

  async function getProjection(signal) {
    const response = await fetch(base(), {
      credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal,
    });
    const data = await response.json().catch(() => null);
    return { response, projection: response.ok ? data : null, errorCode: data?.error?.code };
  }

  async function pollRoom() {
    if (stopped || networkPaused) return;
    const generation = pollGeneration;
    const controller = new AbortController();
    pollController = controller;
    let timedOut = false;
    const deadline = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, 12000);
    try {
      let projectionResult;
      if (admitted) {
        projectionResult = await getProjection(controller.signal);
      } else {
        const waitingResponse = await fetch(`${base()}/waiting`, {
          credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal: controller.signal,
        });
        if (!isCurrent(generation)) return;
        if (waitingResponse.ok) {
          const waiting = await waitingResponse.json();
          if (!isCurrent(generation)) return;
          if (waiting.status === "waiting_for_host") {
            await showWaiting("Waiting for the host to restore access.");
            schedulePoll(2500, generation);
            return;
          }
          if (waiting.status === "waiting") {
            await showWaiting();
            schedulePoll(2500, generation);
            return;
          }
          if (waiting.status === "approved") {
            const token = await bootstrap(controller.signal);
            if (!isCurrent(generation)) return;
            const redeem = await fetch(`${base()}/redeem`, {
              method: "POST", credentials: "same-origin", cache: "no-store",
              headers: { Accept: "application/json", "X-CSRF-Token": token }, signal: controller.signal,
            });
            if (!isCurrent(generation)) return;
            if (redeem.ok) {
              redeemRaceRetries = 0;
              projectionResult = await getProjection(controller.signal);
            } else {
              // Another tab may have redeemed the shared waiting cookie first.
              projectionResult = await getProjection(controller.signal);
              if (!isCurrent(generation)) return;
              if (!projectionResult.response.ok) {
                if (transientStatus(redeem.status) || transientStatus(projectionResult.response.status)) {
                  scheduleRetry(generation, "Admission is being confirmed. Retrying…", redeem.status === 429 ? retryAfterMs(redeem) : undefined);
                  return;
                }
                if (redeem.status === 404 && redeemRaceRetries < 3) {
                  redeemRaceRetries += 1;
                  scheduleRetry(generation, "Admission is being confirmed. Retrying…", 1200);
                  return;
                }
                showEnded("Room access could not be confirmed. Ask the host for a new invitation.");
                return;
              }
            }
          }
        } else if (transientStatus(waitingResponse.status)) {
          scheduleRetry(generation, "The room is busy. Retrying…", waitingResponse.status === 429 ? retryAfterMs(waitingResponse) : undefined);
          return;
        } else {
          // A restored tab may already have an admitted cookie while the waiting
          // credential has been consumed in another tab.
          projectionResult = await getProjection(controller.signal);
          if (!isCurrent(generation)) return;
          if (!projectionResult.response.ok && transientStatus(projectionResult.response.status)) {
            scheduleRetry(generation, "The room is busy. Retrying…", projectionResult.response.status === 429 ? retryAfterMs(projectionResult.response) : undefined);
            return;
          }
          if (!projectionResult.response.ok && projectionResult.errorCode === "mdt_guest_suspended") {
            await showWaiting("Waiting for the host to restore access.");
            schedulePoll(2500, generation);
            return;
          }
          if (!projectionResult.response.ok) {
            showEnded();
            return;
          }
        }
      }

      if (!isCurrent(generation)) return;
      if (!projectionResult) {
        scheduleRetry(generation, "The room could not be refreshed. Retrying…");
        return;
      }
      if (!projectionResult.response.ok) {
        if (projectionResult.errorCode === "mdt_guest_suspended") {
          await showWaiting("Waiting for the host to restore access.");
          schedulePoll(2500, generation);
          return;
        }
        if (transientStatus(projectionResult.response.status)) {
          scheduleRetry(generation, projectionResult.response.status === 429 ? "The room is busy. Retrying…" : "The room could not be refreshed. Retrying…", projectionResult.response.status === 429 ? retryAfterMs(projectionResult.response) : undefined);
        } else if (requestFailure(projectionResult.response)) {
          showEnded();
        } else {
          scheduleRetry(generation, "The room could not be refreshed. Retrying…");
        }
        return;
      }
      retryDelay = 1500;
      renderRoom(projectionResult.projection);
      schedulePoll(4000, generation);
    } catch (_error) {
      if (!isCurrent(generation)) return;
      clearClinicalContent();
      scheduleRetry(generation, timedOut ? "The room is taking longer than expected. Retrying…" : "Connection lost. Reconnecting…");
    } finally {
      window.clearTimeout(deadline);
      if (pollController === controller) pollController = null;
    }
  }

  async function resumeExistingGrant() {
    const controller = new AbortController();
    const deadline = window.setTimeout(() => controller.abort(), 8000);
    let transient = false;
    try {
      const waitingResponse = await fetch(`${base()}/waiting`, {
        credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal: controller.signal,
      });
      if (waitingResponse.ok) {
        const waiting = await waitingResponse.json();
        if (waiting.status === "waiting" || waiting.status === "approved") {
          invitation = null;
          roomSessionActive = true;
          window.history.replaceState(null, "", `/mdt/room/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}`);
          await showWaiting();
          await pollRoom();
          return "resumed";
        }
      } else if (transientStatus(waitingResponse.status)) {
        transient = true;
      }
      const roomResponse = await fetch(base(), {
        credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal: controller.signal,
      });
      if (!roomResponse.ok) return transient || transientStatus(roomResponse.status) ? "transient" : null;
      const projection = await roomResponse.json();
      invitation = null;
      roomSessionActive = true;
      window.history.replaceState(null, "", `/mdt/room/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}`);
      renderRoom(projection);
      await pollRoom();
      return "resumed";
    } catch (_error) {
      return "transient";
    } finally {
      window.clearTimeout(deadline);
    }
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!validRoomIds() || !invitation) {
      showEnded("This invitation is missing or invalid. Ask the host for a new invitation.");
      return;
    }
    joinButton.disabled = true;
    try {
      if (!prejoinVerified) {
        const checked = await refreshPrejoin(pinInput.value.trim());
        if (checked !== "ready") return;
        // Verification reveals the minimum meeting details and role choices.
        // Let the guest make that selection before requesting admission.
        joinButton.disabled = false;
        return;
      }
      setStatus("Sending your request…");
      const token = await bootstrap();
      const response = await fetch(`${base()}/join`, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {
          Accept: "application/json", "Content-Type": "application/json",
          Authorization: `MDTInvite ${invitation}`, "X-CSRF-Token": token,
        },
        body: JSON.stringify({
          role_id: roleField.hidden ? null : roleSelect.value,
          display_name: nameInput.value.trim() || null,
          pin: pinInput.value.trim() || null,
        }),
      });
      if (!response.ok) {
        if (response.status === 404 || response.status === 409) {
          const existing = await resumeExistingGrant();
          if (existing === "resumed") return;
          if (existing === "transient") {
            setStatus("The join result is being checked. Try again shortly; your invitation is still available.", "error");
            return;
          }
        }
        if (transientStatus(response.status)) {
          setStatus(response.status === 429 ? "Too many join attempts. Wait a moment and try again." : "The join request could not be completed. Try again.", "error");
        } else if (requestFailure(response)) {
          invitation = null;
          showEnded("This invitation is invalid, expired, or no longer available. Ask the host for a new invitation.");
        } else {
          setStatus("The join request was not accepted. Check your name and try again.", "error");
        }
        return;
      }
      invitation = null;
      roomSessionActive = true;
      window.history.replaceState(null, "", `/mdt/room/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}`);
      await showWaiting();
      await pollRoom();
    } catch (_error) {
      setStatus("The secure room request could not be completed. Try again; your invitation is still available.", "error");
    } finally {
      joinButton.disabled = false;
    }
  });

  async function leaveRoom() {
    stopped = true;
    roomSessionActive = false;
    pollGeneration += 1;
    if (pollController) pollController.abort();
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
    if (prejoinRetryTimer !== null) window.clearTimeout(prejoinRetryTimer);
    prejoinRetryTimer = null;
    clearClinicalContent();
    joinPanel.hidden = true;
    waitingPanel.hidden = true;
    roomPanel.hidden = true;
    endedPanel.hidden = false;
    retryLeaveButton.hidden = true;
    document.getElementById("ended-copy").textContent = "Patient details have been cleared from this page.";
    setStatus("Leaving the meeting…");
    try {
      const token = await bootstrap();
      const response = await fetch(`${base()}/leave`, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { Accept: "application/json", "X-CSRF-Token": token },
      });
      if (!response.ok) throw new Error("Room exit was not confirmed.");
      document.getElementById("ended-copy").textContent = "You have left the meeting.";
      setStatus("You have left the meeting.");
    } catch (_error) {
      document.getElementById("ended-copy").textContent = "Room exit could not be confirmed. Retry leaving or ask the host to remove you.";
      retryLeaveButton.hidden = false;
      setStatus("Patient details are cleared. Room exit still needs confirmation.", "error");
    }
  }

  microphoneButton.addEventListener("click", () => {
    if (!microphone) void enableMicrophone();
  });
  document.querySelectorAll("[data-leave]").forEach((button) => button.addEventListener("click", leaveRoom));
  document.getElementById("close-draft-review").addEventListener("click", () => {
    clearDraftReview();
    viewedPatientId = null;
    document.getElementById("note-empty").hidden = false;
    updateGuestNavigation();
  });
  toggleAgenda.addEventListener("click", () => {
    const expanded = toggleAgenda.getAttribute("aria-expanded") === "true";
    toggleAgenda.setAttribute("aria-expanded", String(!expanded));
    toggleAgenda.textContent = expanded ? "Show agenda" : "Hide agenda";
    agendaPanel.hidden = expanded;
    document.getElementById("guest-reading-layout").classList.toggle("agenda-collapsed", expanded);
  });
  previousPatient.addEventListener("click", () => browsePatient(-1));
  nextPatient.addEventListener("click", () => browsePatient(1));
  returnToDiscussion.addEventListener("click", () => {
    followDiscussion = true;
    const current = agendaEntries.find((entry) => entry.id === hostReviewPatientId());
    if (current) openDraftReview(current, { following: true });
    else { clearDraftReview(); viewedPatientId = null; document.getElementById("note-empty").hidden = false; updateGuestNavigation(); }
  });
  olderDrafts.addEventListener("click", () => void refreshDraftVersions({ older: true }));
  draftVersion.addEventListener("change", () => {
    const version = draftVersions.get(draftVersion.value);
    if (version) void loadDraftBody(version, draftVersionKey(version));
  });
  retryLeaveButton.addEventListener("click", () => {
    retryLeaveButton.disabled = true;
    leaveRoom().finally(() => { retryLeaveButton.disabled = false; });
  });

  window.addEventListener("offline", pauseForNetworkLoss);
  window.addEventListener("online", () => {
    if (stopped || !networkPaused) return;
    networkPaused = false;
    retryDelay = 1500;
    setStatus("Connection restored. Reconnecting to the room…");
    pollRoom();
  });

  window.addEventListener("pagehide", () => {
    if (!roomSessionActive || stopped) return;
    pageHiddenForRestore = true;
    networkPaused = true;
    pollGeneration += 1;
    if (pollController) pollController.abort();
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
    clearClinicalContent();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && admitted && micProjection) void syncActivityPolling();
    else stopActivityPolling("Microphone activity is unavailable while this page is hidden.");
  });

  window.addEventListener("pageshow", () => {
    if (!pageHiddenForRestore || stopped) return;
    pageHiddenForRestore = false;
    networkPaused = false;
    retryDelay = 1500;
    setStatus("Reconnecting securely to the room…");
    pollRoom();
  });

  if (!validRoomIds() && !invitation) {
    showEnded("This invitation is missing or invalid. Ask the host for a new invitation.");
  } else if (transcriptId && meetingId && !invitation) {
    joinPanel.hidden = true;
    showWaiting();
    pollRoom();
  } else {
    joinButton.disabled = true;
    setStatus("Checking invitation…");
    void refreshPrejoin("");
  }
})();
