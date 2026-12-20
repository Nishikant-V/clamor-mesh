// net0 SOS page.
// 1. Pick type + people, add location/details. 2. POST /send; the node floods and
// retries until the gateway ACKs, we poll /status. 3. Chat: poll /messages, reply via /reply.
const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// CLAMOR MESH Lantern integration. Single source of truth for the separate
// Lantern service link; it opens in a new tab and SOS never depends on it.
const LANTERN_CONFIG = Object.freeze({
  name: "Lantern",
  description: "Offline voice calls, video calls and chat.",
  url: "https://192.168.4.3:8443",
});

(function initLanternLink() {
  const link = $("lantern-link");
  if (!link) return;
  link.href = LANTERN_CONFIG.url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  link.title = `${LANTERN_CONFIG.name} (opens in a new tab)`;
  link.setAttribute(
    "aria-label",
    `${LANTERN_CONFIG.name}: ${LANTERN_CONFIG.description} (opens in a new tab)`,
  );
  const name = link.querySelector("[data-lantern-name]");
  if (name) name.textContent = LANTERN_CONFIG.name;
  const description = link.querySelector("[data-lantern-description]");
  if (description) description.textContent = LANTERN_CONFIG.description;
})();
const ls = (k, v) => {
  try {
    return v === undefined
      ? localStorage.getItem(k)
      : localStorage.setItem(k, v);
  } catch (e) {}
};

// Optional FastAPI base URL (e.g. ?api=http://192.168.1.20:8000). When the
// phone can reach the laptop, voice is uploaded and played directly over HTTP.
// On the node's captive Wi-Fi the page automatically falls back to the node's
// chunked ESP-NOW transfer.
const apiBase = (() => {
  const q =
    new URLSearchParams(location.search).get("api") ||
    ls("net0_api_base") ||
    "";
  const base = q.replace(/\/+$/, "");
  if (base) ls("net0_api_base", base);
  return base;
})();

// Backend Category numbers (portal-end/backend/packets/serial_schema.py).
const CATEGORY = { medical: 1, trapped: 2, fire: 3, other: 8 };
const LABELS = {
  medical: "Medical",
  fire: "Fire",
  trapped: "Trapped",
  other: "Other",
};
const state = { emergency: null, people: 1 };

// ---------- user ID ----------
// localStorage + cookie; the Wi-Fi sign-in popup wipes both, so the node also
// remembers this phone (by MAC) and /whoami hands back the same ID.
// ?id= carries it from the http:// page to the https:// one (separate storage).
let userId = (() => {
  let id = new URLSearchParams(location.search).get("id") || ls("net0_user_id");
  if (!id) {
    const m = document.cookie.match(/(?:^|; )net0_user_id=(\d+)/);
    if (m) id = m[1];
  }
  id = parseInt(id, 10);
  return id >= 1 && id <= 65535 ? id : 0;
})();

function saveId(id) {
  userId = id;
  ls("net0_user_id", id);
  document.cookie = `net0_user_id=${id}; max-age=31536000; path=/`;
  $("user-id").textContent = id;
}

async function syncUserId() {
  try {
    const data = await (await fetch(`/whoami?id=${userId}`)).json();
    saveId(data.user_id);
    if (data.node)
      $("node-status").textContent = `Connected to local node ${data.node}`;
    return data;
  } catch (e) {
    saveId(userId || 1 + Math.floor(Math.random() * 65535)); // node unreachable
    return {};
  }
}

// ---------- GPS ----------
// Only https:// pages get location; on http:// we link to the node's https page.
// Sign-in popups can't ask for permission at all (the request never answers),
// so detect them and tell the user to open their real browser instead.
const gps = $("gps");
let fix = null;
const ua = navigator.userAgent;
const isIphone = /iPhone|iPad|iPod/.test(ua);
// iPhone popup has no "Safari/" in its UA; Android's popup is a WebView ("; wv)").
const inSignInPopup = (isIphone && !/Safari\//.test(ua)) || /; wv\)/.test(ua);

function showOpenBrowserHelp() {
  const steps = isIphone
    ? 'tap Cancel (top right) → "Use Without Internet", then open Safari'
    : "close this window (stay connected), then open Chrome";
  gps.className = "gps";
  gps.textContent =
    `\u{1F4CD} GPS doesn't work in this sign-in window. To add it: ${steps} and go to ` +
    `https://192.168.4.1 (tap "Show details" → "visit this website" if warned). ` +
    `You can still send your SOS here without GPS.`;
}

function startGps() {
  if (!navigator.geolocation) {
    gps.textContent =
      "GPS not supported on this browser. Describe where you are.";
    return;
  }
  gps.textContent = "Getting GPS location... (allow location access)";
  let answered = false;
  navigator.geolocation.watchPosition(
    (pos) => {
      answered = true;
      if (!fix || pos.coords.accuracy <= fix.accuracy) fix = pos.coords;
      gps.textContent = `\u{1F4CD} GPS location found (within ${Math.round(fix.accuracy)} m)`;
      gps.className = "gps ok";
    },
    (err) => {
      answered = true;
      if (!fix)
        gps.textContent =
          err.code === err.PERMISSION_DENIED
            ? isIphone
              ? "Location blocked. Turn on Settings → Privacy → Location Services → Safari Websites, then reload. Or describe where you are."
              : "Location blocked. Allow location for this site in the browser, then reload. Or describe where you are."
            : "No GPS fix yet (try near a window). Describe where you are.";
    },
    { enableHighAccuracy: true, maximumAge: 30000, timeout: 30000 },
  );
  // No prompt and no answer after 10 s: this browser can't do location.
  setTimeout(() => {
    if (!answered) showOpenBrowserHelp();
  }, 10000);
}

syncUserId().then((info) => {
  pollChat();
  if (inSignInPopup && info.https) showOpenBrowserHelp();
  else if (window.isSecureContext) startGps();
  else if (info.https) {
    gps.textContent = "";
    const a = document.createElement("a");
    a.href = `${info.https}?id=${userId}`;
    a.textContent = "\u{1F4CD} Share my GPS location (opens secure page)";
    gps.appendChild(a);
  } else
    gps.textContent = "GPS not available on this node. Describe where you are.";
});

// ---------- request screen ----------
const opts = [...document.querySelectorAll(".opt")];
const details = $("details");
const showMsg = (id, text) => {
  $(id).textContent = text;
  $(id).classList.toggle("on", !!text);
};
const counter = (input, id) =>
  input.addEventListener("input", () => {
    $(id).textContent = input.value.length;
  });

function selectEmergency(type) {
  state.emergency = type;
  opts.forEach((b) => {
    const on = b.dataset.emergency === type;
    b.classList.toggle("sel", on);
    b.setAttribute("aria-pressed", on);
  });
  // "Other" needs a description; for the rest details are a bonus.
  $("details-label").textContent =
    type === "other" ? "Describe the issue" : "Details (optional)";
  if (type === "other") details.focus();
  $("emergency-selection").classList.remove("bad");
  showMsg("emergency-message", "");
}

function changePeople(d) {
  state.people = Math.min(255, Math.max(1, state.people + d));
  $("people-count").textContent = state.people;
}

opts.forEach((b) =>
  b.addEventListener("click", () => selectEmergency(b.dataset.emergency)),
);
$("decrement-people").addEventListener("click", () => changePeople(-1));
$("increment-people").addEventListener("click", () => changePeople(1));
counter(details, "details-count");

// ---------- sending ----------
let pollingFor = null; // msg_id we're waiting on

function setDeliveryStatus(text, ok) {
  $("delivery-status").textContent = text;
  $("delivery-status").className = ok ? "st" : "st waiting";
  $("confirmation-mark").textContent = ok ? "✓" : "…";
  $("confirmation-mark").className = ok ? "mark" : "mark pending";
  $("confirmation-header").textContent = ok ? "SOS DELIVERED" : "SOS SENT";
  $("confirmation-text").textContent = ok
    ? "Responders have received your emergency request."
    : "Your request is on its way through the local emergency network.";
}

// The node keeps resending until the gateway ACKs, even if this page closes.
async function waitForDelivery(msgId) {
  pollingFor = msgId;
  for (let i = 0; i < 60 && pollingFor === msgId; i++) {
    // ~2 minutes
    await sleep(2000);
    try {
      const data = await (await fetch(`/status?id=${msgId}`)).json();
      if (pollingFor !== msgId) return;
      if (data.delivered)
        return setDeliveryStatus("Delivered to responders.", true);
      setDeliveryStatus(
        `Transmitting through the local emergency network... (attempt ${data.attempts})`,
        false,
      );
    } catch (e) {} // lost Wi-Fi for a moment; keep trying
  }
  if (pollingFor === msgId)
    setDeliveryStatus(
      "Not confirmed yet. The node will keep retrying on its own, even if you close this page.",
      false,
    );
}

function setRow(id, text) {
  $(`confirmation-${id}-row`).hidden = !text;
  $(`confirmation-${id}`).textContent = text;
}

function showConfirmation(msgId, sentWithGps) {
  $("confirmation-emergency").textContent = LABELS[state.emergency];
  $("confirmation-people").textContent = state.people;
  setRow(
    "location",
    [$("location").value.trim(), sentWithGps ? "GPS location shared" : ""]
      .filter(Boolean)
      .join(" · "),
  );
  setRow("issue", details.value.trim());
  setReportId(msgId);
  setDeliveryStatus(
    "Transmitting through the local emergency network...",
    false,
  );
  showScreen(true);
}

function showScreen(confirming) {
  $("request-screen").classList.toggle("active", !confirming);
  $("confirmation-screen").classList.toggle("active", confirming);
  $("new-report-block").hidden = !confirming;
  updateChatVisibility();
  scrollTo(0, 0);
}

// POST a form; throws with the node's error text on failure. Button shows SENDING... meanwhile.
async function post(url, body, button, errId) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "SENDING...";
  showMsg(errId, "");
  try {
    const res = await fetch(url, {
      method: "POST",
      body: new URLSearchParams(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Send failed");
    saveId(data.user_id);
    return data;
  } catch (err) {
    showMsg(errId, `Could not send: ${err.message}. Try again.`);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

// Remembered so the next report (or a reload) doesn't ask again.
const civilianName = $("civilian-name");
civilianName.value = ls("net0_name") || "";
civilianName.addEventListener("input", () =>
  civilianName.setCustomValidity(""),
);

$("send-sos").addEventListener("click", async () => {
  civilianName.setCustomValidity(
    civilianName.value.trim() ? "" : "Please enter your name.",
  );
  if (!civilianName.reportValidity()) return;
  if (!state.emergency) {
    $("emergency-selection").classList.add("bad");
    return showMsg(
      "emergency-message",
      "Please select an emergency type first.",
    );
  }
  if (state.emergency === "other" && !details.value.trim()) {
    showMsg("emergency-message", "Please describe the issue.");
    return details.focus();
  }
  ls("net0_name", civilianName.value.trim());
  const body = {
    id: userId,
    name: civilianName.value.trim(),
    category: CATEGORY[state.emergency],
    people: state.people,
    location: $("location").value.trim(),
    message: details.value.trim(),
  };
  if (fix)
    Object.assign(body, {
      lat: fix.latitude,
      lon: fix.longitude,
      acc: Math.round(fix.accuracy),
    });
  const data = await post("/send", body, $("send-sos"), "emergency-message");
  if (data) {
    showConfirmation(data.msg_id, data.gps);
    waitForDelivery(data.msg_id);
  }
});

// Back to the form, keeping type/people/location; small updates go through chat.
$("send-update").addEventListener("click", () => {
  pollingFor = null;
  details.value = "";
  $("details-count").textContent = "0";
  showScreen(false);
});

// ---------- messages with responders ----------
// The node keeps the last 16 lines per node; we poll /messages for our user ID
// and redraw. Replies are about our latest report (reply_to).
let reportId = ls("net0_report_id") || ""; // hex msg_id of our latest SOS
let chatLines = [];
const shownSeqs = new Set();
let firstChatLoad = true;

function setReportId(id) {
  reportId = id;
  $("report-id").textContent = id;
  ls("net0_report_id", id);
}
if (reportId) $("report-id").textContent = reportId;

function updateChatVisibility() {
  // Always on the confirmation screen; on the form only once there's something to read.
  $("chat").hidden = !(
    $("confirmation-screen").classList.contains("active") || chatLines.length
  );
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  e.className = cls;
  e.textContent = text;
  return e;
}

function renderChat() {
  const log = $("chat-log");
  const existing = new Map();
  log.querySelectorAll(".bub").forEach((b) => existing.set(b.dataset.seq, b));
  $("chat-empty").hidden = chatLines.length > 0;
  let gotNew = false;
  for (const m of chatLines) {
    const key = String(m.seq);
    const mine = m.from === "you";
    let b = existing.get(key);
    if (b) {
      existing.delete(key);
      if (mine) {
        const tick = b.querySelector(".bs");
        if (tick) {
          tick.textContent = m.delivered
            ? "✓ Delivered to responders"
            : "Sending through the network...";
          tick.className = m.delivered ? "bs ok" : "bs";
        }
      }
      continue;
    }
    b = el("div", mine ? "bub out" : "bub in");
    b.dataset.seq = key;
    b.append(
      el("span", "who", mine ? "You" : m.sender || "Responders"),
      m.text,
    );
    if (m.audio && !mine && m.voice_id) {
      const player = document.createElement("audio");
      player.controls = true;
      player.preload = "metadata";
      const nodeSrc = `/voice?id=${userId}&voice_id=${m.voice_id}`;
      const voiceId = parseInt(m.voice_id, 16);
      let httpSrc = "";
      if (apiBase && voiceId) {
        httpSrc = `${apiBase}/api/messages/${voiceId}/audio?user_id=${userId}`;
      }
      player.src = httpSrc || nodeSrc;
      let stage = 0; // 0 = trying HTTP, 1 = trying node file, 2 = unavailable
      player.addEventListener("error", () => {
        if (stage === 0 && httpSrc) {
          stage = 1;
          player.src = nodeSrc;
        } else if (stage < 2) {
          stage = 2;
          const note = el(
            "span",
            "bs",
            "Voice message saved on the portal server; connect to the portal to play it.",
          );
          b.append(note);
        }
      });
      b.append(player);
    }
    if (mine)
      b.append(
        el(
          "span",
          m.delivered ? "bs ok" : "bs",
          m.delivered
            ? "✓ Delivered to responders"
            : "Sending through the network...",
        ),
      );
    else if (!shownSeqs.has(m.seq) && !firstChatLoad) {
      b.classList.add("new");
      gotNew = true;
    }
    shownSeqs.add(m.seq);
    log.appendChild(b);
  }
  existing.forEach((b) => b.remove());
  firstChatLoad = false;
  updateChatVisibility();
  if (gotNew) {
    if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
    $("chat").scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

let chatBusy = false;
async function pollChat() {
  if (!userId || chatBusy) return;
  chatBusy = true;
  try {
    // after=0: fetch the whole (small) log so "Delivered" ticks update too.
    chatLines =
      (await (await fetch(`/messages?id=${userId}&after=0`)).json()).messages ||
      [];
    renderChat();
  } catch (e) {} // lost Wi-Fi for a moment; try next time
  chatBusy = false;
}
setInterval(pollChat, 3000);

const chatText = $("chat-text");
counter(chatText, "chat-count");

$("chat-send").addEventListener("click", async () => {
  const text = chatText.value.trim();
  if (!text) {
    showMsg("chat-error", "Type a message first.");
    return chatText.focus();
  }
  if (
    await post(
      "/reply",
      { id: userId, reply_to: reportId || "0", text },
      $("chat-send"),
      "chat-error",
    )
  ) {
    chatText.value = "";
    $("chat-count").textContent = "0";
    await pollChat();
  }
});

// ---------- streamed voice messages ----------
// The browser records with MediaRecorder, previews locally, and uploads the
// raw audio body directly when the FastAPI portal is reachable. Otherwise the
// recording falls back to the node's bounded ESP-NOW chunks (255 x 240 B).
const VOICE_CHUNK = 240;
const VOICE_MAX_BYTES = 255 * VOICE_CHUNK;
const VOICE_AUDIO_TYPES = new Set([
  "audio/webm",
  "audio/ogg",
  "audio/mp4",
  "audio/mpeg",
  "audio/wav",
  "audio/x-wav",
]);
// Ordered by backend support and browser/Android Chrome compatibility.
const VOICE_MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/ogg;codecs=opus",
  "audio/webm",
  "audio/mp4;codecs=mp4a.40.2",
  "audio/mp4",
  "audio/ogg",
  "audio/mpeg",
  "audio/wav",
];

let voiceRecorder = null;
let voiceStream = null;
let voiceChunks = [];
let voiceStarted = 0;
let voiceDurationMs = 0;
let voiceBlob = null;
let voiceUrl = null;
let voiceTimer = null;
let voiceStarting = false;
let voiceStopping = false;
let voiceRecordingActive = false;
let voiceUploading = false;
let voiceActionId = 0;
let voiceXhr = null;
let voiceMeshAbort = null;

function audioBaseType(type) {
  return String(type || "").split(";")[0].trim().toLowerCase();
}

function pickVoiceMimeType() {
  if (typeof MediaRecorder === "undefined") return "";
  if (typeof MediaRecorder.isTypeSupported !== "function") return "";
  for (const candidate of VOICE_MIME_CANDIDATES) {
    try {
      if (MediaRecorder.isTypeSupported(candidate)) return candidate;
    } catch (e) {}
  }
  return "";
}

function formatVoiceElapsed(ms) {
  const whole = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(whole / 60);
  return `${minutes}:${String(whole % 60).padStart(2, "0")}`;
}

function voiceCaptureError(err) {
  const name = err && err.name;
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError")
    return "Microphone permission was denied. Allow microphone access for this page, then try again.";
  if (name === "NotFoundError" || name === "DevicesNotFoundError")
    return "No microphone was found on this device.";
  if (name === "NotReadableError" || name === "TrackStartError")
    return "The microphone is busy or could not be opened. Close other recording apps and try again.";
  if (name === "OverconstrainedError" || name === "ConstraintNotSatisfiedError")
    return "This microphone does not meet the recording requirements.";
  if (name === "AbortError") return "Microphone access was interrupted. Try again.";
  const detail = err && err.message ? `: ${err.message}` : "";
  return `Could not start recording${detail || ". Try again."}`;
}

function clearVoiceTimer() {
  if (voiceTimer) {
    clearInterval(voiceTimer);
    voiceTimer = null;
  }
}

function releaseVoiceStream() {
  if (voiceStream) {
    const stream = voiceStream;
    voiceStream = null;
    stream.getTracks().forEach((track) => {
      try {
        track.stop();
      } catch (e) {}
    });
  }
}

function setVoiceProgress(value) {
  const bar = $("voice-progress");
  if (value == null) {
    bar.hidden = true;
    bar.value = 0;
    return;
  }
  bar.hidden = false;
  if (value === "indeterminate") {
    bar.removeAttribute("value");
  } else {
    bar.max = 100;
    bar.value = Math.max(0, Math.min(100, Number(value) || 0));
  }
}

function voiceStatus(text, tone = "") {
  const status = $("voice-status");
  const box = $("voice-box");
  status.textContent = text || "";
  status.className = `note voice-status${tone ? ` ${tone}` : ""}`;
  $("voice-dot").hidden = tone !== "recording";
  if (text) box.hidden = false;
  else if (
    !$("voice-preview").hidden ||
    !$("voice-send").hidden ||
    !$("voice-stop").hidden ||
    !$("voice-cancel").hidden ||
    !$("voice-progress").hidden
  )
    box.hidden = false;
  else box.hidden = true;
}

function syncVoiceControls() {
  const record = $("voice-record");
  const stop = $("voice-stop");
  const cancel = $("voice-cancel");
  const send = $("voice-send");
  const preview = $("voice-preview");
  const recording = Boolean(
    voiceRecorder && voiceRecorder.state !== "inactive",
  );
  const hasVoice = Boolean(voiceBlob && voiceBlob.size);
  record.disabled = voiceStarting || voiceUploading || recording;
  record.classList.toggle("recording", recording);
  record.setAttribute(
    "aria-label",
    recording ? "Recording voice message" : "Record voice message",
  );
  record.title = recording ? "Recording voice message..." : "Record voice message";
  stop.hidden = !recording;
  stop.disabled = !recording || voiceStopping || voiceUploading;
  stop.textContent = voiceStopping ? "STOPPING..." : "STOP RECORDING";
  cancel.hidden = !(recording || hasVoice || voiceUploading || voiceStarting);
  cancel.disabled = false;
  cancel.textContent =
    hasVoice && !recording && !voiceUploading ? "DISCARD" : "CANCEL";
  send.hidden = !hasVoice || recording;
  send.disabled = !hasVoice || recording || voiceUploading;
  send.textContent = voiceUploading ? "SENDING..." : "SEND VOICE";
  preview.hidden = !hasVoice || !voiceUrl;
  if (!preview.hidden) preview.controls = true;
}

function resetVoiceState({ keepStatus = false } = {}) {
  clearVoiceTimer();
  voiceStarting = false;
  voiceStopping = false;
  voiceRecordingActive = false;
  voiceChunks = [];
  voiceStarted = 0;
  voiceDurationMs = 0;
  voiceBlob = null;
  releaseVoiceStream();
  const preview = $("voice-preview");
  try {
    preview.pause();
  } catch (e) {}
  preview.removeAttribute("src");
  try {
    preview.load();
  } catch (e) {}
  if (voiceUrl) {
    URL.revokeObjectURL(voiceUrl);
    voiceUrl = null;
  }
  setVoiceProgress(null);
  if (!keepStatus) voiceStatus("", "");
  syncVoiceControls();
  if (!keepStatus) voiceStatus("", "");
}

function updateVoiceRecordingStatus() {
  if (!voiceRecordingActive || voiceStopping || voiceUploading) return;
  const elapsed = Math.max(0, Date.now() - voiceStarted);
  voiceStatus(`Recording... ${formatVoiceElapsed(elapsed)}`, "recording");
}

async function startVoiceRecording() {
  if (voiceUploading || voiceStarting || voiceRecordingActive) return;
  if (!window.isSecureContext) {
    voiceStatus(
      `Voice recording needs the secure page: open https://192.168.4.1/?id=${userId}`,
      "error",
    );
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof window.MediaRecorder === "undefined") {
    voiceStatus(
      "Voice recording is not supported by this browser. Open this page in Chrome or Safari over HTTPS.",
      "error",
    );
    return;
  }
  const actionId = ++voiceActionId;
  voiceRecorder = null;
  resetVoiceState({ keepStatus: true });
  voiceStarting = true;
  voiceStatus("Requesting microphone permission...", "busy");
  setVoiceProgress("indeterminate");
  syncVoiceControls();

  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (err) {
    if (actionId !== voiceActionId) return;
    voiceStarting = false;
    setVoiceProgress(null);
    voiceStatus(voiceCaptureError(err), "error");
    syncVoiceControls();
    return;
  }
  if (actionId !== voiceActionId) {
    stream.getTracks().forEach((track) => {
      try {
        track.stop();
      } catch (e) {}
    });
    return;
  }
  voiceStream = stream;

  const chosenType = pickVoiceMimeType();
  const options = { audioBitsPerSecond: 24000 };
  if (chosenType) options.mimeType = chosenType;
  let rec;
  try {
    try {
      rec = new MediaRecorder(stream, options);
    } catch (err) {
      if (!chosenType) throw err;
      rec = new MediaRecorder(stream, { audioBitsPerSecond: 24000 });
    }
  } catch (err) {
    releaseVoiceStream();
    if (actionId !== voiceActionId) return;
    voiceStarting = false;
    setVoiceProgress(null);
    voiceStatus(
      `Could not start the microphone recorder: ${voiceCaptureError(err)}`,
      "error",
    );
    syncVoiceControls();
    return;
  }

  voiceRecorder = rec;
  voiceChunks = [];
  voiceDurationMs = 0;
  voiceBlob = null;
  voiceStarted = Date.now();
  voiceStarting = false;
  voiceStopping = false;
  voiceRecordingActive = true;
  setVoiceProgress(null);

  rec.ondataavailable = (event) => {
    if (event.data && event.data.size) voiceChunks.push(event.data);
  };
  rec.onerror = (event) => {
    if (voiceRecorder !== rec) return;
    const error = (event && event.error) || new Error("Recorder error");
    voiceActionId++;
    voiceRecorder = null;
    voiceRecordingActive = false;
    voiceStarting = false;
    voiceStopping = false;
    clearVoiceTimer();
    releaseVoiceStream();
    resetVoiceState({ keepStatus: true });
    voiceStatus(`Recording failed: ${voiceCaptureError(error)}`, "error");
    syncVoiceControls();
  };
  rec.onstop = () => {
    const isCurrent = actionId === voiceActionId && voiceRecorder === rec;
    releaseVoiceStream();
    clearVoiceTimer();
    if (!isCurrent) return;
    voiceRecorder = null;
    voiceRecordingActive = false;
    voiceStopping = false;
    const durationMs = Math.max(0, Date.now() - voiceStarted);
    const rawChunks = voiceChunks;
    voiceChunks = [];
    const recordedType =
      audioBaseType(rec.mimeType) || audioBaseType(chosenType);
    if (recordedType && !VOICE_AUDIO_TYPES.has(recordedType)) {
      resetVoiceState({ keepStatus: true });
      voiceStatus(
        `This browser recorded ${recordedType}, which the portal does not accept. Try Chrome or Safari.`,
        "error",
      );
      syncVoiceControls();
      return;
    }
    const blob = new Blob(rawChunks, {
      type: recordedType || audioBaseType(chosenType) || "audio/webm",
    });
    if (!blob.size) {
      resetVoiceState({ keepStatus: true });
      voiceStatus(
        "No audio was captured. Hold the phone near your mouth and try again.",
        "error",
      );
      syncVoiceControls();
      return;
    }
    voiceBlob = blob;
    voiceDurationMs = durationMs;
    voiceUrl = URL.createObjectURL(blob);
    $("voice-preview").src = voiceUrl;
    setVoiceProgress(null);
    syncVoiceControls();
    voiceStatus(
      `Recording ready (${formatVoiceElapsed(durationMs)}, ${Math.max(1, Math.ceil(blob.size / 1024))} KB). Preview it, then send.`,
      "ok",
    );
  };

  try {
    // A timeslice keeps chunks flowing on Android Chrome and still flushes the
    // final chunk when stop() is called.
    rec.start(1000);
  } catch (err) {
    voiceActionId++;
    voiceRecorder = null;
    voiceRecordingActive = false;
    voiceStarting = false;
    clearVoiceTimer();
    releaseVoiceStream();
    resetVoiceState({ keepStatus: true });
    voiceStatus(`Could not start recording: ${voiceCaptureError(err)}`, "error");
    syncVoiceControls();
    return;
  }
  syncVoiceControls();
  updateVoiceRecordingStatus();
  voiceTimer = setInterval(updateVoiceRecordingStatus, 250);
}

function stopVoiceRecording() {
  const rec = voiceRecorder;
  if (!rec || rec.state === "inactive" || voiceStopping) return;
  voiceStopping = true;
  clearVoiceTimer();
  voiceStatus(
    `Finishing recording... ${formatVoiceElapsed(Date.now() - voiceStarted)}`,
    "busy",
  );
  syncVoiceControls();
  try {
    rec.stop();
  } catch (err) {
    voiceActionId++;
    voiceRecorder = null;
    voiceRecordingActive = false;
    voiceStopping = false;
    releaseVoiceStream();
    resetVoiceState({ keepStatus: true });
    voiceStatus(`Could not stop recording: ${voiceCaptureError(err)}`, "error");
    syncVoiceControls();
  }
}

function cancelVoiceAction() {
  const wasUploading = voiceUploading;
  const wasRecording = voiceRecordingActive || Boolean(voiceRecorder);
  voiceActionId++;
  clearVoiceTimer();
  if (voiceXhr) {
    try {
      voiceXhr.abort();
    } catch (e) {}
    voiceXhr = null;
  }
  if (voiceMeshAbort) {
    try {
      voiceMeshAbort.abort();
    } catch (e) {}
    voiceMeshAbort = null;
  }
  const rec = voiceRecorder;
  voiceRecorder = null;
  voiceUploading = false;
  voiceRecordingActive = false;
  voiceStarting = false;
  voiceStopping = false;
  voiceChunks = [];
  releaseVoiceStream();
  if (rec && rec.state !== "inactive") {
    try {
      rec.stop();
    } catch (e) {}
  }
  resetVoiceState({ keepStatus: true });
  setVoiceProgress(null);
  voiceStatus(
    wasRecording
      ? "Voice recording cancelled."
      : wasUploading
        ? "Voice upload cancelled."
        : "Voice message discarded.",
    "",
  );
  syncVoiceControls();
}

function parseUploadError(status, text) {
  if (text) {
    try {
      const body = JSON.parse(text);
      if (typeof body?.detail === "string" && body.detail.trim()) return body.detail.trim();
      if (Array.isArray(body?.detail)) {
        const message = body.detail
          .map((item) => item?.msg || item?.detail || "")
          .filter(Boolean)
          .join("; ");
        if (message) return message;
      }
    } catch (e) {}
    const trimmed = String(text).trim();
    if (trimmed && trimmed.length <= 240) return trimmed;
  }
  return `Upload failed (HTTP ${status})`;
}

function uploadVoiceDirect(blob, durationMs, onProgress) {
  return new Promise((resolve, reject) => {
    const params = new URLSearchParams({
      user_id: String(userId),
      direction: "uplink",
      sender: ls("net0_name") || "Civilian",
      reply_to: String(parseInt(reportId, 16) || 0),
      duration_ms: String(Math.max(0, Math.round(durationMs))),
      transport: "http",
    });
    const xhr = new XMLHttpRequest();
    voiceXhr = xhr;
    let settled = false;
    const finish = (callback, value) => {
      if (settled) return;
      settled = true;
      if (voiceXhr === xhr) voiceXhr = null;
      callback(value);
    };
    xhr.open("POST", `${apiBase}/api/messages/voice?${params.toString()}`, true);
    xhr.setRequestHeader("Content-Type", blob.type || "audio/webm");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0)
        onProgress(Math.min(99, Math.round((event.loaded / event.total) * 100)));
      else onProgress(null);
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        let data = null;
        try {
          data = JSON.parse(xhr.responseText || "{}");
        } catch (e) {}
        if (
          !data ||
          typeof data.id !== "number" ||
          !data.audio ||
          data.audio.size_bytes !== blob.size
        ) {
          const error = new Error("The portal did not confirm the voice upload.");
          error.isHttpError = true;
          finish(reject, error);
          return;
        }
        onProgress(100);
        finish(resolve, data);
        return;
      }
      const error = new Error(parseUploadError(xhr.status, xhr.responseText));
      error.status = xhr.status;
      error.isHttpError = true;
      finish(reject, error);
    };
    xhr.onerror = () => {
      const error = new Error("Could not reach the portal server.");
      error.isNetworkError = true;
      finish(reject, error);
    };
    xhr.ontimeout = () => {
      const error = new Error("The voice upload timed out.");
      error.isNetworkError = true;
      finish(reject, error);
    };
    xhr.onabort = () => {
      const error = new Error("Voice upload cancelled.");
      error.isAbort = true;
      finish(reject, error);
    };
    try {
      xhr.send(blob);
    } catch (err) {
      finish(reject, err);
    }
  });
}

async function waitForAudioDelivery(msgId, actionId) {
  for (let tries = 0; tries < 80; tries++) {
    if (actionId !== voiceActionId) return false;
    await sleep(250);
    if (actionId !== voiceActionId) return false;
    try {
      const status = await (await fetch(`/status?id=${msgId}`)).json();
      if (status.delivered) return true;
    } catch (e) {}
  }
  return false;
}

async function uploadVoice() {
  if (voiceUploading || !voiceBlob || !voiceBlob.size) return;
  const blob = voiceBlob;
  const durationMs =
    voiceDurationMs || Math.max(0, Date.now() - (voiceStarted || Date.now()));
  const duration = Math.ceil(durationMs / 1000);
  const actionId = ++voiceActionId;
  voiceUploading = true;
  syncVoiceControls();
  setVoiceProgress(0);
  voiceStatus("Preparing voice upload...", "busy");
  try {
    // Primary path: upload directly to FastAPI when the laptop is reachable.
    if (apiBase) {
      voiceStatus("Uploading voice to the portal server...", "busy");
      setVoiceProgress(0);
      try {
        await uploadVoiceDirect(blob, durationMs, (percent) => {
          if (actionId !== voiceActionId) return;
          if (percent == null) {
            setVoiceProgress("indeterminate");
            voiceStatus("Uploading voice to the portal server...", "busy");
          } else if (percent < 100) {
            setVoiceProgress(percent);
            voiceStatus(
              `Uploading voice to the portal server... ${percent}%`,
              "busy",
            );
          } else {
            setVoiceProgress(100);
            voiceStatus(
              "Upload complete; waiting for portal confirmation...",
              "busy",
            );
          }
        });
        if (actionId !== voiceActionId) return;
        resetVoiceState({ keepStatus: true });
        voiceUploading = false;
        syncVoiceControls();
        voiceStatus("Voice message uploaded to the portal for responders.", "ok");
        await pollChat();
        return;
      } catch (directError) {
        if (actionId !== voiceActionId || directError?.isAbort) return;
        // A reachable server rejecting the recording is a real error, not a
        // reason to re-send it through the mesh.
        if (directError?.isHttpError) throw directError;
        voiceStatus(
          "Portal server unreachable; trying the emergency mesh fallback...",
          "busy",
        );
      }
    }

    // Offline fallback: compressed chunks through the node over ESP-Now.
    if (blob.size > VOICE_MAX_BYTES) {
      throw new Error(
        apiBase
          ? "The portal server could not be reached, and this recording is too long for the emergency mesh. Record a shorter message."
          : `Recording is too long for the emergency mesh (max ${Math.floor(VOICE_MAX_BYTES / 1024)} KB). Record a shorter message or connect to the portal server.`,
      );
    }
    const baseType = audioBaseType(blob.type);
    const codec = baseType === "audio/ogg" ? 2 : baseType === "audio/mp4" ? 3 : 1;
    const chunks = Math.ceil(blob.size / VOICE_CHUNK);
    voiceMeshAbort = new AbortController();
    const signal = voiceMeshAbort.signal;
    voiceStatus("Starting emergency mesh voice transfer...", "busy");
    setVoiceProgress(0);
    const metaRes = await fetch("/voice/start", {
      method: "POST",
      body: new URLSearchParams({
        id: userId,
        reply_to: reportId || "0",
        codec,
        chunks,
        duration_s: duration,
      }),
      signal,
    });
    const meta = await metaRes.json().catch(() => ({}));
    if (!metaRes.ok || !meta.voice_id)
      throw new Error(meta.error || "Unable to start voice message on the node");
    for (let i = 0; i < chunks; i++) {
      if (actionId !== voiceActionId) return;
      voiceStatus(
        `Sending voice part ${i + 1} of ${chunks} through the emergency mesh...`,
        "busy",
      );
      setVoiceProgress(Math.round((i / chunks) * 100));
      const part = blob.slice(i * VOICE_CHUNK, (i + 1) * VOICE_CHUNK);
      const response = await fetch(
        `/voice/chunk?id=${userId}&voice_id=${meta.voice_id}&index=${i}`,
        { method: "POST", body: part, signal },
      );
      const result = await response.json().catch(() => ({}));
      if (!response.ok || !result.msg_id)
        throw new Error(result.error || "Voice part was rejected by the node");
      if (!(await waitForAudioDelivery(result.msg_id, actionId)))
        throw new Error(
          "Voice delivery was not confirmed by the gateway. Try again when the mesh is ready.",
        );
      if (actionId !== voiceActionId) return;
      setVoiceProgress(Math.round(((i + 1) / chunks) * 100));
    }
    if (actionId !== voiceActionId) return;
    resetVoiceState({ keepStatus: true });
    voiceUploading = false;
    syncVoiceControls();
    voiceStatus(
      "Voice message delivered to responders through the emergency mesh.",
      "ok",
    );
    await pollChat();
  } catch (e) {
    if (actionId !== voiceActionId || e?.name === "AbortError" || e?.isAbort)
      return;
    setVoiceProgress(null);
    voiceStatus(`Could not send voice: ${e?.message || "please try again."}`, "error");
  } finally {
    if (actionId === voiceActionId) {
      voiceUploading = false;
      voiceXhr = null;
      voiceMeshAbort = null;
      setVoiceProgress(null);
      syncVoiceControls();
    }
  }
}

$("voice-record").addEventListener("click", () => {
  void startVoiceRecording();
});
$("voice-stop").addEventListener("click", stopVoiceRecording);
$("voice-cancel").addEventListener("click", cancelVoiceAction);
$("voice-send").addEventListener("click", () => {
  void uploadVoice();
});
window.addEventListener("pagehide", () => {
  voiceActionId++;
  clearVoiceTimer();
  if (voiceXhr) {
    try {
      voiceXhr.abort();
    } catch (e) {}
    voiceXhr = null;
  }
  if (voiceMeshAbort) {
    try {
      voiceMeshAbort.abort();
    } catch (e) {}
    voiceMeshAbort = null;
  }
  releaseVoiceStream();
  if (voiceUrl) {
    URL.revokeObjectURL(voiceUrl);
    voiceUrl = null;
  }
});
