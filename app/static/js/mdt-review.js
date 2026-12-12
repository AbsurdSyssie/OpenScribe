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
    };
    if (Object.values(nodes).some((node) => !node)) throw new Error("Transcript review markup is incomplete");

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
    let activeRevision = 0;
    let activeRanges = [];
    let turnRanges = [];
    let speakerTurnLabels = [];
    let selectedRange = null;
    let parts = [];
    let nextCursor = null;
    let resultRequestBusy = false;
    const controllers = new Set();

    function readEpoch() {
      const value = options.getControllerEpoch?.();
      return Number.isSafeInteger(value) && value > 0 ? value : null;
    }

    function setStatus(message, tone = "") {
      nodes.status.textContent = message;
      nodes.status.dataset.tone = tone;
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
      activeResultId = "";
      activeText = "";
      activeTextNode = null;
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
      const authoritative = CAPTURE_STATES.has(captureState)
        && (captureState !== "recording" || knownSelection);
      return { captureState, knownSelection, selectedPatientId, hasController, editable: hasController && authoritative };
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
      nodes.assignment.disabled = !state.editable;
      nodes.assign.disabled = resultRequestBusy || !assignmentAllowed("assigned", state, nodes.patient.value);
      nodes.needs.disabled = resultRequestBusy || !assignmentAllowed("needs_assignment", state);
      nodes.exclude.disabled = resultRequestBusy || !assignmentAllowed("not_patient_related", state);
      if (!state.editable && activeResultId) {
        nodes.selection.textContent = "Assignment changes are unavailable until host control and capture state are known.";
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
      if (!activeTextNode || start < 0 || end <= start) return;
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
      activeText = data.text;
      activeRevision = data.revision;
      activeRanges = data.ranges;
      turnRanges = validTurnRanges(data.turn_ranges, data.text);
      speakerTurnLabels = speakerLabelsForPart(data, part, turnRanges);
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
      const controller = makeRequestController();
      resultRequestBusy = true;
      nodes.more.disabled = true;
      setStatus("Loading saved transcript parts…");
      try {
        const { data } = await options.request(`${basePath}?${query.toString()}`, { signal: controller.signal });
        if (!current(ticket, expectedEpoch) || view !== listGeneration || !panelOpen) return;
        if (!Array.isArray(data?.items) || data.items.length > RESULT_LIMIT
            || data.items.some((row) => typeof row?.result_id !== "string" || typeof row.source_id !== "string"
              || !Number.isInteger(row.sequence_no) || typeof row.available_at !== "string")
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
        }
      }
    }

    async function loadDetail(resultId, { allowBusy = false } = {}) {
      if (!mounted || !panelOpen || (resultRequestBusy && !allowBusy) || !parts.some((part) => part.result_id === resultId)) return;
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
        const { data } = await options.request(`${basePath}/${encodeURIComponent(resultId)}/assignment`, {
          method: "PATCH",
          headers: { "X-MDT-Controller-Epoch": String(expectedEpoch) },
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

    function chooseWholePart() {
      if (!activeText || !activeTextNode) return;
      selectCodePointRange(0, codePointCount(activeText));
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
        scopeNote.textContent = "Speaker labels are anonymous and limited to this audio part. They do not identify attendees.";
        group.append(scopeNote);
      }
      turnRanges.forEach((turn, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "text-button";
        const speakerId = speakerTurnLabels[index];
        button.textContent = `Turn ${index + 1} · characters ${turn.start + 1}–${turn.end}${speakerId === null || speakerId === undefined ? "" : ` · Speaker ${speakerId}`}`;
        button.addEventListener("click", () => selectCodePointRange(turn.start, turn.end));
        group.append(button);
      });
      nodes.detail.insertBefore(group, nodes.text.parentElement.nextSibling);
    }

    function onPageHide() { clearReview("Transcript review was cleared when you left this page."); }
    function onPageShow() { refreshControls(); }

    function onOpen() { openReview(); }
    function onClose() { closeReview(); }
    function onClosePart() {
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

    nodes.open.addEventListener("click", onOpen);
    nodes.close.addEventListener("click", onClose);
    nodes.closePart.addEventListener("click", onClosePart);
    nodes.more.addEventListener("click", onMore);
    nodes.patient.addEventListener("change", onPatientChange);
    nodes.whole.addEventListener("click", onWhole);
    nodes.assign.addEventListener("click", onAssign);
    nodes.needs.addEventListener("click", onNeeds);
    nodes.exclude.addEventListener("click", onExclude);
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
      document.removeEventListener("selectionchange", handleSelectionChange);
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
    }

    refreshControls();
    return { dispose, refreshControls, clear: closeReview };
  }

  window.mountMdtTranscriptReview = mountMdtTranscriptReview;
})();
