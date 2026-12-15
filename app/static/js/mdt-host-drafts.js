const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
import { renderMdtCoverage } from "./mdt-coverage-presentation.js";

export function createMdtHostDraftReview({ panel, request, isCurrent, canEdit, onControllerLost }) {
  const heading = panel.querySelector("[data-draft-heading]");
  const next = panel.querySelector("[data-draft-older]");
  const select = panel.querySelector("[data-draft-versions]");
  const status = panel.querySelector("[data-draft-status]");
  const output = panel.querySelector("[data-draft-output]");
  const copy = panel.querySelector("[data-draft-copy]");
  const warning = panel.querySelector("[data-draft-warning]");
  const sourceChanged = panel.querySelector("[data-draft-source-changed]");
  const assignmentChanged = panel.querySelector("[data-draft-assignment-changed]");
  const contributionDeleted = panel.querySelector("[data-draft-contribution-deleted]");
  const sourceUnknown = panel.querySelector("[data-draft-source-unknown]");
  const coverage = panel.querySelector("[data-draft-coverage]");
  const edit = panel.querySelector("[data-draft-edit]");
  const editor = panel.querySelector("[data-draft-editor]");
  const fields = panel.querySelector("[data-draft-fields]");
  const save = panel.querySelector("[data-draft-save]");
  const cancel = panel.querySelector("[data-draft-cancel]");
  const refreshButton = panel.querySelector("[data-draft-refresh]");
  let patient = null;
  let scope = null;
  let active = null;
  let expectedDraft = null;
  let displayedDraft = null;
  let versions = new Map();
  let nextCursor = null;
  let loadingPage = false;
  let detailOperation = 0;
  let draftEdit = null;
  let warningTimer;

  function clearEdit() {
    const previous = draftEdit;
    draftEdit = null;
    previous?.controller.abort();
    editor.hidden = true;
    output.hidden = false;
    fields.replaceChildren();
    save.disabled = true;
    cancel.disabled = false;
    select.disabled = versions.size === 0;
    refreshButton.disabled = false;
    copy.disabled = displayedDraft === null;
    edit.disabled = displayedDraft === null || !scope || !canEdit(scope, patient?.id);
  }

  function hasUnsavedChanges() {
    if (!draftEdit) return false;
    if (draftEdit.input) return draftEdit.input.value !== draftEdit.originalText;
    return draftEdit.sections.some(({ section, input }) => input.value !== section.text);
  }

  function clearDraft() {
    detailOperation += 1;
    clearEdit();
    expectedDraft = null;
    displayedDraft = null;
    copy.disabled = true;
    edit.disabled = true;
    output.replaceChildren();
    coverage?.replaceChildren();
    renderWarnings();
  }

  function close() {
    const old = active;
    active = null;
    old?.abort();
    clearTimeout(warningTimer);
    patient = null;
    scope = null;
    versions = new Map();
    nextCursor = null;
    loadingPage = false;
    panel.hidden = true;
    next.hidden = true;
    heading.textContent = "";
    status.textContent = "";
    select.replaceChildren();
    clearDraft();
  }

  function current(ticket) {
    return active === ticket && !ticket.signal.aborted && isCurrent(scope, patient.id);
  }

  function path(suffix = "") {
    return `/api/v1/mdt/meetings/${scope.transcript}/${scope.meeting}/patients/${patient.id}/drafts${suffix}`;
  }

  function renderWarnings(draft = {}) {
    warning.hidden = draft.removed_participant_source !== true;
    sourceChanged.hidden = draft.source_changed !== true || draft.patient_assignment_changed === true;
    assignmentChanged.hidden = draft.patient_assignment_changed !== true;
    if (contributionDeleted) contributionDeleted.hidden = draft.contribution_deleted !== true;
    sourceUnknown.hidden = draft.source_status_unknown !== true;
    if (coverage && (typeof draft.recording_coverage_status_unknown === "boolean"
        || Array.isArray(draft.recording_coverage_warnings))) {
      renderMdtCoverage(coverage, {
        recording_coverage_warnings: draft.recording_coverage_warnings,
        recording_coverage_status_unknown: draft.recording_coverage_status_unknown,
        recording_coverage_warnings_truncated: draft.recording_coverage_warnings_truncated,
      }, { draft: true });
    } else coverage?.replaceChildren();
  }

  async function checkWarnings() {
    if (!active || !current(active)) return;
    const ticket = active;
    try {
      if (!draftEdit && displayedDraft) {
        const detail = detailOperation;
        const draftId = displayedDraft;
        const { data } = await request(path(`/${draftId}`), { signal: ticket.signal, allowMissingDraft: true });
        if (current(ticket) && detail === detailOperation && !draftEdit && data?.id === draftId) renderWarnings(data);
      }
    } catch (error) {
      if (current(ticket) && error.code === "mdt_patient_workspace_locked") close();
    } finally {
      if (current(ticket)) warningTimer = setTimeout(checkWarnings, 12_000);
    }
  }

  function appendText(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    output.append(node);
  }

  async function loadDraft(draftId) {
    if (!active || draftEdit || !versions.has(draftId) || !current(active)) return;
    const ticket = active;
    clearDraft();
    expectedDraft = draftId;
    const operation = detailOperation;
    status.textContent = "Loading draft…";
    try {
      const { data } = await request(path(`/${draftId}`), { signal: ticket.signal, allowMissingDraft: true });
      if (!current(ticket) || operation !== detailOperation || select.value !== draftId) return;
      if (data?.id !== draftId || !Array.isArray(data.sections) || typeof data.removed_participant_source !== "boolean") {
        throw new Error("Invalid draft");
      }
      if (data.sections.length) {
        for (const section of data.sections) {
          if (typeof section.label !== "string" || typeof section.text !== "string") throw new Error("Invalid draft section");
        }
        for (const section of data.sections) {
          appendText("h4", section.label);
          appendText("p", section.text);
        }
      } else if (typeof data.text === "string") {
        appendText("p", data.text);
      }
      displayedDraft = draftId;
      renderWarnings(data);
      copy.disabled = false;
      edit.disabled = !canEdit(scope, patient.id);
      status.textContent = "";
    } catch {
      if (current(ticket) && operation === detailOperation && select.value === draftId) {
        clearDraft();
        status.textContent = "This saved draft could not be opened.";
      }
    }
  }

  async function refresh({ older = false } = {}) {
    if (!active || draftEdit || loadingPage || (older && !nextCursor) || !current(active)) return;
    const ticket = active;
    const cursor = older ? nextCursor : null;
    loadingPage = true;
    next.disabled = true;
    try {
      const { data } = await request(path(cursor ? `?after=${cursor}` : ""), { signal: ticket.signal, allowMissingDraft: true });
      if (!current(ticket) || draftEdit) return;
      const visibleSelection = select.value;
      if (!Array.isArray(data?.items) || (data.next_cursor !== null && !UUID.test(data.next_cursor))) throw new Error("Invalid draft list");
      if (data.items.some((item) => !UUID.test(item.id) || !Number.isSafeInteger(item.version) || item.version < 1)) {
        throw new Error("Invalid draft version");
      }
      if (!older) versions.clear();
      for (const row of data.items) versions.set(row.id, row);
      nextCursor = data.next_cursor;
      const sorted = [...versions.values()].sort((a, b) => b.version - a.version);
      select.replaceChildren();
      for (const version of sorted) {
        const option = document.createElement("option");
        option.value = version.id;
        option.textContent = `Version ${version.version}${version.id === sorted[0].id ? " (latest)" : ""}`;
        select.append(option);
      }
      select.disabled = sorted.length === 0;
      next.hidden = nextCursor === null;
      if (!sorted.length) {
        clearDraft();
        status.textContent = "No ready drafts for this patient.";
        return;
      }
      const chosen = versions.has(visibleSelection) ? visibleSelection : sorted[0].id;
      select.value = chosen;
      if (expectedDraft !== chosen || (!older && displayedDraft === chosen)) await loadDraft(chosen);
    } catch {
      if (current(ticket)) status.textContent = "Draft versions could not be refreshed.";
    } finally {
      if (current(ticket)) {
        loadingPage = false;
        next.disabled = Boolean(draftEdit);
      }
    }
  }

  async function copyDraft() {
    if (!active || draftEdit || !displayedDraft || !current(active)) return;
    const ticket = active;
    const draftId = displayedDraft;
    const patientId = patient.id;
    const operation = detailOperation;
    copy.disabled = true;
    try {
      const { data } = await request(path(`/${draftId}/clipboard`), { signal: ticket.signal, allowMissingDraft: true });
      if (!current(ticket) || draftEdit || operation !== detailOperation || displayedDraft !== draftId || select.value !== draftId) return;
      if (data?.draft_id !== draftId || data?.patient_id !== patientId || typeof data.text !== "string") {
        throw new Error("Wrong clipboard scope");
      }
      await navigator.clipboard.writeText(data.text);
      if (current(ticket) && !draftEdit && operation === detailOperation && displayedDraft === draftId) status.textContent = "Copied the patient identity and draft.";
    } catch {
      if (current(ticket) && !draftEdit && operation === detailOperation && displayedDraft === draftId) status.textContent = "The draft could not be copied.";
    } finally {
      if (current(ticket) && !draftEdit && operation === detailOperation && displayedDraft === draftId) copy.disabled = false;
    }
  }

  function editIsCurrent(operation) {
    return draftEdit === operation && !operation.controller.signal.aborted && active && current(active)
      && displayedDraft === operation.draftId && detailOperation === operation.detail
      && canEdit(scope, patient.id);
  }

  function addEditField(labelText, text, index) {
    const line = document.createElement("div");
    line.className = "field";
    const label = document.createElement("label");
    const input = document.createElement("textarea");
    input.id = `mdt-edit-draft-section-${index}`;
    input.autocomplete = "off";
    input.rows = 5;
    input.value = text;
    label.htmlFor = input.id;
    label.textContent = labelText;
    line.append(label, input);
    fields.append(line);
    return input;
  }

  async function openEditor() {
    if (!active || draftEdit || !displayedDraft || !current(active) || !canEdit(scope, patient.id)) return;
    const operation = {
      controller: new AbortController(), draftId: displayedDraft, detail: detailOperation,
      revision: null, sections: [], input: null, originalText: null,
    };
    draftEdit = operation;
    edit.disabled = true;
    copy.disabled = true;
    select.disabled = true;
    next.disabled = true;
    refreshButton.disabled = true;
    editor.hidden = false;
    output.hidden = true;
    status.textContent = "Loading draft editor…";
    try {
      const { data } = await request(path(`/${operation.draftId}/edit`), {
        headers: { "X-MDT-Controller-Epoch": String(scope.controllerEpoch) },
        signal: operation.controller.signal, allowMissingDraft: true,
      });
      if (!editIsCurrent(operation)) return;
      if (data?.draft_id !== operation.draftId || typeof data.updated_at !== "string"
          || !Number.isFinite(Date.parse(data.updated_at)) || !Array.isArray(data.sections)
          || data.sections.length > 100) throw new Error("Invalid draft edit projection");
      const seenKeys = new Set();
      for (const section of data.sections) {
        if (typeof section.section_key !== "string" || seenKeys.has(section.section_key)
            || typeof section.label !== "string" || !Number.isSafeInteger(section.section_order)
            || typeof section.text !== "string") throw new Error("Invalid draft edit section");
        seenKeys.add(section.section_key);
      }
      operation.revision = data.updated_at;
      operation.originalText = typeof data.text === "string" ? data.text : null;
      if (data.sections.length) {
        operation.sections = data.sections.map((section, index) => ({
          section, input: addEditField(section.label, section.text, index),
        }));
        operation.sections[0].input.focus();
      } else if (typeof data.text === "string") {
        operation.input = addEditField("Draft text", data.text, 0);
        operation.input.focus();
      } else throw new Error("Missing draft edit text");
      save.disabled = false;
      status.textContent = "";
    } catch (error) {
      if (editIsCurrent(operation)) {
        if (error.code === "mdt_host_controller_stale") { onControllerLost(); return; }
        clearEdit();
        next.disabled = false;
        status.textContent = "The draft editor could not be opened.";
      }
    }
  }

  async function saveEditor() {
    const operation = draftEdit;
    if (!operation || save.disabled || !operation.revision || !editIsCurrent(operation)) return;
    const payload = operation.input
      ? { expected_updated_at: operation.revision, edited_output_text: operation.input.value }
      : { expected_updated_at: operation.revision, sections: operation.sections.map(({ section, input }) => ({
        section_key: section.section_key, text: input.value,
      })) };
    save.disabled = true;
    cancel.disabled = true;
    try {
      const { data } = await request(path(`/${operation.draftId}/edit`), {
        method: "PATCH", headers: { "X-MDT-Controller-Epoch": String(scope.controllerEpoch) },
        signal: operation.controller.signal, body: JSON.stringify(payload), allowMissingDraft: true,
      });
      if (!editIsCurrent(operation)) return;
      if (data?.draft_id !== operation.draftId) throw new Error("Invalid saved draft");
      clearEdit();
      next.disabled = false;
      await loadDraft(operation.draftId);
    } catch (error) {
      if (editIsCurrent(operation)) {
        if (error.code === "mdt_host_controller_stale") { onControllerLost(); return; }
        if (error.status === 409 && error.code !== "mdt_draft_stale") {
          clearEdit();
          next.disabled = false;
          status.textContent = "Patient scope changed. Reopen the saved draft to continue.";
          return;
        }
        const stale = error.code === "mdt_draft_stale";
        status.textContent = stale
          ? "This draft has changed. Cancel edits and reopen the saved version before trying again."
          : "The edit could not be saved.";
        save.disabled = stale;
        cancel.disabled = false;
      }
    }
  }

  panel.querySelector("[data-draft-close]").addEventListener("click", () => {
    if (!hasUnsavedChanges() || window.confirm("Discard unsaved draft edits?")) close();
  });
  panel.querySelector("[data-draft-refresh]").addEventListener("click", () => void refresh());
  next.addEventListener("click", () => void refresh({ older: true }));
  select.addEventListener("change", () => void loadDraft(select.value));
  copy.addEventListener("click", () => void copyDraft());
  edit.addEventListener("click", () => void openEditor());
  save.addEventListener("click", () => void saveEditor());
  cancel.addEventListener("click", () => {
    if (!draftEdit) return;
    clearEdit();
    next.disabled = false;
    status.textContent = "";
  });

  return {
    close, refresh, hasUnsavedChanges,
    update() {
      if (active && !current(active)) close();
    },
    open(entry, context) {
      close();
      if (!UUID.test(entry.id) || !UUID.test(context.transcript) || !UUID.test(context.meeting)
          || !isCurrent(context, entry.id)) return;
      active = new AbortController();
      patient = entry;
      scope = context;
      heading.textContent = `Drafts for ${patient.patient_name}`;
      panel.hidden = false;
      select.disabled = true;
      status.textContent = "Loading draft versions…";
      void refresh();
      warningTimer = setTimeout(checkWarnings, 12_000);
    },
  };
}
