(() => {
  "use strict";

  const RESULT_LIMIT = 25;
  const CAPTURE_STATES = new Set(["idle", "recording", "paused", "stopped"]);

  function codePointCount(value) {
    let count = 0;
    for (const _character of value) count += 1;
    return count;
  }

  function utf16OffsetToCodePoints(value, offset) {
    if (!Number.isInteger(offset) || offset < 0 || offset > value.length) return null;
    let codeUnits = 0;
    let codePoints = 0;
    while (codeUnits < value.length) {
      if (codeUnits === offset) return codePoints;
      const first = value.charCodeAt(codeUnits);
      if (first >= 0xd800 && first <= 0xdbff && codeUnits + 1 < value.length) {
        const second = value.charCodeAt(codeUnits + 1);
        if (second >= 0xdc00 && second <= 0xdfff) {
          if (offset === codeUnits + 1) return null;
          codeUnits += 2;
          codePoints += 1;
          continue;
        }
      }
      codeUnits += 1;
      codePoints += 1;
    }
    return offset === value.length ? codePoints : null;
  }

  function codePointOffsetToUtf16(value, offset) {
    if (!Number.isInteger(offset) || offset < 0) return null;
    let codeUnits = 0;
    let codePoints = 0;
    for (const character of value) {
      if (codePoints === offset) return codeUnits;
      codeUnits += character.length;
      codePoints += 1;
    }
    return codePoints === offset ? codeUnits : null;
  }

  function validRanges(text, ranges) {
    if (!Array.isArray(ranges)) return false;
    const length = codePointCount(text);
    let expected = 0;
    for (const row of ranges) {
      if (!Number.isInteger(row?.start) || !Number.isInteger(row?.end)
          || row.start !== expected || row.end <= row.start || row.end > length) return false;
      if (!["assigned", "needs_assignment", "no_patient_selected", "not_patient_related"].includes(row.status)) return false;
      if ((row.status === "assigned") !== (typeof row.patient_id === "string")) return false;
      expected = row.end;
    }
    return expected === length || (length === 0 && ranges.length === 0);
  }

  function validTurnRanges(turns, text) {
    if (!Array.isArray(turns)) return [];
    const length = codePointCount(text);
    const valid = [];
    let previousEnd = 0;
    for (const row of turns) {
      if (!Number.isInteger(row?.start) || !Number.isInteger(row?.end)
          || row.start < previousEnd || row.end <= row.start || row.end > length) return [];
      valid.push({ start: row.start, end: row.end });
      previousEnd = row.end;
    }
    return valid;
  }

  function validSpeakerId(value) {
    return typeof value === "string" && codePointCount(value) > 0 && codePointCount(value) <= 64
      && value.trim() === value
      && !Array.from(value).some((character) => {
        const codePoint = character.codePointAt(0);
        return codePoint <= 0x1f || (codePoint >= 0x7f && codePoint <= 0x9f)
          || (codePoint >= 0xd800 && codePoint <= 0xdfff) || codePoint === 0xfeff
          || (codePoint >= 0x202a && codePoint <= 0x202e)
          || (codePoint >= 0x2066 && codePoint <= 0x2069);
      });
  }

  function isUuid(value) {
    return typeof value === "string"
      && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
  }

  function speakerLabelsForPart(data, part, expectedTurns) {
    const scope = data?.speaker_scope;
    const sourceId = typeof part?.source_id === "string" ? part.source_id.toLowerCase() : "";
    if (!scope || scope.kind !== "receipt" || !isUuid(scope.receipt_id)
        || !isUuid(scope.source_id) || !sourceId || scope.source_id.toLowerCase() !== sourceId
        || !Number.isSafeInteger(part?.capture_epoch) || scope.capture_epoch !== part.capture_epoch
        || !Number.isSafeInteger(scope.capture_epoch) || scope.capture_epoch < 1
        || !Array.isArray(data.speaker_turns) || data.speaker_turns.length !== expectedTurns.length) return [];
    const labels = [];
    for (let index = 0; index < expectedTurns.length; index += 1) {
      const expected = expectedTurns[index];
      const supplied = data.speaker_turns[index];
      if (!Number.isSafeInteger(supplied?.start) || !Number.isSafeInteger(supplied?.end)
          || supplied.start !== expected.start || supplied.end !== expected.end
          || (supplied.speaker_id !== null && !validSpeakerId(supplied.speaker_id))) return [];
      labels.push(supplied.speaker_id);
    }
    return labels;
  }

  function speakerAttributionForPart(data, part, expectedTurns, originalLabels) {
    const scope = data?.attribution_scope;
    const speakerScope = data?.speaker_scope;
    if (!Number.isSafeInteger(data?.attribution_revision) || data.attribution_revision < 0
        || !scope || scope.kind !== "receipt" || !isUuid(scope.receipt_id)
        || !isUuid(scope.source_id) || scope.source_id.toLowerCase() !== String(part?.source_id).toLowerCase()
        || !Number.isSafeInteger(scope.capture_epoch) || scope.capture_epoch < 1
        || !Number.isSafeInteger(part?.capture_epoch) || part.capture_epoch < 1
        || scope.capture_epoch !== part.capture_epoch || !Array.isArray(data.roster_choices)
        || data.roster_choices.length > 64 || !Array.isArray(data.speaker_mappings)
        || data.speaker_mappings.length > expectedTurns.length || data.speaker_mappings.length > 100_000
        || !Array.isArray(data.speaker_turns)
        || data.speaker_turns.length !== expectedTurns.length) return null;
    if (speakerScope && (speakerScope.kind !== "receipt" || speakerScope.receipt_id !== scope.receipt_id
        || speakerScope.source_id !== scope.source_id || speakerScope.capture_epoch !== scope.capture_epoch)) return null;
    const choices = new Map();
    for (const choice of data.roster_choices) {
      if (!isUuid(choice?.roster_entry_id) || typeof choice.display_name !== "string"
          || !choice.display_name.trim() || codePointCount(choice.display_name) > 240
          || choice.display_name.trim() !== choice.display_name || choices.has(choice.roster_entry_id)) return null;
      if ((choice.role !== null && (typeof choice.role !== "string" || !choice.role.trim() || codePointCount(choice.role) > 80))
          || (choice.name !== null && (typeof choice.name !== "string" || !choice.name.trim() || codePointCount(choice.name) > 120))) return null;
      choices.set(choice.roster_entry_id, {
        displayName: choice.display_name,
        role: choice.role ?? null,
        name: choice.name ?? null,
      });
    }
    const mappings = new Map();
    for (const mapping of data.speaker_mappings) {
      if (!validSpeakerId(mapping?.speaker_id) || !choices.has(mapping.roster_entry_id)
          || mappings.has(mapping.speaker_id)) return null;
      mappings.set(mapping.speaker_id, mapping.roster_entry_id);
    }
    const turns = [];
    for (let index = 0; index < expectedTurns.length; index += 1) {
      const expected = expectedTurns[index];
      const turn = data.speaker_turns[index];
      const original = turn?.speaker_id;
      if (!Number.isSafeInteger(turn?.start) || !Number.isSafeInteger(turn?.end)
          || turn.start !== expected.start || turn.end !== expected.end
          || (original !== null && !validSpeakerId(original))
          || (originalLabels.length && original !== originalLabels[index])
          || (!originalLabels.length && original !== null)) return null;
      const effectiveId = turn.effective_roster_entry_id;
      const effectiveName = turn.effective_display_name;
      const effectiveRole = turn.effective_role ?? null;
      const effectivePersonName = turn.effective_name ?? null;
      if ((effectiveRole !== null && (typeof effectiveRole !== "string" || !effectiveRole.trim() || codePointCount(effectiveRole) > 80))
          || (effectivePersonName !== null && (typeof effectivePersonName !== "string" || !effectivePersonName.trim() || codePointCount(effectivePersonName) > 120))) return null;
      if (effectiveId === null) {
        if (effectiveName !== null || effectiveRole !== null || effectivePersonName !== null || turn.attribution_kind !== "unassigned") return null;
      } else {
        const choice = choices.get(effectiveId);
        if (!choice || effectiveName !== choice.displayName || effectiveRole !== choice.role
            || effectivePersonName !== choice.name || !["mapping", "override"].includes(turn.attribution_kind)
            || (turn.attribution_kind === "mapping" && (original === null || mappings.get(original) !== effectiveId))) return null;
      }
      turns.push({ speakerId: original, effectiveId, effectiveName, effectiveRole, effectivePersonName, kind: turn.attribution_kind });
    }
    return { revision: data.attribution_revision, scope: { ...scope }, choices, mappings, turns };
  }

  function mountMdtTranscriptReview(container, options) {
    if (!(container instanceof Element) || !options || typeof options.request !== "function") {
      throw new TypeError("Transcript review needs a container and the authenticated request helper");
    }
    const transcriptId = String(options.transcriptId || "");
    const meetingId = String(options.meetingId || "");
    if (!transcriptId || !meetingId) throw new TypeError("Transcript review needs a selected meeting");

    const $ = (selector) => container.querySelector(selector);
    const nodes = {
      open: $("[data-review-open]"), panel: $("[data-review-panel]"), close: $("[data-review-close]"),
      closePart: $("[data-review-close-part]"), status: $("[data-review-status]"), parts: $("[data-review-parts]"),
      partsEmpty: $("[data-review-parts-empty]"), more: $("[data-review-more]"), detail: $("[data-review-detail]"),
      placeholder: $("[data-review-placeholder]"), partHeading: $("[data-review-part-heading]"),
      partMeta: $("[data-review-part-meta]"), selection: $("[data-review-selection]"), text: $("[data-review-text]"),
      whole: $("[data-review-whole]"), assignment: $("[data-review-assignment]"), patient: $("[data-review-patient]"),
      assign: $("[data-review-assign]"), needs: $("[data-review-needs]"), exclude: $("[data-review-exclude]"),
      ranges: $("[data-review-ranges]"),
      deleteContext: $("[data-review-delete-context]"),
      deleteContextTitle: $("[data-review-delete-context-title]"),
      deleteContextCopy: $("[data-review-delete-context-copy]"),
      deleteSelectionCount: $("[data-review-delete-selection-count]"),
      deleteAdd: $("[data-review-delete-add]"),
      deleteRemove: $("[data-review-delete-remove]"),
      deleteCancel: $("[data-review-delete-cancel]"),
      deleteAssertExclusive: $("[data-review-delete-assert-exclusive]"),
      deleteReviewShared: $("[data-review-delete-review-shared]"),
      deleteSelected: $("[data-review-delete-selected]"),
      deleteConfirm: $("[data-review-delete-confirm]"),
      deleteConfirmTitle: $("[data-review-delete-confirm-title]"),
      deleteConfirmCopy: $("[data-review-delete-confirm-copy]"),
      deleteAudioParts: $("[data-review-delete-audio-parts]"),
      deleteAudioWarning: $("[data-review-delete-audio-warning]"),
      deleteConfirmButton: $("[data-review-delete-confirm-button]"),
      deleteConfirmCancel: $("[data-review-delete-confirm-cancel]"),
    };
    if (Object.entries(nodes).some(([key, node]) => !node && !key.startsWith("delete"))) {
      throw new Error("Transcript review markup is incomplete");
    }

    const basePath = `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}/transcript-results`;
    let mounted = true;
    let panelOpen = false;
    let epoch = readEpoch();
    let generation = 0;
    let listGeneration = 0;
    let detailGeneration = 0;
    let activeResultId = "";
    let activeText = "";
    let activeTextNode = null;
    let activePart = null;
    let activeRevision = 0;
    let activeRanges = [];
    let turnRanges = [];
    let speakerTurnLabels = [];
    let speakerAttribution = null;
    let attributionViewGeneration = 0;
    let selectedRange = null;
    let parts = [];
    let nextCursor = null;
    let resultRequestBusy = false;
    const controllers = new Set();
    const deletionUi = Boolean(nodes.deleteContext && nodes.deleteContextTitle && nodes.deleteContextCopy
      && nodes.deleteSelectionCount && nodes.deleteAdd && nodes.deleteRemove && nodes.deleteCancel
      && nodes.deleteAssertExclusive && nodes.deleteReviewShared
      && nodes.deleteSelected && nodes.deleteConfirm && nodes.deleteConfirmTitle && nodes.deleteConfirmCopy
      && nodes.deleteAudioParts && nodes.deleteAudioWarning && nodes.deleteConfirmButton && nodes.deleteConfirmCancel);
    let sourceFilterId = null;
    let deletionContext = null;
    let deletionSelections = new Map();
    let deletionViewGeneration = 0;
    let deletionRequiresReload = false;
    let pendingDeletionConfirmation = null;
    let participantDeletionPending = false;

    function readEpoch() {
      const value = options.getControllerEpoch?.();
      return Number.isSafeInteger(value) && value > 0 ? value : null;
    }

    function setStatus(message, tone = "") {
      nodes.status.textContent = message;
      nodes.status.dataset.tone = tone;
    }

    function roomGeneration() {
      try { return options.getRoomGeneration?.() ?? null; } catch { return null; }
    }

    function clearDeleteConfirmation({ releaseParticipant = false } = {}) {
      if (!deletionUi) return;
      nodes.deleteConfirm.hidden = true;
      nodes.deleteAudioParts.replaceChildren();
      nodes.deleteAudioParts.hidden = true;
      nodes.deleteAudioWarning.hidden = true;
      pendingDeletionConfirmation = null;
      if (mounted && panelOpen) renderParts();
      if (releaseParticipant && participantDeletionPending) {
        participantDeletionPending = false;
        void options.onParticipantDeletionFinish?.({
          participantId: deletionContext?.participantId || null, sent: true, completed: false,
        });
      }
    }

    function clearDeletionContext({ clearSelections = true } = {}) {
      clearDeleteConfirmation({ releaseParticipant: true });
      deletionContext = null;
      sourceFilterId = null;
      deletionViewGeneration += 1;
      if (clearSelections) deletionSelections = new Map();
      deletionRequiresReload = false;
      if (deletionUi) {
        nodes.deleteContext.hidden = true;
        nodes.deleteSelected.hidden = true;
        nodes.deleteRemove.hidden = true;
        nodes.deleteAdd.disabled = true;
      }
    }

    function renderDeletionSelections() {
      if (!deletionUi || !deletionContext) return;
      let rangeCount = 0;
      for (const row of deletionSelections.values()) rangeCount += row.ranges.length;
      nodes.deleteSelectionCount.textContent = rangeCount
        ? `${rangeCount} text selection${rangeCount === 1 ? "" : "s"} queued for ${deletionContext.displayName}.`
        : "No transcript selections queued yet.";
      nodes.deleteRemove.disabled = !rangeCount || resultRequestBusy || deletionRequiresReload;
    }

    function renderDeletionContext() {
      if (!deletionUi) return;
      const active = Boolean(deletionContext);
      nodes.deleteContext.hidden = !active;
      nodes.deleteSelected.hidden = active;
      if (!active) return;
      nodes.deleteContextTitle.textContent = deletionContext.exclusive
        ? `Remove ${deletionContext.displayName} and delete their contribution`
        : `Select ${deletionContext.displayName}’s speech to delete`;
      nodes.deleteContextCopy.textContent = deletionContext.exclusive
        ? "You confirmed this microphone was used only by this participant. Confirm the irreversible removal below. Completed drafts remain available with a warning."
        : deletionContext.ownershipUncertain
          ? "The source record does not establish who else may have used this microphone. Choose whether it was used only by this participant, or review speech from this microphone to select ranges. Cancel leaves the participant and contribution unchanged."
        : "Choose saved transcript ranges from this microphone, then remove room access and delete those selections together. Speaker labels do not identify attendees. Completed drafts remain available with a warning.";
      nodes.deleteAdd.hidden = deletionContext.exclusive;
      nodes.deleteRemove.hidden = deletionContext.exclusive;
      nodes.deleteAssertExclusive.hidden = !deletionContext.ownershipUncertain;
      nodes.deleteReviewShared.hidden = !deletionContext.ownershipUncertain;
      nodes.deleteCancel.hidden = false;
      renderDeletionSelections();
      if (deletionContext.exclusive && !pendingDeletionConfirmation) {
        nodes.deleteSelectionCount.textContent = "All saved speech from this microphone will be deleted. A source with other declared attendees cannot be deleted this way.";
      }
    }

    function confirmationMessage(snapshot, audioCoverage = null) {
      if (audioCoverage?.items?.length) {
        const audioParts = audioCoverage.items;
        nodes.deleteConfirmTitle.textContent = "Confirm deletion of wider audio parts";
        const additional = audioCoverage.additionalPartCount;
        nodes.deleteConfirmCopy.textContent = `The selected speech overlaps ${audioParts.length}${additional ? ` listed plus ${additional} additional` : ""} whole audio part${audioParts.length + additional === 1 ? "" : "s"}. Deleting them may also delete another voice from the retained audio. Other independently attributed transcript text will be preserved. Completed drafts will remain and show a warning.`;
        nodes.deleteAudioParts.replaceChildren();
        for (const part of audioParts) {
          const item = document.createElement("li");
          const seconds = part.sample_count / part.sample_rate;
          item.textContent = `Source ${part.source_id.slice(0, 8)} · capture ${part.capture_epoch} · part ${part.sequence_no} · ${seconds.toFixed(1)} seconds`;
          nodes.deleteAudioParts.append(item);
        }
        nodes.deleteAudioParts.hidden = false;
        nodes.deleteAudioWarning.hidden = false;
        nodes.deleteConfirmButton.textContent = "Delete speech and whole audio parts";
        return;
      }
      nodes.deleteConfirmTitle.textContent = snapshot.exclusive
        ? "Confirm exclusive microphone deletion" : "Confirm contribution deletion";
      nodes.deleteConfirmCopy.textContent = snapshot.exclusive
        ? `Remove ${snapshot.displayName}’s room access and delete the contribution from this microphone, based on your confirmation that it was used only by this participant? This cannot be undone. Completed drafts remain available with a warning.`
        : `Permanently delete ${snapshot.rangeCount} selected speech range${snapshot.rangeCount === 1 ? "" : "s"}${snapshot.participantId ? ` and remove ${snapshot.displayName}’s room access` : ""}? Completed drafts remain available with a warning.`;
      nodes.deleteAudioParts.replaceChildren();
      nodes.deleteAudioParts.hidden = true;
      nodes.deleteAudioWarning.hidden = true;
      nodes.deleteConfirmButton.textContent = snapshot.exclusive
        ? "Remove and delete contribution" : snapshot.participantId
          ? "Remove and delete selected speech" : "Delete selected speech";
    }

    function validDeletionSnapshot(snapshot) {
      if (!mounted || !snapshot || snapshot.generation !== generation
          || snapshot.transcriptId !== transcriptId || snapshot.meetingId !== meetingId
          || snapshot.controllerEpoch !== readEpoch() || snapshot.roomGeneration !== roomGeneration()
          || (snapshot.participantId && snapshot.sourceId !== sourceFilterId)
          || snapshot.viewGeneration !== deletionViewGeneration) return false;
      if (snapshot.participantId && (deletionContext?.participantId !== snapshot.participantId
          || deletionContext?.sourceId !== snapshot.sourceId)) return false;
      return snapshot.selections.every((row) => {
        const part = parts.find((item) => item.result_id === row.result_id);
        return part && part.source_id === row.source_id && part.capture_epoch === row.capture_epoch;
      });
    }

    function currentDeletionOperation(snapshot) {
      return mounted && snapshot && snapshot.generation === generation
        && snapshot.transcriptId === transcriptId && snapshot.meetingId === meetingId
        && snapshot.controllerEpoch === readEpoch() && snapshot.roomGeneration === roomGeneration();
    }

    function normalizeAffectedAudioParts(details, snapshot) {
      const items = details?.affected_audio_parts;
      if (!Array.isArray(items) || !items.length || items.length > 100) return null;
      const sources = new Set(snapshot.selections.map((item) => item.source_id));
      if (snapshot.exclusive && snapshot.sourceId) sources.add(snapshot.sourceId);
      const normalized = [];
      for (const item of items) {
        if (!isUuid(item?.receipt_id) || !isUuid(item?.source_id) || !sources.has(item.source_id)
            || !Number.isSafeInteger(item.capture_epoch) || item.capture_epoch < 1
            || !Number.isSafeInteger(item.sequence_no) || item.sequence_no < 0
            || !Number.isSafeInteger(item.sample_count) || item.sample_count < 1 || item.sample_count > 480_000
            || !Number.isSafeInteger(item.sample_rate) || item.sample_rate !== 16_000) return null;
        normalized.push({ receipt_id: item.receipt_id, source_id: item.source_id,
          capture_epoch: item.capture_epoch, sequence_no: item.sequence_no,
          sample_count: item.sample_count, sample_rate: item.sample_rate });
      }
      const additionalPartCount = details.additional_part_count ?? 0;
      if (!Number.isSafeInteger(additionalPartCount) || additionalPartCount < 0 || additionalPartCount > 1_000) return null;
      return { items: normalized, additionalPartCount };
    }

    function deletionSnapshot({ exclusive = false, participantId = null, displayName = "" } = {}) {
      const selections = exclusive ? [] : deletionContext
        ? [...deletionSelections.values()].map((row) => ({
          result_id: row.result_id, expected_revision: row.expected_revision,
          capture_epoch: row.capture_epoch, source_id: row.source_id,
          ranges: row.ranges.map((range) => ({ ...range })),
        }))
        : activeResultId && selectedRange && activePart ? [{
          result_id: activeResultId, expected_revision: activeRevision,
          capture_epoch: activePart.capture_epoch, source_id: activePart.source_id,
          ranges: [{ ...selectedRange }],
        }] : [];
      if (exclusive && (!isUuid(participantId) || !isUuid(sourceFilterId))) return null;
      if (!exclusive && (!selections.length || selections.some((row) => !isUuid(row.result_id)
          || !Number.isSafeInteger(row.expected_revision) || !Number.isSafeInteger(row.capture_epoch)
          || !isUuid(row.source_id) || (deletionContext && row.source_id !== sourceFilterId)
          || !row.ranges.length || row.ranges.some((range) => !Number.isSafeInteger(range.start)
            || !Number.isSafeInteger(range.end) || range.start < 0 || range.end <= range.start)))) return null;
      if (selections.length > 50 || selections.some((row) => row.ranges.length > 100)) return null;
      const id = window.crypto?.randomUUID?.();
      if (!isUuid(id)) return null;
      return {
        generation, transcriptId, meetingId, controllerEpoch: readEpoch(),
        roomGeneration: roomGeneration(), sourceId: deletionContext ? sourceFilterId : selections[0]?.source_id || null,
        viewGeneration: deletionViewGeneration, exclusive,
        participantId: participantId || deletionContext?.participantId || null,
        displayName: displayName || deletionContext?.displayName || "", requestId: id, selections,
        rangeCount: selections.reduce((count, row) => count + row.ranges.length, 0),
      };
    }

    function showDeletionConfirmation(snapshot, audioParts = null) {
      if (!deletionUi || !validDeletionSnapshot(snapshot)) {
        setStatus("The room or transcript selection changed. Reload it before deleting speech.", "error");
        return false;
      }
      pendingDeletionConfirmation = { snapshot, audioParts };
      confirmationMessage(snapshot, audioParts);
      nodes.deleteConfirm.hidden = false;
      renderParts();
      nodes.deleteConfirmButton.focus();
      return true;
    }

    function makeRequestController() {
      const controller = new AbortController();
      controllers.add(controller);
      return controller;
    }

    function abortRequests() {
      for (const controller of controllers) controller.abort();
      controllers.clear();
    }

    function clearPart() {
      detailGeneration += 1;
      attributionViewGeneration += 1;
      activeResultId = "";
      activeText = "";
      activeTextNode = null;
      activePart = null;
      speakerAttribution = null;
      activeRevision = 0;
      activeRanges = [];
      turnRanges = [];
      speakerTurnLabels = [];
      selectedRange = null;
      nodes.partHeading.textContent = "";
      nodes.partMeta.textContent = "";
      nodes.text.replaceChildren();
      container.querySelector("[data-review-turns]")?.remove();
      nodes.ranges.replaceChildren();
      nodes.detail.hidden = true;
      nodes.placeholder.hidden = false;
      nodes.whole.disabled = true;
      nodes.assignment.disabled = true;
      nodes.selection.textContent = "Choose a part to read its saved speech.";
      updateActionState();
    }

    function clearReview(message = "") {
      generation += 1;
      listGeneration += 1;
      resultRequestBusy = false;
      abortRequests();
      clearDeletionContext();
      clearPart();
      parts = [];
      nextCursor = null;
      nodes.parts.replaceChildren();
      nodes.partsEmpty.hidden = false;
      nodes.partsEmpty.textContent = "Open transcript review to load saved speech.";
      nodes.more.hidden = true;
      nodes.panel.hidden = true;
      panelOpen = false;
      nodes.open.hidden = false;
      if (message) setStatus(message);
    }

    function syncEpoch() {
      const currentEpoch = readEpoch();
      if (currentEpoch !== epoch) {
        epoch = currentEpoch;
        clearReview("Host control changed. Open transcript review again to reload saved speech.");
      }
      return currentEpoch;
    }

    function current(ticket, expectedEpoch) {
      if (!mounted || ticket !== generation) return false;
      if (readEpoch() !== epoch) {
        syncEpoch();
        return false;
      }
      return expectedEpoch === epoch;
    }

    function agendaRows() {
      const rows = options.getAgendaRows?.();
      return Array.isArray(rows) ? rows.filter((row) => typeof row?.id === "string" && typeof row?.patient_name === "string") : [];
    }

    function controlState() {
      const captureState = options.getCaptureState?.();
      const selection = options.getSelection?.();
      const knownSelection = selection && selection.selection_known === true;
      const selectedPatientId = knownSelection && typeof selection.selected_patient_id === "string"
        ? selection.selected_patient_id : null;
      const hasController = readEpoch() !== null;
      const closedOwner = options.isClosedRoom?.() === true;
      const authoritative = CAPTURE_STATES.has(captureState)
        && (captureState !== "recording" || knownSelection);
      return { captureState, knownSelection, selectedPatientId, hasController, closedOwner,
        editable: (hasController && authoritative) || closedOwner };
    }

    function updatePatientChoices() {
      const previous = nodes.patient.value;
      const state = controlState();
      const rows = agendaRows();
      nodes.patient.replaceChildren();
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Choose a patient";
      nodes.patient.append(placeholder);
      for (const row of rows) {
        if (state.captureState === "recording" && state.selectedPatientId && row.id !== state.selectedPatientId) continue;
        const option = document.createElement("option");
        option.value = row.id;
        option.textContent = row.patient_name;
        nodes.patient.append(option);
      }
      if ([...nodes.patient.options].some((option) => option.value === previous)) nodes.patient.value = previous;
    }

    function updateActionState() {
      if (!mounted) return;
      updatePatientChoices();
      const state = controlState();
      const confirmationOpen = deletionUi && !nodes.deleteConfirm.hidden;
      nodes.assignment.disabled = !state.editable || Boolean(confirmationOpen);
      nodes.assign.disabled = resultRequestBusy || Boolean(confirmationOpen) || !assignmentAllowed("assigned", state, nodes.patient.value);
      nodes.needs.disabled = resultRequestBusy || Boolean(confirmationOpen) || !assignmentAllowed("needs_assignment", state);
      nodes.exclude.disabled = resultRequestBusy || Boolean(confirmationOpen) || !assignmentAllowed("not_patient_related", state);
      nodes.whole.disabled = !activeText.length || Boolean(confirmationOpen);
      container.querySelectorAll?.("[data-speaker-attribution-control]").forEach((control) => {
        control.disabled = resultRequestBusy || Boolean(confirmationOpen) || !state.editable || !speakerAttribution;
      });
      container.querySelectorAll?.("[data-speaker-roster-add-control]").forEach((control) => {
        control.disabled = resultRequestBusy || Boolean(confirmationOpen) || !state.editable || !speakerAttribution
          || speakerAttribution.choices.size >= 64 || deletionRequiresReload;
      });
      if (deletionUi) {
        const canDelete = state.hasController && Boolean(activeResultId && selectedRange && activePart)
          && !resultRequestBusy && !deletionRequiresReload && nodes.deleteConfirm.hidden;
        nodes.deleteSelected.hidden = Boolean(deletionContext);
        nodes.deleteSelected.disabled = !canDelete;
        nodes.deleteAdd.hidden = !deletionContext || Boolean(deletionContext.exclusive);
        nodes.deleteAdd.disabled = !deletionContext || Boolean(deletionContext.exclusive)
          || !canDelete || activePart?.source_id !== deletionContext?.sourceId;
        nodes.deleteRemove.hidden = !deletionContext || Boolean(deletionContext.exclusive);
        nodes.deleteRemove.disabled = !deletionContext || Boolean(deletionContext.exclusive)
          || deletionSelections.size === 0 || resultRequestBusy || deletionRequiresReload || !nodes.deleteConfirm.hidden;
        if (deletionContext) nodes.deleteCancel.disabled = resultRequestBusy;
      }
      if (!state.editable && activeResultId) {
        nodes.selection.textContent = "Assignment changes are unavailable until host control and capture state are known.";
      }
    }

    function addSelectedDeletionRange() {
      if (!deletionContext || deletionContext.exclusive || !selectedRange || !activeResultId || !activePart
          || activePart.source_id !== deletionContext.sourceId || deletionRequiresReload || resultRequestBusy) return;
      const existing = deletionSelections.get(activeResultId) || {
        result_id: activeResultId, expected_revision: activeRevision,
        capture_epoch: activePart.capture_epoch, source_id: activePart.source_id, ranges: [],
      };
      if (existing.expected_revision !== activeRevision || existing.capture_epoch !== activePart.capture_epoch
          || existing.ranges.some((range) => range.start < selectedRange.end && range.end > selectedRange.start)) {
        setStatus("This part changed or the selected speech overlaps an earlier selection. Reload the part and review the selections.", "error");
        return;
      }
      existing.ranges.push({ ...selectedRange });
      existing.ranges.sort((left, right) => left.start - right.start);
      deletionSelections.set(activeResultId, existing);
      selectedRange = null;
      window.getSelection()?.removeAllRanges();
      nodes.selection.textContent = "Speech added to the removal selection. You can open another part from this microphone.";
      renderDeletionSelections();
      updateActionState();
    }

    function selectedDeletionSnapshot() {
      const snapshot = deletionSnapshot();
      if (!snapshot || !snapshot.selections.length) {
        setStatus("Select speech from this microphone before removing the participant.", "error");
        return null;
      }
      return snapshot;
    }

    function beginSelectedDeletion() {
      if (deletionRequiresReload) {
        setStatus("Reload the transcript part before selecting speech for deletion.", "error");
        return;
      }
      const snapshot = deletionSnapshot();
      if (!snapshot || !snapshot.selections.length) return;
      showDeletionConfirmation(snapshot);
    }

    function beginParticipantDeletion() {
      if (!deletionContext || resultRequestBusy || deletionRequiresReload) return;
      const snapshot = deletionContext.exclusive
        ? deletionSnapshot({ exclusive: true, participantId: deletionContext.participantId,
          displayName: deletionContext.displayName })
        : selectedDeletionSnapshot();
      if (!snapshot) return;
      showDeletionConfirmation(snapshot);
    }

    function deletionResponseValid(data) {
      return data && isUuid(data.operation_id) && typeof data.replayed === "boolean"
        && Array.isArray(data.result_revisions)
        && data.result_revisions.every((row) => isUuid(row?.result_id)
          && Number.isSafeInteger(row.revision) && row.revision >= 1)
        && Number.isSafeInteger(data.warning_count) && data.warning_count >= 0
        && typeof data.cleanup_pending === "boolean";
    }

    async function submitDeletionConfirmation() {
      const pending = pendingDeletionConfirmation;
      if (!pending || resultRequestBusy) return;
      const snapshot = pending.snapshot;
      if (!validDeletionSnapshot(snapshot)) {
        clearDeleteConfirmation();
        setStatus("The room or transcript selection changed. Reload it before deleting speech.", "error");
        return;
      }
      if (snapshot.participantId && !participantDeletionPending) {
        const accepted = options.onParticipantDeletionStart?.({
          participantId: snapshot.participantId, sourceId: snapshot.sourceId,
        });
        if (accepted === false) {
          setStatus("Another participant action is in progress. Try again when it finishes.", "error");
          return;
        }
        participantDeletionPending = true;
      }

      const confirmWiderAudio = Boolean(pending.audioParts?.items?.length);
      const selections = snapshot.selections.map((row) => ({
        result_id: row.result_id, expected_revision: row.expected_revision,
        ranges: row.ranges.map((range) => ({ start: range.start, end: range.end })),
      }));
      const body = {
        request_id: snapshot.requestId,
        selections,
        remove_waiting_entry_id: snapshot.participantId,
        delete_exclusive_source: snapshot.exclusive,
        confirm_wider_audio: confirmWiderAudio,
      };
      const path = `/api/v1/mdt/meetings/${encodeURIComponent(snapshot.transcriptId)}/${encodeURIComponent(snapshot.meetingId)}/contribution-deletions`;
      const controller = makeRequestController();
      resultRequestBusy = true;
      nodes.deleteConfirmButton.disabled = true;
      nodes.deleteConfirmCancel.disabled = true;
      renderParts();
      updateActionState();
      setStatus("Deleting the selected contribution…");
      let awaitingAudioConfirmation = false;
      let completed = false;
      let refreshAfterDeletion = false;
      let uncertain = false;
      try {
        const { data } = await options.request(path, {
          method: "POST",
          headers: { "X-MDT-Controller-Epoch": String(snapshot.controllerEpoch) },
          body: JSON.stringify(body), signal: controller.signal,
        });
        if (!validDeletionSnapshot(snapshot)) return;
        if (!deletionResponseValid(data)) throw new Error("The deletion response was invalid. Reload the transcript before continuing.");
        completed = true;
        refreshAfterDeletion = true;
        clearDeleteConfirmation();
        selectedRange = null;
        window.getSelection()?.removeAllRanges();
        if (snapshot.participantId) {
          participantDeletionPending = false;
          clearDeletionContext({ clearSelections: true });
          await options.onParticipantDeletionFinish?.({
            participantId: snapshot.participantId, sent: true, completed: true,
          });
          if (!currentDeletionOperation(snapshot)) return;
        } else {
          deletionSelections = new Map();
        }
        await options.onDeletionComplete?.({ operationId: data.operation_id, resultRevisions: data.result_revisions });
        if (!currentDeletionOperation(snapshot)) return;
        const warning = data.warning_count > 0 ? " Affected saved drafts show a contribution-deletion warning." : "";
        setStatus(`Contribution deleted.${warning}${data.cleanup_pending ? " Audio cleanup is pending." : ""}`, "success");
      } catch (error) {
        if (!current(snapshot.generation, snapshot.controllerEpoch) || !validDeletionSnapshot(snapshot)) return;
        if (error.code === "mdt_deletion_audio_confirmation_required") {
          const audioParts = normalizeAffectedAudioParts(error.details, snapshot);
          if (audioParts) {
            awaitingAudioConfirmation = true;
            pendingDeletionConfirmation = { snapshot, audioParts };
            confirmationMessage(snapshot, audioParts);
            nodes.deleteConfirm.hidden = false;
            renderParts();
            nodes.deleteConfirmButton.disabled = false;
            nodes.deleteConfirmCancel.disabled = false;
            setStatus("Review the whole audio parts and confirm again to continue.", "error");
            return;
          }
          uncertain = true;
          setStatus("The server requested wider audio confirmation but did not provide valid part details. Reload the transcript before another selection.", "error");
        } else if (error.name === "AbortError") {
          uncertain = true;
        } else if (!Number.isInteger(error.status) || error.status >= 500
            || error.code === "mdt_assignment_stale" || error.code === "mdt_deletion_stale") {
          uncertain = true;
          setStatus("The deletion result is uncertain or the transcript revision changed. Reload the transcript part before selecting speech again.", "error");
        } else {
          setStatus(error.message || "The selected contribution could not be deleted.", "error");
        }
        if (uncertain) {
          deletionRequiresReload = true;
          selectedRange = null;
          window.getSelection()?.removeAllRanges();
        }
        clearDeleteConfirmation();
      } finally {
        controllers.delete(controller);
        if (currentDeletionOperation(snapshot)) {
          resultRequestBusy = false;
          nodes.deleteConfirmButton.disabled = false;
          nodes.deleteConfirmCancel.disabled = false;
          renderParts();
          updateActionState();
          if (participantDeletionPending && !awaitingAudioConfirmation) {
            participantDeletionPending = false;
            await options.onParticipantDeletionFinish?.({
              participantId: snapshot.participantId, sent: true, completed,
            });
          }
          if (!currentDeletionOperation(snapshot)) return;
          if (refreshAfterDeletion) {
            const reopenResultId = activeResultId;
            clearPart();
            await loadList();
            if (!currentDeletionOperation(snapshot)) return;
            if (reopenResultId && parts.some((row) => row.result_id === reopenResultId)) {
              await loadDetail(reopenResultId, { allowBusy: true });
            }
          }
        }
      }
    }

    function assignmentAllowed(status, controls, patientId = null) {
      if (!controls.editable || !selectedRange || selectedRange.end <= selectedRange.start
          || (status === "assigned" && !patientId)) return false;
      const patientInDiscussion = controls.captureState === "recording" ? controls.selectedPatientId : null;
      if (!patientInDiscussion) return true;
      if (status === "needs_assignment" || (status === "assigned" && patientId !== patientInDiscussion)) return false;
      return activeRanges.filter((row) => row.start < selectedRange.end && row.end > selectedRange.start)
        .every((row) => row.status === "needs_assignment" ||
          (row.status === "assigned" && row.patient_id === patientInDiscussion) ||
          (row.status === "not_patient_related" && status === "not_patient_related"));
    }

    function assignmentDescription(row) {
      if (row.status === "assigned") {
        const patient = agendaRows().find((entry) => entry.id === row.patient_id);
        return `Assigned to ${patient ? patient.patient_name : "a patient on this meeting"}`;
      }
      if (row.status === "needs_assignment") return "Needs assignment";
      if (row.status === "no_patient_selected") return "No patient selected at capture time";
      return "Not patient related";
    }

    function renderRanges() {
      nodes.ranges.replaceChildren();
      for (const row of activeRanges) {
        const item = document.createElement("li");
        const start = row.start + 1;
        item.textContent = `${start}–${row.end}: ${assignmentDescription(row)}`;
        nodes.ranges.append(item);
      }
    }

    function renderParts() {
      nodes.parts.replaceChildren();
      nodes.partsEmpty.hidden = parts.length > 0;
      if (!parts.length) nodes.partsEmpty.textContent = "No saved speech is available yet.";
      for (const part of parts) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.className = "mdt-review-part-button";
        button.disabled = resultRequestBusy || Boolean(pendingDeletionConfirmation);
        button.setAttribute("aria-current", String(part.result_id === activeResultId));
        const title = document.createElement("span");
        title.className = "mdt-review-part-title";
        title.textContent = `Part ${part.sequence_no}`;
        const meta = document.createElement("span");
        meta.className = "mdt-review-part-summary";
        const when = new Date(part.available_at);
        meta.textContent = `${when.toLocaleString()} · Source ${String(part.source_id).slice(0, 8)}`;
        button.append(title, meta);
        button.addEventListener("click", () => void loadDetail(part.result_id));
        item.append(button);
        nodes.parts.append(item);
      }
      nodes.more.hidden = !nextCursor;
      nodes.more.disabled = resultRequestBusy;
    }

    function selectionOffsets() {
      const selection = window.getSelection();
      if (!selection || selection.rangeCount !== 1 || !activeTextNode) return null;
      const range = selection.getRangeAt(0);
      if (range.collapsed || range.startContainer !== activeTextNode || range.endContainer !== activeTextNode) return null;
      const start = utf16OffsetToCodePoints(activeText, range.startOffset);
      const end = utf16OffsetToCodePoints(activeText, range.endOffset);
      if (start === null || end === null || end <= start) return null;
      return { start, end };
    }

    function handleSelectionChange() {
      if (deletionUi && (nodes.deleteConfirm && !nodes.deleteConfirm.hidden || deletionRequiresReload)) return;
      if (!activeResultId || !panelOpen) return;
      const range = selectionOffsets();
      if (!range) {
        const selection = window.getSelection();
        const touchesText = selection && (selection.anchorNode === activeTextNode || selection.focusNode === activeTextNode
          || (selection.rangeCount && (selection.getRangeAt(0).startContainer === activeTextNode
            || selection.getRangeAt(0).endContainer === activeTextNode)));
        if (touchesText) {
          selectedRange = null;
          nodes.selection.textContent = "Select one contiguous range within the saved text. Do not split a character.";
          updateActionState();
        }
        return;
      }
      selectedRange = range;
      nodes.selection.textContent = `Selected characters ${range.start + 1}–${range.end}. Choose an assignment below.`;
      updateActionState();
    }

    function selectCodePointRange(start, end) {
      if (!activeTextNode || deletionRequiresReload || (deletionUi && !nodes.deleteConfirm.hidden)
          || start < 0 || end <= start) return;
      const utf16Start = codePointOffsetToUtf16(activeText, start);
      const utf16End = codePointOffsetToUtf16(activeText, end);
      if (utf16Start === null || utf16End === null) return;
      const range = document.createRange();
      range.setStart(activeTextNode, utf16Start);
      range.setEnd(activeTextNode, utf16End);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      selectedRange = { start, end };
      nodes.selection.textContent = `Selected characters ${start + 1}–${end}. Choose an assignment below.`;
      updateActionState();
    }

    function validateDetail(data) {
      return data && String(data.result_id) === activeResultId
        && typeof data.text === "string" && Number.isSafeInteger(data.revision) && data.revision >= 0
        && validRanges(data.text, data.ranges);
    }

    function renderDetail(data, part) {
      attributionViewGeneration += 1;
      activeText = data.text;
      activePart = { ...part };
      activeRevision = data.revision;
      activeRanges = data.ranges;
      turnRanges = validTurnRanges(data.turn_ranges, data.text);
      speakerTurnLabels = speakerLabelsForPart(data, part, turnRanges);
      speakerAttribution = speakerAttributionForPart(data, part, turnRanges, speakerTurnLabels);
      nodes.partHeading.textContent = `Part ${part.sequence_no}`;
      const when = new Date(part.available_at);
      nodes.partMeta.textContent = `${when.toLocaleString()} · Source ${String(part.source_id).slice(0, 8)}`;
      nodes.text.replaceChildren();
      activeTextNode = document.createTextNode(data.text);
      nodes.text.appendChild(activeTextNode);
      nodes.detail.hidden = false;
      nodes.placeholder.hidden = true;
      nodes.whole.disabled = !data.text.length;
      nodes.assignment.disabled = true;
      selectedRange = null;
      nodes.selection.textContent = "Select text in the transcript, a whole turn, or the whole part.";
      renderRanges();
      renderTurnButtons();
      updateActionState();
    }

    async function loadList({ append = false } = {}) {
      if (!mounted || !panelOpen || resultRequestBusy) return;
      const ticket = generation;
      const view = ++listGeneration;
      const expectedEpoch = epoch;
      const cursor = append ? nextCursor : null;
      const query = new URLSearchParams({ limit: String(RESULT_LIMIT) });
      if (cursor) query.set("after", cursor);
      if (sourceFilterId) query.set("source_id", sourceFilterId);
      const controller = makeRequestController();
      resultRequestBusy = true;
      nodes.more.disabled = true;
      setStatus("Loading saved transcript parts…");
      try {
        const { data } = await options.request(`${basePath}?${query.toString()}`, { signal: controller.signal });
        if (!current(ticket, expectedEpoch) || view !== listGeneration || !panelOpen) return;
        if (!Array.isArray(data?.items) || data.items.length > RESULT_LIMIT
            || data.items.some((row) => typeof row?.result_id !== "string" || typeof row.source_id !== "string"
              || !Number.isInteger(row.sequence_no) || typeof row.available_at !== "string"
              || (sourceFilterId && row.source_id !== sourceFilterId))
            || (data.next_cursor !== null && data.next_cursor !== undefined && typeof data.next_cursor !== "string")) {
          throw new Error("Saved transcript parts could not be displayed. Refresh to try again.");
        }
        parts = append ? [...parts, ...data.items] : [...data.items];
        nextCursor = data.next_cursor || null;
        renderParts();
        setStatus(parts.length ? `${parts.length} saved transcript part${parts.length === 1 ? "" : "s"} loaded.` : "No saved speech is available yet.");
      } catch (error) {
        if (error.name !== "AbortError" && current(ticket, expectedEpoch) && view === listGeneration) {
          if ([401, 403, 404].includes(error.status)) clearReview("This transcript review is no longer available.");
          else setStatus(error.message || "Saved transcript parts could not be loaded. Refresh to try again.", "error");
        }
      } finally {
        controllers.delete(controller);
        if (current(ticket, expectedEpoch) && view === listGeneration) {
          resultRequestBusy = false;
          nodes.more.disabled = false;
          renderParts();
          updateActionState();
        }
      }
    }

    async function loadDetail(resultId, { allowBusy = false } = {}) {
      if (!mounted || !panelOpen || (resultRequestBusy && !allowBusy) || !parts.some((part) => part.result_id === resultId)) return;
      if (pendingDeletionConfirmation && !resultRequestBusy) clearDeleteConfirmation({ releaseParticipant: true });
      if (activeResultId && activeResultId !== resultId) deletionViewGeneration += 1;
      const ticket = generation;
      clearPart();
      const view = detailGeneration;
      const expectedEpoch = epoch;
      activeResultId = resultId;
      nodes.placeholder.firstElementChild.textContent = "Loading saved speech…";
      renderParts();
      const controller = makeRequestController();
      try {
        const { data } = await options.request(`${basePath}/${encodeURIComponent(resultId)}`, { signal: controller.signal });
        if (!current(ticket, expectedEpoch) || view !== detailGeneration || !panelOpen || activeResultId !== resultId) return;
        if (!validateDetail(data)) throw new Error("Saved transcript detail was invalid. Reload the part and try again.");
        const part = parts.find((row) => row.result_id === resultId);
        renderDetail(data, part);
        if (deletionRequiresReload) {
          deletionRequiresReload = false;
          deletionSelections = new Map();
          setStatus("The latest saved transcript was reloaded. Select speech again if you still need to delete a contribution.");
          renderDeletionSelections();
          updateActionState();
          return;
        }
        setStatus("Saved speech loaded. Assignment changes require host control.");
      } catch (error) {
        if (error.name !== "AbortError" && current(ticket, expectedEpoch) && view === detailGeneration) {
          if ([401, 403, 404].includes(error.status)) clearReview("This transcript review is no longer available.");
          else {
            nodes.placeholder.firstElementChild.textContent = "Saved speech could not be loaded. Select the part to retry.";
            setStatus(error.message || "Saved speech could not be loaded. Try again.", "error");
          }
        }
      } finally {
        controllers.delete(controller);
      }
    }

    async function saveAssignment(status) {
      if (!activeResultId || !selectedRange || resultRequestBusy) return;
      const controls = controlState();
      if (!controls.editable) {
        setStatus("Assignment changes are unavailable until host control and capture state are known.", "error");
        return;
      }
      const patientId = status === "assigned" ? nodes.patient.value : null;
      if (status === "assigned" && !patientId) {
        nodes.patient.focus();
        setStatus("Choose a patient on this meeting’s agenda.", "error");
        return;
      }
      if (!assignmentAllowed(status, controls, patientId)) {
        setStatus("Pause recording or select No patient selected to change this range.", "error");
        return;
      }
      const ticket = generation;
      const expectedEpoch = epoch;
      const resultId = activeResultId;
      const range = { ...selectedRange };
      const expectedRevision = activeRevision;
      const body = {
        expected_revision: expectedRevision,
        start: range.start,
        end: range.end,
        status,
        patient_id: patientId,
      };
      resultRequestBusy = true;
      nodes.assign.disabled = true;
      nodes.needs.disabled = true;
      nodes.exclude.disabled = true;
      setStatus("Saving the transcript assignment…");
      const controller = makeRequestController();
      try {
        const closedOwner = options.isClosedRoom?.() === true;
        const { data } = await options.request(`${basePath}/${encodeURIComponent(resultId)}/${closedOwner ? "closed-assignment" : "assignment"}`, {
          method: "PATCH",
          headers: closedOwner ? {} : { "X-MDT-Controller-Epoch": String(expectedEpoch) },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
        if (!current(ticket, expectedEpoch) || activeResultId !== resultId) return;
        if (String(data.result_id) !== resultId || !Number.isSafeInteger(data.revision)
            || !validRanges(activeText, data.ranges)) throw new Error("The saved assignment response was invalid. Reload the part.");
        activeRevision = data.revision;
        activeRanges = data.ranges;
        selectedRange = null;
        window.getSelection()?.removeAllRanges();
        renderRanges();
        nodes.selection.textContent = "Assignment saved. Select another range to continue.";
        setStatus("Transcript assignment saved.", "success");
      } catch (error) {
        if (error.name !== "AbortError" && current(ticket, expectedEpoch) && activeResultId === resultId) {
          if ([401, 403, 404].includes(error.status)) clearReview("This transcript review is no longer available.");
          else if (error.code === "mdt_host_controller_stale") {
            options.onControllerLost?.();
            if (mounted) clearReview("Reconnect host control to continue editing.");
          } else if (error.code === "mdt_assignment_stale") {
            setStatus(error.message || "The assignment changed elsewhere. Reloading the latest version.", "error");
            await loadDetail(resultId, { allowBusy: true });
          } else if (error.code === "mdt_patient_workspace_locked") {
            setStatus("The discussion changed. Check the current patient before changing this range.", "error");
          } else setStatus(error.message || "Assignment could not be saved. Try again.", "error");
        }
      } finally {
        controllers.delete(controller);
        if (current(ticket, expectedEpoch)) {
          resultRequestBusy = false;
          updateActionState();
        }
      }
    }

    function openReview() {
      if (!mounted) return;
      syncEpoch();
      panelOpen = true;
      nodes.open.hidden = true;
      nodes.panel.hidden = false;
      nodes.partsEmpty.textContent = "Loading saved transcript parts…";
      nodes.partsEmpty.hidden = false;
      void loadList();
    }

    function closeReview() {
      clearReview("Transcript review closed. Saved speech was cleared from this page.");
    }

    function openForDeletion({ sourceId, participantId, displayName, exclusive = false, shared } = {}) {
      if (!mounted || !deletionUi || !isUuid(sourceId) || !isUuid(participantId)
          || typeof displayName !== "string" || !displayName.trim()
          || typeof exclusive !== "boolean" || (shared !== undefined && typeof shared !== "boolean")) {
        if (mounted) setStatus("Source details are unavailable. Remove access without deleting, or refresh source details.", "error");
        return false;
      }
      syncEpoch();
      if (readEpoch() === null || !controlState().editable) {
        setStatus("Reconnect host control before deleting a participant contribution.", "error");
        return false;
      }
      clearDeleteConfirmation({ releaseParticipant: true });
      const ownershipUncertain = shared !== true;
      deletionContext = { sourceId, participantId, displayName: displayName.trim(), exclusive: false, ownershipUncertain };
      sourceFilterId = sourceId;
      deletionSelections = new Map();
      deletionRequiresReload = false;
      deletionViewGeneration += 1;
      clearPart();
      renderDeletionContext();
      panelOpen = true;
      nodes.open.hidden = true;
      nodes.panel.hidden = false;
      nodes.partsEmpty.textContent = "Loading saved transcript parts from this microphone…";
      nodes.partsEmpty.hidden = false;
      void loadList();
      if (shared === true) deletionContext.ownershipUncertain = false;
      setStatus(ownershipUncertain
        ? `Choose whether ${displayName} used this microphone alone, or review its speech.`
        : `Select ${displayName}’s speech from the filtered microphone parts.`);
      return true;
    }

    function assertExclusiveMicrophone() {
      if (!deletionContext?.ownershipUncertain || resultRequestBusy) return;
      deletionContext.exclusive = true;
      deletionContext.ownershipUncertain = false;
      renderDeletionContext();
      beginParticipantDeletion();
    }

    function reviewSharedMicrophone() {
      if (!deletionContext?.ownershipUncertain || resultRequestBusy) return;
      deletionContext.ownershipUncertain = false;
      renderDeletionContext();
      setStatus(`Select ${deletionContext.displayName}’s speech from the filtered microphone parts.`);
    }

    function cancelParticipantDeletion() {
      clearDeletionContext();
      deletionSelections = new Map();
      clearPart();
      nodes.parts.replaceChildren();
      setStatus("Participant removal cancelled. Saved speech remains unchanged.");
      void loadList();
    }

    function chooseWholePart() {
      if (!activeText || !activeTextNode) return;
      selectCodePointRange(0, codePointCount(activeText));
    }

    function attributionSnapshot() {
      if (!speakerAttribution || !activePart) return null;
      return {
        generation, resultId: activeResultId, assignmentRevision: activeRevision,
        attributionRevision: speakerAttribution.revision, detailGeneration,
        viewGeneration: attributionViewGeneration, controllerEpoch: readEpoch(),
        roomGeneration: roomGeneration(), sourceId: activePart.source_id,
        captureEpoch: activePart.capture_epoch, receiptId: speakerAttribution.scope.receipt_id,
      };
    }

    function currentAttributionSnapshot(snapshot) {
      return mounted && snapshot && snapshot.generation === generation
        && snapshot.resultId === activeResultId && snapshot.detailGeneration === detailGeneration
        && snapshot.viewGeneration === attributionViewGeneration
        && snapshot.controllerEpoch === readEpoch() && snapshot.roomGeneration === roomGeneration()
        && activePart?.source_id === snapshot.sourceId && activePart?.capture_epoch === snapshot.captureEpoch
        && speakerAttribution?.scope.receipt_id === snapshot.receiptId
        && speakerAttribution?.revision === snapshot.attributionRevision
        && activeRevision === snapshot.assignmentRevision;
    }

    function currentAttributionRoom(snapshot) {
      return mounted && snapshot && snapshot.generation === generation
        && snapshot.controllerEpoch === readEpoch() && snapshot.roomGeneration === roomGeneration();
    }

    async function addSpeakerRosterEntry(nameInput, submitButton) {
      const snapshot = attributionSnapshot();
      if (!snapshot || resultRequestBusy || !controlState().editable || controlState().closedOwner
          || (deletionUi && !nodes.deleteConfirm.hidden) || deletionRequiresReload
          || speakerAttribution.choices.size >= 64) return;
      const displayName = nameInput.value.trim();
      const nameLength = codePointCount(displayName);
      if (nameLength < 1 || nameLength > 120) {
        setStatus("Enter an attendee name using 1 to 120 characters.", "error");
        return;
      }
      const controller = makeRequestController();
      resultRequestBusy = true;
      renderParts();
      nameInput.disabled = true;
      submitButton.disabled = true;
      updateActionState();
      setStatus("Adding an attendee to this microphone…");
      let reload = false;
      try {
        const { data } = await options.request(
          `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}/${encodeURIComponent(meetingId)}/sources/${encodeURIComponent(snapshot.sourceId)}/roster`, {
            method: "POST",
            headers: { "X-MDT-Controller-Epoch": String(snapshot.controllerEpoch) },
            body: JSON.stringify({ display_name: displayName }), signal: controller.signal,
          });
        if (!currentAttributionSnapshot(snapshot)) return;
        if (!isUuid(data?.roster_entry_id) || data.display_name !== displayName) {
          throw new Error("The attendee could not be added. Reload this saved part.");
        }
        setStatus("Attendee added to this microphone. Review the new choice before mapping a speaker.", "success");
        reload = true;
      } catch (error) {
        if (!currentAttributionSnapshot(snapshot) || error.name === "AbortError") return;
        if (error.status === 409 || error.status >= 500 || !Number.isInteger(error.status)) {
          setStatus("The microphone roster may have changed. Reload this saved part.", "error");
          reload = true;
        } else {
          setStatus(error.message || "The attendee could not be added.", "error");
        }
      } finally {
        controllers.delete(controller);
        if (currentAttributionRoom(snapshot)) {
          resultRequestBusy = false;
          renderParts();
          updateActionState();
          if (reload && currentAttributionSnapshot(snapshot)) await loadDetail(snapshot.resultId);
        }
      }
    }

    async function saveSpeakerAttribution(action, { speakerId = null, start = null, end = null, rosterEntryId = null } = {}) {
      const snapshot = attributionSnapshot();
      if (!snapshot || resultRequestBusy || !controlState().editable
          || (deletionUi && !nodes.deleteConfirm.hidden) || deletionRequiresReload) return;
      if ((speakerId !== null && (!validSpeakerId(speakerId)
            || !speakerAttribution.turns.some((turn) => turn.speakerId === speakerId)))
          || (rosterEntryId !== null && !speakerAttribution.choices.has(rosterEntryId))
          || (action.includes("turn_override") && (!Number.isSafeInteger(start) || !Number.isSafeInteger(end)))) return;
      const body = {
        expected_attribution_revision: snapshot.attributionRevision,
        expected_assignment_revision: snapshot.assignmentRevision,
        action,
      };
      if (speakerId !== null) body.speaker_id = speakerId;
      if (rosterEntryId !== null) body.roster_entry_id = rosterEntryId;
      if (action.includes("turn_override")) { body.start = start; body.end = end; }
      const controller = makeRequestController();
      resultRequestBusy = true;
      renderParts();
      renderTurnButtons();
      updateActionState();
      setStatus("Saving speaker attribution for this saved audio part…");
      let reload = false;
      try {
        const { data } = await options.request(
          `${basePath}/${encodeURIComponent(snapshot.resultId)}/${snapshot.controllerEpoch === null ? "closed-speaker-attribution" : "speaker-attribution"}`, {
            method: "PATCH",
            headers: snapshot.controllerEpoch === null ? {} : { "X-MDT-Controller-Epoch": String(snapshot.controllerEpoch) },
            body: JSON.stringify(body), signal: controller.signal,
          });
        if (!currentAttributionSnapshot(snapshot)) return;
        const updatedAttribution = speakerAttributionForPart(data, activePart, turnRanges, speakerTurnLabels);
        if (!validateDetail(data) || !updatedAttribution
            || updatedAttribution.scope.receipt_id !== snapshot.receiptId
            || updatedAttribution.scope.source_id !== snapshot.sourceId
            || updatedAttribution.scope.capture_epoch !== snapshot.captureEpoch
            || data.text !== activeText || !Array.isArray(data.turn_ranges)
            || data.turn_ranges.length !== turnRanges.length
            || data.turn_ranges.some((row, index) => row.start !== turnRanges[index].start || row.end !== turnRanges[index].end)
            || updatedAttribution.revision <= snapshot.attributionRevision
            || data.revision !== snapshot.assignmentRevision) {
          throw new Error("Speaker attribution response was invalid. Reload this saved part.");
        }
        renderDetail(data, activePart);
        setStatus("Speaker attribution saved for this audio part.", "success");
      } catch (error) {
        if (!currentAttributionSnapshot(snapshot) || error.name === "AbortError") return;
        if (error.status === 409 || error.status >= 500 || !Number.isInteger(error.status)
            || error.code === "mdt_attribution_stale" || error.code === "mdt_assignment_stale") {
          setStatus("Speaker attribution changed elsewhere. Reloading this saved part.", "error");
          reload = true;
        } else {
          setStatus(error.message || "Speaker attribution could not be saved.", "error");
        }
      } finally {
        controllers.delete(controller);
        if (currentAttributionRoom(snapshot)) {
          resultRequestBusy = false;
          renderParts();
          updateActionState();
          if (reload && currentAttributionSnapshot(snapshot)) await loadDetail(snapshot.resultId, { allowBusy: true });
        }
      }
    }

    function renderTurnButtons() {
      // Turn controls are attached below the text while preserving one canonical text node.
      const old = container.querySelector("[data-review-turns]");
      if (old) old.remove();
      if (!turnRanges.length) return;
      const group = document.createElement("div");
      group.className = "mdt-review-turns";
      group.dataset.reviewTurns = "";
      const label = document.createElement("p");
      label.className = "mdt-review-label";
      label.textContent = "Select a whole transcript turn";
      group.append(label);
      if (speakerTurnLabels.some((speakerId) => speakerId !== null)) {
        const scopeNote = document.createElement("p");
        scopeNote.className = "mdt-review-label";
        scopeNote.textContent = "Speaker labels are limited to this audio part. Verified mappings show the attendee role and optional name.";
        group.append(scopeNote);
      }
      turnRanges.forEach((turn, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "text-button";
        const speakerId = speakerTurnLabels[index];
        const attributed = speakerAttribution?.turns[index];
        const original = speakerId === null || speakerId === undefined
          ? (speakerAttribution ? "Unlabeled turn" : "") : `Speaker ${speakerId}`;
        const attributedLabel = attributed?.effectiveRole
          ? `${attributed.effectiveRole}${attributed.effectivePersonName ? ` · ${attributed.effectivePersonName}` : ""}`
          : attributed?.effectiveName || "";
        const effective = attributedLabel
          ? ` · ${attributedLabel} (${attributed.kind === "override" ? "turn override" : "mapped"})` : "";
        button.textContent = `Turn ${index + 1} · characters ${turn.start + 1}–${turn.end}${original ? ` · ${original}` : ""}${effective}`;
        button.addEventListener("click", () => selectCodePointRange(turn.start, turn.end));
        group.append(button);
      });
      if (speakerAttribution) {
        const scopeNote = document.createElement("p");
        scopeNote.className = "mdt-review-label";
        scopeNote.textContent = "Attribution applies only to this saved audio part. A new receipt needs a fresh mapping.";
        group.append(scopeNote);
        const choices = [...speakerAttribution.choices.entries()].map(([id, value]) => [id, value.displayName]);
        const speakerIds = [...new Set(speakerAttribution.turns.map((turn) => turn.speakerId).filter(Boolean))];
        for (const speakerId of speakerIds) {
          const label = document.createElement("label");
          label.textContent = `Map Speaker ${speakerId} in this part`;
          const select = document.createElement("select");
          select.dataset.speakerAttributionControl = "";
          const empty = document.createElement("option");
          empty.value = "";
          empty.textContent = "No roster mapping";
          select.append(empty);
          for (const [rosterEntryId, displayName] of choices) {
            const option = document.createElement("option");
            option.value = rosterEntryId;
            option.textContent = displayName;
            select.append(option);
          }
          select.value = speakerAttribution.mappings.get(speakerId) || "";
          select.addEventListener("change", () => void saveSpeakerAttribution(
            select.value ? "map_speaker" : "clear_speaker",
            { speakerId, rosterEntryId: select.value || null },
          ));
          label.append(select);
          group.append(label);
        }
        if (choices.length) {
          turnRanges.forEach((turn, index) => {
            const label = document.createElement("label");
            label.textContent = `Override attribution for turn ${index + 1}`;
            const select = document.createElement("select");
            select.dataset.speakerAttributionControl = "";
            const fallback = document.createElement("option");
            fallback.value = "";
            fallback.textContent = "Use speaker mapping or leave unlabeled";
            select.append(fallback);
            for (const [rosterEntryId, displayName] of choices) {
              const option = document.createElement("option");
              option.value = rosterEntryId;
              option.textContent = displayName;
              select.append(option);
            }
            const attributed = speakerAttribution.turns[index];
            select.value = attributed.kind === "override" ? attributed.effectiveId : "";
            select.addEventListener("change", () => void saveSpeakerAttribution(
              select.value ? "set_turn_override" : "clear_turn_override",
              { start: turn.start, end: turn.end, rosterEntryId: select.value || null },
            ));
            label.append(select);
            group.append(label);
          });
        }
        if (speakerAttribution.choices.size < 64) {
          const addLabel = document.createElement("label");
          addLabel.textContent = "Add attendee to this microphone";
          const nameInput = document.createElement("input");
          nameInput.type = "text";
          nameInput.maxLength = 240;
          nameInput.autocomplete = "off";
          nameInput.dataset.speakerRosterAddControl = "";
          const addButton = document.createElement("button");
          addButton.type = "button";
          addButton.textContent = "Add attendee";
          addButton.dataset.speakerRosterAddControl = "";
          addButton.addEventListener("click", () => void addSpeakerRosterEntry(nameInput, addButton));
          addLabel.append(nameInput);
          group.append(addLabel, addButton);
          const rosterNote = document.createElement("p");
          rosterNote.className = "mdt-review-label";
          rosterNote.textContent = "This name is a microphone roster label only. Map it to a speaker only after review.";
          group.append(rosterNote);
        }
      }
      nodes.detail.insertBefore(group, nodes.text.parentElement.nextSibling);
    }

    function onPageHide() { clearReview("Transcript review was cleared when you left this page."); }
    function onPageShow() { refreshControls(); }

    function onOpen() { openReview(); }
    function onClose() { closeReview(); }
    function onClosePart() {
      if (deletionUi) {
        deletionViewGeneration += 1;
        clearDeleteConfirmation({ releaseParticipant: true });
      }
      clearPart();
      nodes.placeholder.firstElementChild.textContent = "Open a saved transcript part to read its text and current assignments.";
      setStatus("Transcript part closed. Its text was cleared from this page.");
      renderParts();
    }
    function onMore() { void loadList({ append: true }); }
    function onPatientChange() { updateActionState(); }
    function onWhole() { chooseWholePart(); }
    function onAssign() { void saveAssignment("assigned"); }
    function onNeeds() { void saveAssignment("needs_assignment"); }
    function onExclude() { void saveAssignment("not_patient_related"); }
    function onDeleteSelected() { beginSelectedDeletion(); }
    function onDeleteAdd() { addSelectedDeletionRange(); }
    function onDeleteRemove() { beginParticipantDeletion(); }
    function onDeleteCancel() { cancelParticipantDeletion(); }
    function onDeleteAssertExclusive() { assertExclusiveMicrophone(); }
    function onDeleteReviewShared() { reviewSharedMicrophone(); }
    function onDeleteConfirm() { void submitDeletionConfirmation(); }
    function onDeleteConfirmCancel() {
      const release = Boolean(pendingDeletionConfirmation?.audioParts?.items?.length);
      clearDeleteConfirmation({ releaseParticipant: release });
      updateActionState();
      setStatus("Deletion was not confirmed. The transcript remains unchanged.");
    }

    nodes.open.addEventListener("click", onOpen);
    nodes.close.addEventListener("click", onClose);
    nodes.closePart.addEventListener("click", onClosePart);
    nodes.more.addEventListener("click", onMore);
    nodes.patient.addEventListener("change", onPatientChange);
    nodes.whole.addEventListener("click", onWhole);
    nodes.assign.addEventListener("click", onAssign);
    nodes.needs.addEventListener("click", onNeeds);
    nodes.exclude.addEventListener("click", onExclude);
    if (deletionUi) {
      nodes.deleteSelected.addEventListener("click", onDeleteSelected);
      nodes.deleteAdd.addEventListener("click", onDeleteAdd);
      nodes.deleteRemove.addEventListener("click", onDeleteRemove);
      nodes.deleteCancel.addEventListener("click", onDeleteCancel);
      nodes.deleteAssertExclusive.addEventListener("click", onDeleteAssertExclusive);
      nodes.deleteReviewShared.addEventListener("click", onDeleteReviewShared);
      nodes.deleteConfirmButton.addEventListener("click", onDeleteConfirm);
      nodes.deleteConfirmCancel.addEventListener("click", onDeleteConfirmCancel);
      renderDeletionContext();
    }
    document.addEventListener("selectionchange", handleSelectionChange);
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("pageshow", onPageShow);

    function refreshControls() {
      if (!mounted) return;
      syncEpoch();
      updatePatientChoices();
      updateActionState();
    }

    function dispose() {
      if (!mounted) return;
      mounted = false;
      generation += 1;
      abortRequests();
      activeText = "";
      activeTextNode = null;
      selectedRange = null;
      container.replaceChildren();
      nodes.open.removeEventListener("click", onOpen);
      nodes.close.removeEventListener("click", onClose);
      nodes.closePart.removeEventListener("click", onClosePart);
      nodes.more.removeEventListener("click", onMore);
      nodes.patient.removeEventListener("change", onPatientChange);
      nodes.whole.removeEventListener("click", onWhole);
      nodes.assign.removeEventListener("click", onAssign);
      nodes.needs.removeEventListener("click", onNeeds);
      nodes.exclude.removeEventListener("click", onExclude);
      if (deletionUi) {
        nodes.deleteSelected.removeEventListener("click", onDeleteSelected);
        nodes.deleteAdd.removeEventListener("click", onDeleteAdd);
        nodes.deleteRemove.removeEventListener("click", onDeleteRemove);
        nodes.deleteCancel.removeEventListener("click", onDeleteCancel);
        nodes.deleteAssertExclusive.removeEventListener("click", onDeleteAssertExclusive);
        nodes.deleteReviewShared.removeEventListener("click", onDeleteReviewShared);
        nodes.deleteConfirmButton.removeEventListener("click", onDeleteConfirm);
        nodes.deleteConfirmCancel.removeEventListener("click", onDeleteConfirmCancel);
      }
      document.removeEventListener("selectionchange", handleSelectionChange);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
    }

    refreshControls();
    return { dispose, refreshControls, clear: closeReview, openForDeletion };
  }

  window.mountMdtTranscriptReview = mountMdtTranscriptReview;
})();
