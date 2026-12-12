const MAX_WARNINGS = 64;
const MAX_SOURCES = 64;
const KIND_TEXT = {
  recording_gap: "Recording gap",
  source_unavailable: "Source unavailable",
  capture_unconfirmed: "Recording was not confirmed",
  unconfirmed_tail: "Final audio was not confirmed",
  coverage_unknown: "Recording coverage is unknown",
};

function safeLabel(value) {
  if (typeof value !== "string") return "Microphone";
  const normalized = value.replace(/[\u0000-\u001f\u007f]/g, " ").trim();
  return [...normalized].slice(0, 120).join("") || "Microphone";
}
function intervalText(row) {
  if (typeof row.interval_start !== "string" || typeof row.interval_end !== "string") return "";
  const start = Date.parse(row.interval_start), end = Date.parse(row.interval_end);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return "";
  return ` (${new Date(start).toLocaleString()}–${new Date(end).toLocaleString()})`;
}

function addLine(list, text) {
  const item = document.createElement("li");
  item.textContent = text;
  list.append(item);
}

export function mdtCoverageIdentity(version) {
  const warnings = Array.isArray(version?.recording_coverage_warnings)
    ? version.recording_coverage_warnings.slice(0, MAX_WARNINGS).map((row) => [
      row?.evidence_id || "", row?.source_id || "", row?.kind || "", row?.confidence || "",
      row?.interval_start || "", row?.interval_end || "", safeLabel(row?.source_label),
    ]) : [];
  return JSON.stringify([version?.recording_coverage_status_unknown === true,
    version?.recording_coverage_warnings_truncated === true,
    warnings]);
}

/** Render content-free source coverage and processing metadata using text nodes only. */
export function renderMdtCoverage(container, data, { draft = false } = {}) {
  container.replaceChildren();
  const list = document.createElement("ul");
  list.setAttribute("aria-label", draft ? "Recording coverage warnings for this draft" : "Recording coverage by microphone");
  const warningKey = draft ? "recording_coverage_warnings" : "warnings";
  const warnings = Array.isArray(data?.[warningKey]) ? data[warningKey].slice(0, MAX_WARNINGS) : [];
  const truncated = data?.warnings_truncated === true || data?.recording_coverage_warnings_truncated === true
    || (Array.isArray(data?.[warningKey]) && data[warningKey].length > MAX_WARNINGS);
  const unknown = data?.status_unknown === true || data?.recording_coverage_status_unknown === true;
  for (const warning of warnings) {
    if (!warning || !Object.hasOwn(KIND_TEXT, warning.kind)) continue;
    const label = safeLabel(warning.source_label);
    const confidence = warning.confidence === "unknown" ? " (timing uncertain)" : "";
    addLine(list, `${label}: ${KIND_TEXT[warning.kind]}${intervalText(warning)}${confidence}.`);
  }
  if (!warnings.length) addLine(list, "No coverage warning is displayed; absence of a warning does not confirm full recording coverage.");
  if (unknown) addLine(list, "Recording coverage history is incomplete or unknown.");
  if (truncated) addLine(list, "Some recording coverage warnings are omitted.");

  const processing = !draft && Array.isArray(data?.processing) ? data.processing.slice(0, MAX_SOURCES) : [];
  const processingTruncated = !draft && (data?.processing_truncated === true
    || (Array.isArray(data?.processing) && data.processing.length > MAX_SOURCES));
  for (const row of processing) {
    if (!row || !Number.isSafeInteger(row.pending_count) || !Number.isSafeInteger(row.failed_count)) continue;
    const label = safeLabel(row.source_label);
    if (row.pending_count > 0) addLine(list, `${label}: ${row.pending_count} transcription item${row.pending_count === 1 ? "" : "s"} pending.`);
    if (row.failed_count > 0) addLine(list, `${label}: ${row.failed_count} transcription item${row.failed_count === 1 ? "" : "s"} failed.`);
  }
  if (processingTruncated) addLine(list, "Some transcription processing statuses are omitted.");
  container.append(list);
}
