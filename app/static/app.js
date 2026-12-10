"use strict";
// Ops console: call queue, live voice/text call, order panel. Vanilla JS; all dynamic text goes through textContent.

const $ = (id) => document.getElementById(id);
const rupees = (v) => "₹" + Math.round(v).toLocaleString("en-IN");

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let res;
  try {
    res = await fetch(path, options);
  } catch {
    throw new Error("Cannot reach the server. Is it running? Start it with: .venv/bin/python -m app.server");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : res.statusText);
  return data;
}

// ---------------------------------------------------------------- state
let callId = null;
let state = null; // latest session.state() from the server
let busy = false; // waiting for the agent
let showBlocked = false;
let pendingText = null;

function setStatus(message, isError = false) {
  const node = $("status");
  node.textContent = message || "";
  node.className = isError ? "error" : "muted";
}

// ---------------------------------------------------------------- call queue
async function loadPlan() {
  const data = await api("/api/plan");
  $("demo-time").textContent = "Demo time: " + data.now.replace("T", " ");
  const eligible = data.rows.filter((r) => r.eligible);
  const blocked = data.rows.filter((r) => !r.eligible);
  $("queue-count").textContent = `${eligible.length} eligible of ${data.rows.length}`;

  const queue = $("queue");
  queue.replaceChildren();
  queue.append(el("div", "group-head", `Eligible now (${eligible.length})`));
  eligible.forEach((r) => queue.append(queueCard(r)));

  const head = el("div", "group-head");
  head.append(el("span", "", `Blocked (${blocked.length})`));
  const label = el("label");
  const toggle = el("input");
  toggle.type = "checkbox";
  toggle.checked = showBlocked;
  label.append(toggle, " Show blocked");
  head.append(label);
  const blockedBox = el("div");
  blockedBox.hidden = !showBlocked;
  toggle.onchange = () => { showBlocked = toggle.checked; blockedBox.hidden = !showBlocked; };
  blocked.forEach((r) => blockedBox.append(queueCard(r)));
  queue.append(head, blockedBox);
}

function queueCard(r) {
  const live = state && !state.ended && state.retailer.id === r.retailer_id;
  const card = el("div", "card" + (r.eligible ? "" : " blocked") + (live ? " active" : ""));
  const top = el("div", "card-head");
  top.append(el("strong", "", r.name), el("span", "muted", r.retailer_id));
  card.append(top, el("div", "card-meta", `${r.city} · ${r.language} · ${r.window} · score ${r.score}`));

  const foot = el("div", "card-foot");
  if (r.eligible) {
    foot.append(el("span", "", `${r.lines} lines · ${rupees(r.value)}`));
    const call = el("button", "call", "Call");
    call.onclick = () => startCall(r.retailer_id);
    foot.append(call);
    card.append(foot);
    if (r.reasons.length) card.append(el("div", "reasons", r.reasons.join(" · ")));
    return card;
  }
  foot.append(el("span", "blocked-reason", r.blocked_reason));
  if (r.blocked_reason === "Do-not-call") {
    foot.append(el("span", "cannot", "Cannot be called"));
  } else {
    const override = el("button", "ghost", "Call anyway"); // demo override; the server only refuses do-not-call
    override.onclick = () => startCall(r.retailer_id);
    foot.append(override);
  }
  card.append(foot);
  return card;
}

$("dial-form").onsubmit = (event) => {
  event.preventDefault();
  const id = $("dial-id").value.trim().toUpperCase();
  if (id) startCall(id);
};

// ---------------------------------------------------------------- call lifecycle
// Calls live in the server's memory, so a server restart forgets them: start over instead of failing on every click.
function handleCallError(err) {
  if (err.message.startsWith("Unknown call")) {
    callId = null;
    state = null;
    resetCallUI();
    setStatus("The server was restarted, so that call is gone. Start a new call from the queue.", true);
    loadPlan().catch(() => {});
    return;
  }
  setStatus(err.message, true);
}

async function startCall(retailerId) {
  if (busy) return;
  if (state && !state.ended) {
    if (!confirm("End the current call and start a new one?")) return;
    await endCall();
  }
  stopSpeaking();
  abortListening();
  setStatus(`Dialling ${retailerId}…`);
  setBusy(true);
  try {
    const data = await api("/api/calls", { retailer_id: retailerId });
    callId = data.call_id;
    setStatus("");
    setBusy(false);
    renderState(data.state);
    speak(data.agent_text, data.state.language.code);
  } catch (err) {
    setBusy(false);
    setStatus(err.message, true);
  }
  loadPlan().catch(() => {});
}

// `speech` carries the recogniser's confidence and alternative guesses when the words were spoken, not typed.
async function send(text, speech = {}) {
  text = (text || "").trim();
  if (!text || !callId || busy || !state || state.ended) return;
  abortListening();
  stopSpeaking();
  setText("");
  setStatus("");
  setBusy(true, text);
  turnCount++;
  const rested = turnCount - lastFillerTurn > 1; // not on two turns in a row
  const filler = rested ? setTimeout(playFiller, FILLER_AFTER_MS) : null; // only if the reply is not back by then
  try {
    const data = await api(`/api/calls/${callId}/say`, { text, ...speech });
    clearTimeout(filler);
    setBusy(false);
    renderState(data.state);
    speak(data.agent_text, data.state.language.code);
  } catch (err) {
    clearTimeout(filler);
    setBusy(false);
    if (state) renderTranscript(state.transcript);
    handleCallError(err);
  }
}

async function endCall() {
  if (!callId || (state && state.ended)) return;
  stopSpeaking();
  abortListening();
  try {
    renderState((await api(`/api/calls/${callId}/end`, {})).state);
  } catch (err) {
    handleCallError(err);
  }
}

async function resetDemo() {
  if (!confirm("Reset the demo? This clears stock changes, orders and recorded events.")) return;
  stopSpeaking();
  abortListening();
  await api("/api/reset", {});
  callId = null;
  state = null;
  resetCallUI();
  setStatus("Demo reset.");
  loadPlan();
  loadEvents();
}

function setBusy(value, pending = null) {
  busy = value;
  pendingText = value ? pending : null;
  if (value && state) renderTranscript(state.transcript);
  refreshControls();
}

// ---------------------------------------------------------------- rendering
function renderState(s) {
  const justEnded = s.ended && !(state && state.call_id === s.call_id && state.ended);
  state = s;
  callId = s.call_id;
  if (s.ended && voiceMode) stopVoiceMode();
  if (!s.ended) prepareFiller(s.language);
  $("call-title").textContent = `${s.retailer.name} (${s.retailer.id})`;
  $("call-sub").textContent = `${s.retailer.city} · distributor ${s.retailer.distributor_id} · ${s.language.name} (${s.language.code})`
    + (s.ended ? ` · call ended: ${s.disposition}` : "");
  renderTranscript(s.transcript);
  renderOrder(s);
  renderFlags(s.flags);
  renderTools(s.tool_log);
  renderOrderJson(s.order);
  const stage = $("stage");
  stage.textContent = s.stage.replace(/_/g, " ");
  stage.className = "badge " + s.stage;
  refreshControls();
  loadEvents().catch(() => {});
  if (justEnded) loadPlan().catch(() => {});
}

function refreshControls() {
  const live = !!state && !state.ended;
  $("end").disabled = !live;
  $("text").disabled = !live || busy;
  $("send").disabled = !live || busy;
  updateMic();
}

function renderTranscript(turns) {
  const box = $("transcript");
  box.replaceChildren();
  const add = (cls, who, text, extra) => {
    const bubble = el("div", "bubble " + cls);
    bubble.append(el("span", "who", extra ? `${who} · ${extra}` : who), document.createTextNode(text));
    box.append(bubble);
  };
  turns.forEach((t) => {
    if (t.speaker === "agent") {
      const ms = t.latency_ms != null ? `${t.latency_ms} ms` : "";
      add("agent", "Agent", t.text || "(no speech)", t.timing ? `${ms} (${t.timing})` : ms);
    }
    else add("retailer", "Retailer", t.text);
  });
  if (busy) {
    if (pendingText) add("retailer pending", "Retailer", pendingText);
    add("agent pending", "Agent", "thinking…");
  }
  scrollChatToEnd();
}

// Keep the newest message in view: after new messages, and whenever the chat area changes size (status line, text
// box growing). Stops following if the user scrolls up to read, and resumes when they scroll back down.
let followChat = true;
function scrollChatToEnd() {
  const box = $("transcript");
  box.scrollTop = box.scrollHeight;
  followChat = true;
  requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });
}
$("transcript").addEventListener("scroll", () => {
  const box = $("transcript");
  followChat = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
});
if (window.ResizeObserver) {
  new ResizeObserver(() => { if (followChat) $("transcript").scrollTop = $("transcript").scrollHeight; }).observe($("transcript"));
}

function renderOrder(s) {
  renderCurrentOrder(s);
  renderPreviousOrders(s.previous_orders || []);
}

function renderPreviousOrders(lines) {
  const box = $("previous-orders");
  box.replaceChildren(el("h3", "", "Previous orders"));
  if (!lines.length) { box.append(el("div", "muted", "No earlier orders for this retailer.")); return; }
  const table = el("table");
  const headRow = el("tr");
  ["Date", "Product", "Qty", "Value"].forEach((h, i) => headRow.append(el("th", i > 1 ? "num" : "", h)));
  const head = el("thead");
  head.append(headRow);
  const body = el("tbody");
  lines.forEach((l) => {
    const row = el("tr");
    row.append(el("td", "", l.date + (l.source === "this demo" ? " ★" : "")), el("td", "", `${l.product} ${l.pack}`),
               el("td", "num", String(l.qty)), el("td", "num", rupees(l.value)));
    body.append(row);
  });
  table.append(head, body);
  box.append(table);
  if (lines.some((l) => l.source === "this demo")) box.append(el("div", "muted", "★ placed earlier in this demo"));
}

function renderCurrentOrder(s) {
  const panel = $("order-panel");
  panel.replaceChildren();
  panel.className = "";
  const cart = s.cart;
  if (s.order) panel.append(el("div", "badge ok", `Placed: ${s.order.order_id} · ${rupees(s.order.order_value)}`));
  if (!cart.lines.length) {
    if (!s.order) { panel.className = "muted"; panel.append(el("span", "", "No items in the order yet.")); }
    return;
  }
  const table = el("table");
  const headRow = el("tr");
  ["Product", "Qty", "Price", "Value"].forEach((h, i) => headRow.append(el("th", i ? "num" : "", h)));
  const head = el("thead");
  head.append(headRow); // note: append() returns undefined, so it can't be chained
  table.append(head);
  const body = el("tbody");
  cart.lines.forEach((l) => {
    const row = el("tr");
    row.append(el("td", "", `${l.product} ${l.pack}`), el("td", "num", String(l.qty)),
               el("td", "num", rupees(l.unit_price)), el("td", "num", rupees(l.line_value)));
    body.append(row);
  });
  const foot = el("tfoot");
  const total = el("tr");
  total.append(el("td", "", "Total"), el("td"), el("td"), el("td", "num", rupees(cart.total)));
  foot.append(total);
  table.append(body, foot);
  panel.append(table, el("div", "muted", `cart version ${cart.cart_version}`));
}

function renderFlags(flags) {
  const list = $("flags");
  list.replaceChildren();
  flags.forEach((f) => list.append(el("li", "", f)));
}

function renderTools(log) {
  const box = $("tab-tools");
  box.replaceChildren();
  if (!log.length) { box.append(el("div", "muted", "No tool calls yet.")); return; }
  [...log].reverse().forEach((entry) => {
    const failed = entry.result && entry.result.ok === false;
    const details = el("details");
    const summary = el("summary");
    summary.append(el("strong", "", entry.tool), el("span", "badge " + (failed ? "err" : "ok"), failed ? entry.result.error : "ok"));
    const pre = el("pre", "", JSON.stringify({ args: entry.args, result: entry.result }, null, 2));
    details.append(summary, pre);
    box.append(details);
  });
}

function renderOrderJson(order) {
  const box = $("tab-order-json");
  box.replaceChildren();
  if (!order) { box.append(el("div", "muted", "No order placed yet.")); return; }
  box.append(el("pre", "", JSON.stringify(order, null, 2)));
}

async function loadEvents() {
  const events = await api("/api/events");
  const box = $("tab-events");
  box.replaceChildren();
  if (!events.length) { box.append(el("div", "muted", "No events recorded yet.")); return; }
  const skip = new Set(["id", "type", "retailer_id", "call_id", "ts"]);
  events.slice(0, 60).forEach((e) => {
    const item = el("div", "event");
    item.append(el("span", "type", e.type), el("span", "muted", ` · ${e.retailer_id || "-"} · ${e.ts}`));
    const detail = Object.entries(e).filter(([k]) => !skip.has(k)).map(([k, v]) => {
      const text = typeof v === "object" ? JSON.stringify(v) : String(v);
      return `${k}: ${text.length > 120 ? text.slice(0, 117) + "…" : text}`;
    }).join(" · ");
    if (detail) item.append(el("div", "", detail));
    box.append(item);
  });
}

function resetCallUI() {
  $("call-title").textContent = "No active call";
  $("call-sub").textContent = "Pick a retailer from the queue and press Call.";
  $("transcript").replaceChildren();
  $("order-panel").replaceChildren(el("span", "", "No order in progress."));
  $("order-panel").className = "muted";
  $("previous-orders").replaceChildren();
  renderFlags([]);
  renderTools([]);
  renderOrderJson(null);
  $("stage").textContent = "idle";
  $("stage").className = "badge";
  refreshControls();
}

// ---------------------------------------------------------------- voice: speech output
const SpeechRecognitionApi = window.SpeechRecognition || window.webkitSpeechRecognition;
const hasSTT = !!SpeechRecognitionApi;
const hasTTS = "speechSynthesis" in window;
let speechToken = 0; // bumped on every new reply or interruption, so callbacks of old audio are ignored
let speaking = false;
let currentAudio = null;
let lastVoiceName = "";

function pickVoice(code) {
  const voices = hasTTS ? speechSynthesis.getVoices() : [];
  const norm = (c) => c.replace("_", "-").toLowerCase();
  const exact = voices.filter((v) => norm(v.lang) === norm(code));
  const pool = exact.length ? exact : voices.filter((v) => norm(v.lang).split("-")[0] === norm(code).split("-")[0]);
  // Best first: neural "Natural" voices (Edge), then Google's online voices (Chrome), then built-in OS voices.
  const rank = (v) => (/natural|neural/i.test(v.name) ? 0 : /google/i.test(v.name) ? 1 : v.localService ? 3 : 2);
  return pool.sort((a, b) => rank(a) - rank(b))[0];
}

function showVoice(name) {
  if (name && name !== lastVoiceName) setStatus(`Voice: ${name}`);
  if (name) lastVoiceName = name;
}

// Natural server voice first (Sarvam or Gemini); the browser's own voice when the server has none.
// The first sentence is made on its own, so it is ready sooner; the rest is made at the same time and follows it.
async function speak(text, code) {
  stopSpeaking(true); // a filler ("जी, एक सेकंड") already playing may finish
  if (!text || !$("speak-toggle").checked) { afterSpeech(); return; }
  const token = ++speechToken;
  const done = () => {
    if (token !== speechToken) return;
    speaking = false;
    currentAudio = null;
    updateMic();
    afterSpeech();
  };
  speaking = true;
  updateMic();
  const parts = splitFirstSentence(text);
  const clips = parts.map((part) => serverClip(part, code)); // all requested at once
  for (let i = 0; i < parts.length; i++) {
    const clip = await clips[i];
    if (token !== speechToken) return;
    await fillerEnded;
    if (token !== speechToken) return;
    if (!clip || !(await playClip(clip))) { // no server voice, or playback blocked: the browser speaks the rest
      if (token === speechToken) browserSpeak(parts.slice(i).join(" "), code, done);
      return;
    }
    if (token !== speechToken) return;
  }
  done();
}

// A long reply -> first sentence + the rest, so the first is voiced sooner. A very short first sentence ("जी।") stays
// with the next one, so the first clip is never a fragment. A short reply stays one clip: the voice takes about the
// same time to start either way, so splitting it would only add a request and a seam.
const SPLIT_REST_MIN = 60; // characters left after the first sentence (about 4 s of speech) before a split pays off
function splitFirstSentence(text) {
  const match = text.match(/^(.{12,}?[।.!?])\s+(\S[\s\S]*)$/);
  return match && match[2].length >= SPLIT_REST_MIN ? [match[1], match[2]] : [text];
}

// Natural-voice audio for one piece of text, or null (no server voice: the reason goes to the status line).
async function serverClip(text, code, quiet = false) {
  try {
    const res = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" },
                                          body: JSON.stringify({ text, lang: code }) });
    if (res.status === 200) {
      const url = URL.createObjectURL(await res.blob());
      const audio = new Audio(url); // starts decoding now, so it plays the instant the clip before it ends
      audio.preload = "auto";
      return { url, voice: res.headers.get("X-Voice"), audio };
    }
    if (!quiet && res.headers.get("X-Voice-Note")) setStatus(res.headers.get("X-Voice-Note"));
  } catch {
    // network problem: the browser's voice is used instead
  }
  return null;
}

// Plays one clip to the end. True when it played (or was interrupted), false if the browser blocked playback.
function playClip(clip) {
  return new Promise((resolve) => {
    const audio = clip.audio || new Audio(clip.url); // the already-loaded element: no gap between clips
    currentAudio = audio;
    audio.onended = () => resolve(true);
    audio.onerror = () => resolve(false);
    audio.stopped = () => resolve(true); // called by stopSpeaking
    showVoice(clip.voice);
    audio.play().catch(() => resolve(false));
  });
}

// ---------------------------------------------------------------- voice: the instant acknowledgement
// When the reply takes more than a moment, the agent says a short "जी, एक सेकंड।" straight away, like a person
// would, instead of leaving silence. Several phrases per language, used in turn and never on two turns in a row.
// It is not a turn: the mic stays closed and the real reply always follows. Server voice only; made once, reused.
const FILLER_AFTER_MS = 1200;
const fillerClips = {}; // language code -> list of clips (filled in as they are made)
let fillerAudio = null;
let fillerEnded = Promise.resolve();
let turnCount = 0;
let lastFillerTurn = -2;
let fillerCount = 0;

// Two clips when the call (or a new language) starts, then one more per turn: a burst of voice requests could hit
// the provider's per-minute limit, and then the browser's voice would take over (a different voice).
const fillerNext = {}; // language code -> index of the next phrase to make
function prepareFiller(language) {
  const phrases = language.fillers || [];
  const clips = (fillerClips[language.code] ??= []);
  const start = fillerNext[language.code] ?? 0;
  const end = Math.min(phrases.length, start + (start === 0 ? 2 : 1));
  fillerNext[language.code] = end;
  phrases.slice(start, end).forEach((phrase) =>
    serverClip(phrase, language.code, true).then((clip) => { if (clip) clips.push(clip); }));
}

function playFiller() {
  const clips = (state && fillerClips[state.language.code]) || [];
  if (!clips.length || !$("speak-toggle").checked || speaking || fillerAudio) return;
  lastFillerTurn = turnCount;
  const audio = new Audio(clips[fillerCount++ % clips.length].url);
  fillerAudio = audio;
  fillerEnded = new Promise((resolve) => {
    const finish = () => { if (fillerAudio === audio) fillerAudio = null; resolve(); };
    audio.onended = finish;
    audio.onerror = finish;
    audio.stopped = finish;
    audio.play().catch(finish);
  });
}

function stopFiller() {
  if (fillerAudio) { fillerAudio.pause(); fillerAudio.stopped(); }
}

function browserSpeak(text, code, done) {
  if (!hasTTS) { done(); return; }
  speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = code;
  const voice = pickVoice(code);
  if (voice) {
    utterance.voice = voice;
    showVoice(voice.name);
  } else setStatus(`No ${code} voice in this browser, so the default voice is used. Microsoft Edge has natural Indian voices.`);
  utterance.onend = done;
  utterance.onerror = done;
  speechSynthesis.speak(utterance);
}

function stopSpeaking(keepFiller = false) {
  speechToken++;
  speaking = false;
  if (!keepFiller) stopFiller();
  if (currentAudio) { currentAudio.pause(); currentAudio.stopped?.(); currentAudio = null; }
  if (hasTTS) speechSynthesis.cancel();
  updateMic();
}

function afterSpeech() {
  if (voiceMode && state && !state.ended && !busy) startListening();
}

// ---------------------------------------------------------------- voice: speech input (voice chat)
// Like a voice assistant: listen continuously, show the words live, and send once the retailer pauses.
// It waits longer when the sentence sounds unfinished ("Parachute 12 और…"), so lists aren't cut off.
const PAUSE_MS = 1400;
const UNFINISHED_PAUSE_MS = 2500;
const UNFINISHED = /(,|\b(and|or|then|aur|ya|phir|ke|ka|ki)|और|या|फिर|के|का|की|तो)\s*$/i;
let voiceMode = false; // on: the mic re-opens by itself after every agent reply
let recognition = null;
let listening = false;
let quietRestarts = 0;

function updateMic() {
  const mic = $("mic");
  let label = "Start voice chat";
  let cls = "mic";
  if (listening) { label = "Listening… tap to send now"; cls += " listening"; }
  else if (speaking) { label = "Speaking… tap to interrupt"; cls += " speaking"; }
  else if (busy) { label = "Thinking…"; cls += " thinking"; }
  else if (voiceMode) label = "Tap to talk";
  mic.className = cls;
  mic.textContent = label;
  mic.disabled = !state || state.ended || !hasSTT || (busy && !speaking);
  $("voice-off").hidden = !voiceMode;
}

function onMicClick() {
  if (listening) { recognition.stop(); return; } // send what was heard so far
  if (speaking) { stopSpeaking(); startListening(); return; } // interrupt the agent
  voiceMode = true;
  startListening();
}

function stopVoiceMode(message) {
  voiceMode = false;
  abortListening();
  if (message) setStatus(message);
}

function startListening() {
  if (!hasSTT || !state || state.ended || listening || busy) return;
  stopSpeaking();
  const rec = new SpeechRecognitionApi();
  rec.lang = state.language.code; // follows mid-call language switches
  rec.continuous = true; // keep listening through short pauses
  rec.interimResults = true;
  rec.maxAlternatives = 3; // other guesses ("200" vs "220") let the agent double-check numbers
  let finalText = "";
  let interimText = "";
  let speechInfo = {};
  let timer = null;

  const armPauseTimer = () => {
    clearTimeout(timer);
    const heard = (finalText + interimText).trim();
    if (heard) timer = setTimeout(() => rec.stop(), UNFINISHED.test(heard) ? UNFINISHED_PAUSE_MS : PAUSE_MS);
  };
  rec.onresult = (event) => {
    // Rebuilt from all results every time, so a piece the browser sends twice is never counted twice.
    finalText = "";
    interimText = "";
    for (let i = 0; i < event.results.length; i++) {
      const result = event.results[i];
      if (result.isFinal) {
        const before = finalText;
        finalText += result[0].transcript.trim() + " ";
        const guesses = Array.from({ length: result.length }, (_, k) => result[k].transcript.trim());
        speechInfo = { confidence: result[0].confidence, alternatives: guesses.slice(1).map((g) => before + g) };
      } else interimText += result[0].transcript;
    }
    setText((finalText + interimText).trim()); // live words
    armPauseTimer();
  };
  rec.onerror = (event) => {
    if (event.error === "no-speech" || event.error === "aborted") return; // onend decides what to do
    stopVoiceMode();
    setStatus(event.error === "not-allowed" || event.error === "service-not-allowed"
      ? "Microphone access is blocked. Allow it from the address bar, or type instead."
      : `Microphone problem: ${event.error}. You can type instead.`, true);
  };
  rec.onend = () => {
    clearTimeout(timer);
    listening = false;
    recognition = null;
    updateMic();
    const heard = (finalText + interimText).trim();
    if (heard) {
      quietRestarts = 0;
      submitHeard(heard, finalText.trim() === heard ? speechInfo : {});
    } else if (voiceMode && state && !state.ended && !busy && !speaking) {
      if (++quietRestarts > 5) stopVoiceMode("Voice chat paused after a long silence. Tap Start voice chat to continue.");
      else startListening(); // the browser stops after a few silent seconds: keep waiting for the retailer
    }
  };
  recognition = rec;
  try {
    rec.start();
    listening = true;
    setStatus("Listening… I'll send when you pause.");
  } catch (err) {
    setStatus(`Could not start the microphone: ${err.message}`, true);
  }
  updateMic();
}

function submitHeard(text, speechInfo) {
  if ($("review-toggle").checked) { // let the user fix misheard words before sending
    setText(text);
    $("text").focus();
    setStatus("Check the words, correct them if needed, then press Send.");
    return;
  }
  send(text, speechInfo);
}

function abortListening() {
  if (recognition && listening) {
    recognition.onend = null;
    recognition.abort();
  }
  recognition = null;
  listening = false;
  updateMic();
}

// ---------------------------------------------------------------- wiring
$("mic").onclick = onMicClick;
$("voice-off").onclick = () => stopVoiceMode("Voice chat stopped. Tap Start voice chat to continue, or type.");
$("say-form").onsubmit = (event) => { event.preventDefault(); send($("text").value); };

// The text box wraps long text and grows with it (up to a few lines, then scrolls).
function setText(value) {
  $("text").value = value;
  fitText();
}

function fitText() {
  const box = $("text");
  box.style.height = "auto";
  box.style.height = box.scrollHeight + 2 + "px";
  box.scrollTop = box.scrollHeight;
}

$("text").addEventListener("input", fitText);
$("text").addEventListener("keydown", (event) => { // Enter sends, as before; Shift+Enter adds a line
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    send($("text").value);
  }
});
$("end").onclick = endCall;
$("reset").onclick = () => resetDemo().catch((e) => setStatus(e.message, true));
document.querySelectorAll(".tab").forEach((tab) => {
  tab.onclick = () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    document.querySelectorAll(".tab-body").forEach((b) => { b.hidden = b.id !== "tab-" + tab.dataset.tab; });
  };
});

const notes = [];
if (!hasSTT) notes.push("Speech recognition is not available in this browser (use Chrome or Edge). Type what the retailer says instead.");
if (!hasTTS) notes.push("Speech output is not available in this browser; replies appear as text only.");
if (notes.length) { $("speech-note").textContent = notes.join(" "); $("speech-note").hidden = false; }
if (hasTTS) speechSynthesis.onvoiceschanged = () => {}; // voices load lazily; touching the handler triggers loading

resetCallUI();
loadPlan().catch((e) => setStatus(e.message, true));
loadEvents().catch(() => {});
