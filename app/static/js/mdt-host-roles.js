(() => {
  "use strict";

  const root = document.getElementById("mdt-host-app");
  if (!root) return;

  const $ = (id) => document.getElementById(id);
  const nodes = {
    status: $("roles-status"), roles: $("meeting-role-list"),
    addRoleForm: $("meeting-role-add-form"), addRoleLabel: $("meeting-role-add-label"),
    attribution: $("meeting-role-attribution-style"), saveAttribution: $("save-attribution-style"),
    attendees: $("local-attendee-list"), attendeeForm: $("local-attendee-form"),
    attendeeRole: $("local-attendee-role"), attendeeName: $("local-attendee-name"),
    teamLibrary: $("team-role-library"), teamLabels: $("team-role-labels"),
    saveTeamLibrary: $("save-team-role-library"),
  };
  const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
  let transcriptId = "";
  let meetingId = "";
  let operation = 0;
  let controller = null;
  let roleRows = [];
  let libraryRevision = 0;

  function setStatus(message, tone = "") {
    nodes.status.textContent = message;
    nodes.status.dataset.tone = tone;
  }

  function clear() {
    operation += 1;
    controller?.abort();
    controller = null;
    roleRows = [];
    nodes.roles.replaceChildren();
    nodes.attendees.replaceChildren();
    nodes.attribution.value = "role";
    nodes.attendeeRole.replaceChildren(new Option("Choose a role", ""));
    nodes.attendeeRole.disabled = true;
    nodes.addRoleForm.reset();
    nodes.attendeeForm.reset();
    nodes.teamLibrary.hidden = true;
    nodes.teamLabels.value = "";
    setStatus("");
  }

  async function request(path, { method = "GET", body, signal } = {}) {
    const headers = new Headers({ Accept: "application/json" });
    if (body !== undefined) {
      headers.set("Content-Type", "application/json");
      const bootstrap = await fetch("/api/v1/mdt/access/bootstrap", {
        credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" }, signal,
      });
      if (!bootstrap.ok) throw new Error("Your session could not be verified. Reload and sign in again.");
      const token = bootstrap.headers.get("X-CSRF-Token");
      if (!token) throw new Error("Your session could not be verified. Reload and sign in again.");
      headers.set("X-CSRF-Token", token);
    }
    const response = await fetch(path, {
      method, body: body === undefined ? undefined : JSON.stringify(body), headers,
      credentials: "same-origin", cache: "no-store", redirect: "error", signal,
    });
    const data = response.status === 204 ? null : await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(data?.error?.message || "The role setting could not be saved.");
      error.status = response.status;
      error.code = data?.error?.code;
      throw error;
    }
    return data;
  }

  function meetingPath(suffix) {
    return `/api/v1/mdt/meetings/${encodeURIComponent(transcriptId)}${suffix}`;
  }

  function renderRoleOptions() {
    nodes.attendeeRole.replaceChildren(new Option("Choose a role", ""));
    for (const role of roleRows.filter((row) => row.enabled)) {
      nodes.attendeeRole.add(new Option(role.label, role.id));
    }
    nodes.attendeeRole.disabled = nodes.attendeeRole.options.length <= 1;
  }

  function renderRoles() {
    nodes.roles.replaceChildren();
    for (const role of roleRows) {
      const item = document.createElement("li");
      item.className = "roster-entry";
      const label = document.createElement("span");
      label.textContent = role.label;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "text-button";
      button.textContent = role.enabled ? "Disable for new attendees" : "Enable for new attendees";
      button.setAttribute("aria-label", `${button.textContent}: ${role.label}`);
      button.addEventListener("click", () => void setRoleEnabled(role, !role.enabled));
      item.append(label, button);
      nodes.roles.append(item);
    }
    renderRoleOptions();
  }

  function renderAttendees(items) {
    nodes.attendees.replaceChildren();
    for (const attendee of items) {
      const item = document.createElement("li");
      item.className = "roster-entry";
      const label = document.createElement("span");
      label.textContent = [attendee.role, attendee.name].filter(Boolean).join(" · ");
      item.append(label);
      nodes.attendees.append(item);
    }
  }

  async function loadMeeting(ticket, signal) {
    const [meeting, attendees] = await Promise.all([
      request(meetingPath("/roles"), { signal }),
      request(meetingPath("/local-attendees"), { signal }),
    ]);
    if (ticket !== operation) return;
    roleRows = Array.isArray(meeting.roles) ? meeting.roles : [];
    nodes.attribution.value = meeting.attribution_style || "role";
    renderRoles();
    renderAttendees(Array.isArray(attendees.items) ? attendees.items : []);
  }

  async function loadTeamLibrary(ticket, signal) {
    try {
      const library = await request("/api/v1/mdt/role-library", { signal });
      if (ticket !== operation) return;
      libraryRevision = library.revision;
      nodes.teamLabels.value = library.labels.join("\n");
      nodes.teamLibrary.hidden = false;
    } catch (error) {
      if (ticket !== operation || error.name === "AbortError") return;
      // Team-role management is intentionally hidden from ordinary team users.
      nodes.teamLibrary.hidden = true;
    }
  }

  async function reload() {
    clear();
    const ticket = operation;
    if (!uuidPattern.test(transcriptId) || !uuidPattern.test(meetingId)) return;
    controller = new AbortController();
    try {
      await Promise.all([
        loadMeeting(ticket, controller.signal),
        loadTeamLibrary(ticket, controller.signal),
      ]);
    } catch (error) {
      if (ticket === operation && error.name !== "AbortError") setStatus(error.message, "error");
    }
  }

  async function setRoleEnabled(role, enabled) {
    const ticket = operation;
    try {
      const updated = await request(meetingPath(`/roles/${encodeURIComponent(role.id)}`), {
        method: "PATCH", body: { enabled },
      });
      if (ticket !== operation) return;
      roleRows = roleRows.map((item) => item.id === updated.id ? updated : item);
      renderRoles();
      setStatus("Meeting role updated.", "success");
    } catch (error) {
      if (ticket === operation) setStatus(error.message, "error");
    }
  }

  nodes.addRoleForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const label = nodes.addRoleLabel.value.trim();
    if (!label || !transcriptId) return;
    try {
      const created = await request(meetingPath("/roles"), { method: "POST", body: { label } });
      if (!roleRows.some((role) => role.id === created.id)) roleRows.push(created);
      nodes.addRoleLabel.value = "";
      renderRoles();
      setStatus("Meeting-only role added. Existing role labels stay unchanged.", "success");
      nodes.addRoleLabel.focus();
    } catch (error) {
      setStatus(error.message, "error");
    }
  });

  nodes.saveAttribution.addEventListener("click", async () => {
    if (!transcriptId) return;
    nodes.saveAttribution.disabled = true;
    try {
      await request(meetingPath("/role-settings"), {
        method: "PATCH", body: { attribution_style: nodes.attribution.value },
      });
      setStatus("Speaker attribution setting saved.", "success");
    } catch (error) {
      setStatus(error.message, "error");
    } finally {
      nodes.saveAttribution.disabled = !transcriptId;
    }
  });

  nodes.attendeeForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!transcriptId || !uuidPattern.test(nodes.attendeeRole.value)) return;
    const ticket = operation;
    const payload = { role_id: nodes.attendeeRole.value, name: nodes.attendeeName.value.trim() || null };
    try {
      const result = await request(meetingPath("/local-attendees"), { method: "POST", body: payload });
      if (ticket !== operation) return;
      renderAttendees(result.items || []);
      nodes.attendeeForm.reset();
      nodes.attendeeRole.value = "";
      setStatus("Local attendee added. The roster will bind when the host microphone is registered.", "success");
    } catch (error) {
      setStatus(error.message, "error");
    }
  });

  nodes.saveTeamLibrary.addEventListener("click", async () => {
    const labels = nodes.teamLabels.value.split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
    const ticket = operation;
    nodes.saveTeamLibrary.disabled = true;
    try {
      const library = await request("/api/v1/mdt/role-library", {
        method: "PUT", body: { labels, expected_revision: libraryRevision },
      });
      if (ticket !== operation) return;
      libraryRevision = library.revision;
      nodes.teamLabels.value = library.labels.join("\n");
      setStatus("Team role library saved. Existing meetings keep their saved roles.", "success");
    } catch (error) {
      setStatus(error.message, "error");
    } finally {
      nodes.saveTeamLibrary.disabled = false;
    }
  });

  window.addEventListener("mdt:meeting-changed", (event) => {
    transcriptId = event.detail?.transcriptId || "";
    meetingId = event.detail?.meetingId || "";
    void reload();
  });
  transcriptId = root.dataset.transcriptId || "";
  meetingId = root.dataset.meetingId || "";
  void reload();
})();
