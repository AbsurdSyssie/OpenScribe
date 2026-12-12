import { connectMdtCapture } from "./mdt-capture-client.js";

export function createMdtGuestMicrophone({ button, feedback, sharedNames, route, request,
  onActivityEnded = () => {}, onActivityStarted = () => {} }) {
  let permission = false;
  let unmuteRequested = false;
  let connected = null;
  let pending = null;
  let knownPhase = null;
  let locallyClaimedSource = false;

  function render(message) {
    button.textContent = permission ? "Mute my microphone" : "Enable my microphone";
    if (feedback.textContent !== message) feedback.textContent = message;
  }

  function stopCapture() {
    const current = pending;
    pending = null;
    current?.abort();
    if (connected) {
      const sourceId = connected.sourceId;
      connected.client.stop();
      try { onActivityEnded(sourceId); } catch { /* UI observers cannot block microphone teardown. */ }
    }
    connected = null;
  }

  function clear() {
    permission = false;
    unmuteRequested = false;
    knownPhase = null;
    stopCapture();
    sharedNames.value = "";
    render("Microphone off.");
  }

  async function reconcile() {
    if (pending || !permission || knownPhase !== "recording") return;
    const controller = new AbortController();
    pending = controller;
    const options = { signal: controller.signal };
    try {
      let { data: state } = await request(route("/sources/self/resume"), options);
      if (controller.signal.aborted) return;
      if (state.capture_state !== "recording") {
        connected?.client.stop();
        connected = null;
        render("Microphone waiting for the host to start recording.");
        return;
      }
      if (state.host_muted || (state.participant_muted && !unmuteRequested)) {
        clear();
        render(state.host_muted ? "The host muted your microphone." : "Microphone muted.");
        return;
      }
      if (connected && connected.epoch === state.capture_epoch && connected.sourceId === state.source_id) return;
      connected?.client.stop();
      connected = null;

      if (!state.source_id) {
        const names = sharedNames.value.split("\n").map((value) => value.trim()).filter(Boolean);
        if (names.length > 64 || names.some((name) => [...name].length > 120)) {
          permission = false;
          render("Enter up to 64 names, with no more than 120 characters per name.");
          return;
        }
        await request(route("/sources"), { ...options, method: "POST", body: JSON.stringify({
          source_label: "Participant microphone", participant_muted: false, shared_names: names,
        }) });
        if (controller.signal.aborted) return;
        ({ data: state } = await request(route("/sources/self/resume"), options));
        if (controller.signal.aborted) return;
      }
      if (state.capture_state !== "recording" || state.host_muted) {
        if (state.host_muted) clear();
        render(state.host_muted ? "The host muted your microphone." : "Microphone waiting for the host to start recording.");
        return;
      }
      locallyClaimedSource = true;
      sharedNames.value = "";
      if (state.participant_muted) {
        await request(route("/sources/self/mute"), { ...options, method: "PATCH",
          body: JSON.stringify({ participant_muted: false }) });
        if (controller.signal.aborted) return;
      }
      unmuteRequested = false;
      render("Connecting microphone…");
      const client = await connectMdtCapture({
        request, sourcePath: route(`/sources/${encodeURIComponent(state.source_id)}`),
        activityPath: route(`/sources/${encodeURIComponent(state.source_id)}`),
        sourceId: state.source_id, captureEpoch: state.capture_epoch, signal: controller.signal,
        onStopped() {
          clear();
          render("Microphone recording stopped. Some audio may be missing.");
        },
      });
      if (controller.signal.aborted) { client.stop(); return; }
      connected = { client, epoch: state.capture_epoch, sourceId: state.source_id };
      try { onActivityStarted(state.source_id); } catch { /* UI observers cannot block microphone capture. */ }
      render("Microphone recording.");
    } catch {
      if (!controller.signal.aborted) {
        clear();
        render("The microphone could not connect. Enable it again to retry.");
      }
    } finally {
      if (pending === controller) pending = null;
    }
  }

  function allow() {
    permission = true;
    unmuteRequested = true;
    render("Microphone waiting for the host to start recording.");
    void reconcile();
  }

  async function mute() {
    permission = false;
    unmuteRequested = false;
    stopCapture();
    render("Microphone muted.");
    if (!locallyClaimedSource) return;
    button.disabled = true;
    try {
      await request(route("/sources/self/mute"), { method: "PATCH",
        body: JSON.stringify({ participant_muted: true }), signal: AbortSignal.timeout(4000) });
    } catch {
      if (knownPhase) render("Microphone off on this device. The room did not confirm mute.");
    } finally {
      button.disabled = false;
    }
  }

  button.addEventListener("click", () => {
    if (permission) void mute();
    else allow();
  });

  return {
    allow, clear,
    refresh(projection) {
      knownPhase = projection.host_connected ? projection.capture_state : "paused";
      if (knownPhase !== "recording") {
        const hadLocalRecording = Boolean(connected);
        stopCapture();
        if (knownPhase === "stopped" && permission) {
          permission = false;
          unmuteRequested = false;
          render(hadLocalRecording ? "Recording stopped. Some final microphone audio may be missing." : "Recording stopped.");
        } else if (permission) render("Microphone waiting for the host to start recording.");
        return;
      }
      void reconcile();
    },
  };
}
