import { generationFailureMessage } from "./transcribe/documents.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const STATUS_LABELS = Object.freeze({ queued: "Queued", processing: "Generating", ready: "Ready", failed: "Failed" });

export function createMdtHostGeneration({ panel, request, isCurrent, isTimelineCurrent = isCurrent, canWrite, canGenerateAll, onReady, onSelectionUpdate }) {
  const heading = panel.querySelector("[data-generation-heading]");
  const defaultPicker = panel.querySelector("[data-generation-default]");
  const overridePicker = panel.querySelector("[data-generation-override]");
  const overrideBlock = panel.querySelector("[data-generation-patient]");
  const saveDefault = panel.querySelector("[data-generation-save-default]");
  const saveOverride = panel.querySelector("[data-generation-save-override]");
  const generate = panel.querySelector("[data-generation-start]");
  const generateAll = panel.querySelector("[data-generation-all]");
  const feedback = panel.querySelector("[data-generation-feedback]");
  const jobList = panel.querySelector("[data-generation-jobs]");
  let active = null;
  let context = null;
  let patient = null;
  let templates = [];
  let preferences = null;
  let pending = false;
  let jobTimer;
  let readyIds = null;
  let timelineContext = null;
  let timelineSelection = null;
  let timelinePatients = [];
  let timelineTimer = null;
  let countdownTimer = null;
  let autoWork = [];
  let timelinePending = false;

  const timelineNotice = document.createElement("section");
  timelineNotice.className = "mdt-generation-switch-notice";
  timelineNotice.setAttribute("role", "status");
  timelineNotice.setAttribute("aria-live", "polite");
  timelineNotice.hidden = true;
  const timelineCopy = document.createElement("p");
  timelineCopy.className = "section-copy";
  const timelineActions = document.createElement("div");
  timelineActions.className = "button-row";
  const generateNow = document.createElement("button");
  generateNow.type = "button";
  generateNow.className = "button button-secondary";
  generateNow.textContent = "Generate now";
  const undoSwitch = document.createElement("button");
  undoSwitch.type = "button";
  undoSwitch.className = "button button-secondary";
  undoSwitch.textContent = "Undo switch";
  const retryTranscription = document.createElement("button");
  retryTranscription.type = "button";
  retryTranscription.className = "button button-secondary";
  retryTranscription.textContent = "Retry transcription";
  const generateIncomplete = document.createElement("button");
  generateIncomplete.type = "button";
  generateIncomplete.className = "button button-secondary";
  generateIncomplete.textContent = "Generate incomplete draft";
  timelineActions.append(generateNow, undoSwitch, retryTranscription, generateIncomplete);
  timelineNotice.append(timelineCopy, timelineActions);
  const selectionAnchor = document.getElementById("discussion-selection");
  if (selectionAnchor?.parentElement) selectionAnchor.after(timelineNotice);
  let timelineMessage = "";

  function current(ticket) {
    return active === ticket && !ticket.signal.aborted && isCurrent(context, patient?.id);
  }

  function close() {
    const old = active;
    active = null;
    old?.abort();
    clearTimeout(jobTimer);
    context = null;
    patient = null;
    templates = [];
    preferences = null;
    pending = false;
    readyIds = null;
    panel.hidden = true;
    if (heading) heading.textContent = "";
    feedback.textContent = "";
    defaultPicker?.replaceChildren();
    overridePicker?.replaceChildren();
    jobList?.replaceChildren();
  }

  function timelineCurrent() {
    return Boolean(timelineContext && timelineContext.controllerEpoch
      && isTimelineCurrent(timelineContext));
  }

  function timelinePatientName(patientId) {
    return timelinePatients.find((row) => row?.id === patientId)?.patient_name || "the previous patient";
  }

  function renderTimeline() {
    if (!timelineCurrent()) {
      timelineNotice.hidden = true;
      clearTimeout(countdownTimer);
      return;
    }
    const revision = timelineSelection?.undo_switch_revision;
    const latestIntent = Number.isInteger(revision) ? autoWork.find((item) =>
      item.automatic_switch_revision === revision && item.patient_id === timelineSelection.departed_patient_id
      && item.automatic_state !== "cancelled") : null;
    const heldIntent = autoWork.find((item) => item.automatic_state === "held"
      && ["failed_transcription", "transcription_unresolved"].includes(item.automatic_reason));
    const currentIntent = heldIntent || latestIntent;
    if (!currentIntent && !timelineSelection?.departed_patient_id) {
      timelineNotice.hidden = true;
      clearTimeout(countdownTimer);
      return;
    }
    const actionPatientId = currentIntent?.patient_id || timelineSelection.departed_patient_id;
    const actionRevision = currentIntent?.automatic_switch_revision ?? revision;
    const deadline = Date.parse(timelineSelection.undo_deadline_at || "");
    const seconds = Number.isFinite(deadline) ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) : 0;
    const patientName = timelinePatientName(actionPatientId);
    let copy = `Draft for ${patientName} is scheduled after capture and transcription are complete.`;
    if (currentIntent?.automatic_state === "held") {
      const messages = {
        failed_transcription: "Transcription failed. Retry it or confirm an incomplete draft.",
        transcription_unresolved: "Transcription is still unresolved. Retry it or confirm an incomplete draft.",
        source_boundary_unconfirmed: "Waiting for source progress through the switch boundary.",
        unconfirmed_capture_tail: "Capture ended without a confirmed final audio tail.",
        recording_gap: "A recording gap needs review before generation.",
      };
      copy = messages[currentIntent.automatic_reason] || "Automatic generation needs host attention.";
    } else if (currentIntent?.automatic_state === "waiting") {
      copy = currentIntent.automatic_reason === "transcription_pending"
        ? `Waiting for transcription for ${patientName}.`
        : `Waiting for source progress and transcription for ${patientName}.`;
    } else if (seconds > 0) {
      copy = `Draft for ${patientName} is scheduled in ${seconds} seconds after capture and transcription are complete.`;
    }
    timelineCopy.textContent = timelineMessage || copy;
    generateNow.hidden = !latestIntent || Boolean(currentIntent && currentIntent !== latestIntent)
      || Boolean(currentIntent && !["pending", "waiting"].includes(currentIntent.automatic_state));
    generateNow.disabled = timelinePending || !timelineCurrent();
    undoSwitch.hidden = !timelineSelection?.departed_patient_id || seconds <= 0
      || Boolean(latestIntent && ["claimed", "completed"].includes(latestIntent.automatic_state));
    undoSwitch.disabled = timelinePending || !timelineCurrent();
    const heldForTranscription = currentIntent?.automatic_state === "held"
      && ["failed_transcription", "transcription_unresolved"].includes(currentIntent.automatic_reason);
    retryTranscription.hidden = !(heldForTranscription && UUID.test(currentIntent.retry_job_id || "")
      && currentIntent.automatic_reason === "failed_transcription");
    retryTranscription.disabled = timelinePending || !timelineCurrent();
    generateIncomplete.hidden = !heldForTranscription;
    generateIncomplete.disabled = timelinePending || !timelineCurrent();
    timelineNotice.hidden = false;
    clearTimeout(countdownTimer);
    if (seconds > 0) countdownTimer = setTimeout(renderTimeline, 1000);
  }

  async function refreshAutomaticWork() {
    if (!timelineCurrent()) return;
    const context = timelineContext;
    try {
      const results = await Promise.all(timelinePatients.map(async (patient) => {
        const { data } = await request(`/api/v1/mdt/meetings/${context.transcript}/${context.meeting}/patients/${patient.id}/generations`);
        if (data?.meeting_id !== context.meeting || data.patient_id !== patient.id || !Array.isArray(data.automatic_work)) {
          throw new Error("Invalid automatic generation state");
        }
        return data.automatic_work.filter((item) => Number.isInteger(item.automatic_switch_revision))
          .map((item) => ({ ...item, patient_id: patient.id }));
      }));
      if (timelineContext !== context || !timelineCurrent()) return;
      autoWork = results.flat();
    } catch {
      if (timelineContext === context) autoWork = [];
    }
    renderTimeline();
    clearTimeout(timelineTimer);
    if (timelineCurrent()) timelineTimer = setTimeout(refreshAutomaticWork, 5000);
  }

  async function timelineAction(action) {
    if (timelinePending || !timelineCurrent() || !timelineSelection) return;
    const context = timelineContext;
    const selection = timelineSelection;
    const patientId = selection.departed_patient_id;
    const revision = selection.undo_switch_revision;
    const recoveryIntent = autoWork.find((item) => item.automatic_state === "held"
      && ["failed_transcription", "transcription_unresolved"].includes(item.automatic_reason));
    const latestIntent = Number.isInteger(revision) ? autoWork.find((item) =>
      item.automatic_switch_revision === revision && item.patient_id === patientId) : null;
    const chosenIntent = recoveryIntent || latestIntent;
    const actionPatientId = action === "undo" ? patientId : chosenIntent?.patient_id;
    const actionRevision = action === "undo" ? revision : chosenIntent?.automatic_switch_revision;
    if (action === "undo" && (!UUID.test(patientId || "") || !Number.isInteger(revision))) return;
    if (action !== "undo" && (!UUID.test(actionPatientId || "") || !Number.isInteger(actionRevision))) return;
    if (action === "incomplete" && !window.confirm(
      `Transcription for ${timelinePatientName(actionPatientId)} is incomplete or unresolved. Generate a draft from assigned speech only? The draft will carry an incomplete-source warning for clinician review.`
    )) return;
    timelinePending = true;
    renderTimeline();
    let route;
    let body = {};
    if (action === "undo") {
      route = `/api/v1/mdt/meetings/${context.transcript}/${context.meeting}/selection/undo`;
      body = { expected_revision: revision };
    } else if (action === "retry") {
      const intent = chosenIntent;
      if (!UUID.test(intent?.retry_job_id || "")) { timelinePending = false; renderTimeline(); return; }
      route = `/api/v1/mdt/meetings/${context.transcript}/${context.meeting}/transcription-jobs/${intent.retry_job_id}/retry`;
    } else {
      route = `/api/v1/mdt/meetings/${context.transcript}/${context.meeting}/patients/${actionPatientId}/${action === "incomplete" ? "generate-incomplete" : "generate-now"}`;
      body = action === "incomplete"
        ? { expected_switch_revision: actionRevision, confirm_incomplete: true }
        : { expected_switch_revision: actionRevision };
    }
    try {
      const { data } = await request(route, {
        method: "POST", headers: { "X-MDT-Controller-Epoch": String(context.controllerEpoch) },
        body: JSON.stringify(body),
      });
      if (timelineContext !== context || !timelineCurrent()) return;
      if (action === "undo") {
        if (data?.meeting_id !== context.meeting || !Number.isInteger(data.revision)) throw new Error("Invalid switch correction");
        timelineSelection = data;
        onSelectionUpdate?.(data);
        timelineMessage = "Switch undone. Review any speech near the boundary.";
        autoWork = [];
      } else if (action === "retry") {
        if (data?.meeting_id !== context.meeting || data.status !== "queued") throw new Error("Invalid transcription retry");
        timelineMessage = "Transcription retry queued.";
      } else {
        if (data?.meeting_id !== context.meeting) throw new Error("Invalid generation acknowledgement");
        timelineMessage = action === "incomplete"
          ? "Incomplete draft queued with a warning for clinician review."
          : "Generation requested. It will wait for required source evidence.";
      }
      await refreshAutomaticWork();
    } catch {
      if (timelineContext === context && timelineCurrent()) timelineMessage = "This action could not be completed. Refresh the meeting status and try again.";
    } finally {
      timelinePending = false;
      renderTimeline();
    }
  }

  function update() {
    if (!active) return;
    if (!current(active)) { close(); return; }
    const defaultDisabled = pending || !preferences || !canWrite(context, null);
    const patientDisabled = pending || (!patient && !canWrite(context, null))
      || (patient && !canWrite(context, patient.id));
    if (defaultPicker) defaultPicker.disabled = defaultDisabled;
    if (saveDefault) saveDefault.disabled = defaultDisabled || defaultPicker.value === (preferences?.default_template_id || "")
      || Boolean(defaultPicker.value && !templates.some((template) => template.id === defaultPicker.value));
    if (overridePicker) overridePicker.disabled = patientDisabled || (!preferences && Boolean(overridePicker));
    if (saveOverride) saveOverride.disabled = patientDisabled || !preferences
      || overridePicker?.value === (patientPreference()?.template_id || "")
      || Boolean(overridePicker?.value && !templates.some((template) => template.id === overridePicker.value));
    const effectiveId = patientPreference()?.effective_template_id;
    if (generate) generate.disabled = patientDisabled || (overridePicker && !templates.some((template) => template.id === effectiveId));
    if (generateAll) generateAll.disabled = pending || !canGenerateAll(context);
  }

  function path(suffix = "") {
    return `/api/v1/mdt/meetings/${context.transcript}/${context.meeting}${suffix}`;
  }

  function patientPath(suffix) {
    return path(`/patients/${patient.id}${suffix}`);
  }

  function patientPreference() {
    return preferences?.patients.find((entry) => entry.patient_id === patient?.id);
  }

  function fill(picker, label, selectedId) {
    if (!picker) return;
    picker.replaceChildren();
    function option(name, value) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = name;
      picker.append(option);
    }
    option(label, "");
    for (const entry of templates) option(entry.name, entry.id);
    if (selectedId && !templates.some(({ id }) => id === selectedId)) option("Unavailable template", selectedId);
    picker.value = selectedId || "";
  }

  function loadPreferences(data) {
    if (data?.meeting_id !== context.meeting || !Array.isArray(data.patients)
        || (data.default_template_id !== null && !UUID.test(data.default_template_id))
        || data.patients.some((row) => !UUID.test(row.patient_id)
          || !["inherit", "selected"].includes(row.selection_mode)
          || [row.template_id, row.effective_template_id].some((value) => value !== null && !UUID.test(value)))) {
      throw new Error("Invalid MDT template settings");
    }
    preferences = data;
    fill(defaultPicker, "No meeting default", preferences.default_template_id);
    fill(overridePicker, "Use meeting default", patientPreference()?.template_id);
  }

  async function refreshJobs() {
    if (!jobList || !active || !patient || !current(active)) return;
    const ticket = active;
    try {
      const { data } = await request(patientPath("/generations"), { signal: ticket.signal, allowMissingDraft: true });
      if (!current(ticket)) return;
      if (data?.meeting_id !== context.meeting || data.patient_id !== patient.id
          || !Array.isArray(data.items)) throw new Error("Invalid generation status");
      const jobs = data.items.filter((job) => UUID.test(job.draft_id) && Object.hasOwn(STATUS_LABELS, job.status));
      jobList?.replaceChildren();
      for (const job of jobs) {
        const item = document.createElement("li");
        item.textContent = STATUS_LABELS[job.status];
        const date = new Date(job.created_at);
        if (Number.isFinite(date.getTime())) {
          const time = document.createElement("time");
          time.dateTime = date.toISOString();
          time.textContent = date.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
          item.append(" · ", time);
        }
        if (job.status === "failed") {
          const message = document.createElement("p");
          message.textContent = generationFailureMessage({ category: job.failure_category });
          item.append(message);
        }
        jobList.append(item);
      }
      const ready = new Set(jobs.filter((job) => job.status === "ready").map((job) => job.draft_id));
      if (readyIds && [...ready].some((id) => !readyIds.has(id))) onReady?.();
      readyIds = ready;
    } catch {
      if (current(ticket)) jobList?.replaceChildren();
    } finally {
      if (current(ticket)) jobTimer = setTimeout(refreshJobs, 5000);
    }
  }

  async function load(ticket) {
    try {
      const [available, configured] = await Promise.all([
        request("/api/v1/templates/available", { signal: ticket.signal }),
        request(path("/generation-preferences"), { signal: ticket.signal }),
      ]);
      if (!current(ticket)) return;
      if (!Array.isArray(available.data)) throw new Error("Invalid template list");
      templates = available.data.filter((row) => UUID.test(row.id) && typeof row.name === "string");
      loadPreferences(configured.data);
      feedback.textContent = "";
      if (patient) void refreshJobs();
    } catch {
      if (current(ticket)) feedback.textContent = "Template settings could not be loaded.";
    } finally {
      if (current(ticket)) update();
    }
  }

  async function submit(action) {
    if (!active || pending || !current(active)) return;
    const ticket = active;
    const wholeMeeting = action === "all" || action === "default";
    const patientId = wholeMeeting ? null : patient?.id;
    if (action === "all" ? !canGenerateAll(context)
        : (!wholeMeeting && !patientId) || !canWrite(context, patientId)) return;
    if (["default", "override"].includes(action) && !preferences) return;
    const route = action === "default" ? path("/generation-preferences")
      : action === "all" ? path("/generate-all")
        : patientPath(action === "override" ? "/generation-preference" : "/generate");
    const selected = action === "default" ? defaultPicker?.value || "" : overridePicker?.value || "";
    const payload = action === "default" ? { template_id: selected || null }
      : action === "override" ? { selection_mode: selected ? "selected" : "inherit", template_id: selected || null } : {};
    pending = true;
    update();
    try {
      const { data } = await request(route, {
        method: ["generate", "all"].includes(action) ? "POST" : "PATCH",
        headers: { "X-MDT-Controller-Epoch": String(context.controllerEpoch) },
        signal: ticket.signal, body: JSON.stringify(payload), allowMissingDraft: true,
      });
      if (!current(ticket)) return;
      if (action === "generate") {
        if (data?.meeting_id !== context.meeting || data.patient_id !== patientId
            || !UUID.test(data.draft_id) || data.status !== "queued") throw new Error("Invalid queued draft");
        feedback.textContent = "Draft queued.";
      } else if (action === "all") {
        if (data?.meeting_id !== context.meeting || !Array.isArray(data.queued) || !Array.isArray(data.skipped)
            || data.queued.some((job) => job.status !== "queued" || !UUID.test(job.patient_id) || !UUID.test(job.draft_id))
            || data.skipped.some((row) => !UUID.test(row.patient_id) || !["no_source", "no_template"].includes(row.reason))) {
          throw new Error("Invalid meeting generation acknowledgement");
        }
        const queued = data.queued.length;
        const missingTemplate = data.skipped.filter((row) => row.reason === "no_template").length;
        const missingSpeech = data.skipped.length - missingTemplate;
        const messages = [`${queued} ${queued === 1 ? "draft" : "drafts"} queued.`];
        if (missingTemplate) messages.push(`${missingTemplate} ${missingTemplate === 1 ? "patient needs" : "patients need"} a template.`);
        if (missingSpeech) messages.push(`${missingSpeech} ${missingSpeech === 1 ? "patient has" : "patients have"} no assigned speech.`);
        feedback.textContent = messages.join(" ");
      } else {
        loadPreferences(data);
        feedback.textContent = "Template choice saved.";
      }
    } catch (error) {
      if (!current(ticket)) return;
      feedback.textContent = error?.code === "mdt_template_unavailable"
        ? "The chosen template is unavailable. Choose an available template and try again."
        : action === "generate" ? "The draft could not be queued. Check this patient's assigned speech and template."
          : action === "all" ? "The meeting drafts could not be queued." : "The template choice could not be saved.";
    } finally {
      if (current(ticket)) { pending = false; update(); }
    }
  }

  generateNow.addEventListener("click", () => void timelineAction("now"));
  undoSwitch.addEventListener("click", () => void timelineAction("undo"));
  retryTranscription.addEventListener("click", () => void timelineAction("retry"));
  generateIncomplete.addEventListener("click", () => void timelineAction("incomplete"));
  panel.querySelector("[data-generation-close]")?.addEventListener("click", close);
  defaultPicker?.addEventListener("change", update);
  overridePicker?.addEventListener("change", update);
  saveDefault?.addEventListener("click", () => void submit("default"));
  saveOverride?.addEventListener("click", () => void submit("override"));
  generate?.addEventListener("click", () => void submit("generate"));
  generateAll?.addEventListener("click", () => void submit("all"));

  return {
    close, update,
    updateTimeline({ selection, context, patients = [] }) {
      clearTimeout(timelineTimer);
      clearTimeout(countdownTimer);
      timelineContext = context || null;
      timelineSelection = selection || null;
      timelinePatients = Array.isArray(patients) ? patients : [];
      autoWork = [];
      timelineMessage = "";
      if (!timelineCurrent()) {
        renderTimeline();
        return;
      }
      renderTimeline();
      void refreshAutomaticWork();
    },
    clearTimeline() {
      clearTimeout(timelineTimer);
      clearTimeout(countdownTimer);
      timelineContext = null;
      timelineSelection = null;
      autoWork = [];
      timelineNotice.hidden = true;
    },
    open(entry, scope) {
      close();
      if (!isCurrent(scope, entry?.id)) return;
      active = new AbortController();
      context = scope;
      patient = entry;
      if (heading) heading.textContent = patient ? `Generate a draft for ${patient.patient_name}` : "Generate meeting drafts";
      if (overrideBlock) overrideBlock.hidden = !patient;
      if (generateAll) generateAll.hidden = Boolean(patient);
      panel.hidden = false;
      feedback.textContent = "Loading template choices…";
      update();
      void load(active);
    },
  };
}
