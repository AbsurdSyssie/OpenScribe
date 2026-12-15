import { generationFailureMessage } from "./transcribe/documents.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const STATUS_LABELS = Object.freeze({ queued: "Queued", processing: "Generating", ready: "Ready", failed: "Failed" });

export function createMdtHostGeneration({ panel, request, isCurrent, canWrite, canGenerateAll, onReady }) {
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
    heading.textContent = "";
    feedback.textContent = "";
    defaultPicker.replaceChildren();
    overridePicker.replaceChildren();
    jobList.replaceChildren();
  }

  function update() {
    if (!active) return;
    if (!current(active)) { close(); return; }
    const defaultDisabled = pending || !preferences || !canWrite(context, null);
    const patientDisabled = pending || !preferences || !patient || !canWrite(context, patient.id);
    defaultPicker.disabled = defaultDisabled;
    saveDefault.disabled = defaultDisabled || defaultPicker.value === (preferences?.default_template_id || "")
      || Boolean(defaultPicker.value && !templates.some((template) => template.id === defaultPicker.value));
    overridePicker.disabled = patientDisabled;
    saveOverride.disabled = patientDisabled || overridePicker.value === (patientPreference()?.template_id || "")
      || Boolean(overridePicker.value && !templates.some((template) => template.id === overridePicker.value));
    const effectiveId = patientPreference()?.effective_template_id;
    generate.disabled = patientDisabled || !templates.some((template) => template.id === effectiveId);
    generateAll.disabled = pending || !preferences || !canGenerateAll(context);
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
    if (!active || !patient || !current(active)) return;
    const ticket = active;
    try {
      const { data } = await request(patientPath("/generations"), { signal: ticket.signal, allowMissingDraft: true });
      if (!current(ticket)) return;
      if (data?.meeting_id !== context.meeting || data.patient_id !== patient.id
          || !Array.isArray(data.items)) throw new Error("Invalid generation status");
      const jobs = data.items.filter((job) => UUID.test(job.draft_id) && Object.hasOwn(STATUS_LABELS, job.status));
      jobList.replaceChildren();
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
      if (current(ticket)) jobList.replaceChildren();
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
    if (!active || pending || !preferences || !current(active)) return;
    const ticket = active;
    const wholeMeeting = action === "all" || action === "default";
    const patientId = wholeMeeting ? null : patient?.id;
    if (action === "all" ? !canGenerateAll(context)
        : (!wholeMeeting && !patientId) || !canWrite(context, patientId)) return;
    const route = action === "default" ? path("/generation-preferences")
      : action === "all" ? path("/generate-all")
        : patientPath(action === "override" ? "/generation-preference" : "/generate");
    const selected = action === "default" ? defaultPicker.value : overridePicker.value;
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

  panel.querySelector("[data-generation-close]").addEventListener("click", close);
  defaultPicker.addEventListener("change", update);
  overridePicker.addEventListener("change", update);
  saveDefault.addEventListener("click", () => void submit("default"));
  saveOverride.addEventListener("click", () => void submit("override"));
  generate.addEventListener("click", () => void submit("generate"));
  generateAll.addEventListener("click", () => void submit("all"));

  return {
    close, update,
    open(entry, scope) {
      close();
      if (!isCurrent(scope, entry?.id)) return;
      active = new AbortController();
      context = scope;
      patient = entry;
      heading.textContent = patient ? `Generate a draft for ${patient.patient_name}` : "Meeting default template";
      overrideBlock.hidden = !patient;
      generateAll.hidden = Boolean(patient);
      panel.hidden = false;
      feedback.textContent = "Loading template choices…";
      update();
      void load(active);
    },
  };
}
