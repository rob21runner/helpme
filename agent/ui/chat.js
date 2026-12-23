"use strict";
// Fenêtre « Messages » : discussion permanente avec l'aidant, en très gros caractères.
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const $ = (id) => document.getElementById(id);

let helper = "";
const shown = new Set();

// ------------------------------------------------------------------ affichage
let timeFmt, dayFmt;
function makeFormats() {
  timeFmt = new Intl.DateTimeFormat(I18N.locale, { hour: "2-digit", minute: "2-digit" });
  dayFmt = new Intl.DateTimeFormat(I18N.locale, { weekday: "long", day: "numeric", month: "long" });
}
function dayLabel(d) {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const that = new Date(d); that.setHours(0, 0, 0, 0);
  const diff = Math.round((today - that) / 86400000);
  if (diff === 0) return t("Aujourd'hui");
  if (diff === 1) return t("Hier");
  return dayFmt.format(d).replace(/^./, (c) => c.toUpperCase());
}
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
function duration(s) {
  s = Math.max(0, Math.round(s || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

let lastDay = "";
function addMessage(m, { animate = false } = {}) {
  if (shown.has(m.id)) return;
  shown.add(m.id);
  $("empty").classList.add("hidden");
  const date = new Date(m.created_at);
  const day = dayLabel(date);
  if (day !== lastDay) {
    lastDay = day;
    $("thread").append(el("p", "day", day));
  }
  const mine = m.sender === "device";
  const who = mine ? t("Vous") : (m.author || helper);       // plusieurs aidants : chacun signe ses messages
  const row = el("article", `msg ${mine ? "mine" : "theirs"}${animate ? " new" : ""}`);
  row.setAttribute("aria-label", `${who}, ${timeFmt.format(date)}`);
  const bubble = el("div", "bubble-msg");
  if (!mine && m.author && m.author !== helper) bubble.append(el("span", "author", m.author));

  if (m.kind === "text") {
    bubble.append(el("p", "text", m.text));
    if (!mine && "speechSynthesis" in window) {
      const say = el("button", "small", `🔊 ${t("Écouter")}`);
      say.type = "button";
      say.addEventListener("click", () => speak(m.text));
      bubble.append(say);
    }
  } else if (m.kind === "audio") {
    const btn = el("button", "voice");
    btn.type = "button";
    btn.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>';
    btn.append(el("span", null, t("Message vocal · {duration}", { duration: duration(m.duration_s) })));
    btn.setAttribute("aria-label", t("Écouter le message vocal de {duration}", { duration: duration(m.duration_s) }));
    btn.addEventListener("click", () => playVoice(m, btn));
    bubble.append(btn);
  } else if (m.kind === "image") {
    const img = el("img", "photo");
    img.alt = mine ? t("Photo de votre écran") : t("Photo envoyée par {helper}", { helper: m.author || helper });
    bubble.append(img);
    invoke("chat_file", { id: m.id }).then((url) => { img.src = url; }).catch(() => { img.alt = t("Photo indisponible"); });
    img.addEventListener("click", () => { $("viewer-img").src = img.src; $("viewer").classList.remove("hidden"); $("viewer-close").focus(); });
    if (m.text) bubble.append(el("p", "text", m.text));
  }
  bubble.append(el("span", "time", timeFmt.format(date)));
  row.append(bubble);
  $("thread").append(row);
  $("thread").scrollTop = $("thread").scrollHeight;
}

// ------------------------------------------------------------------ lecture
function speak(text) {
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = I18N.locale;
  u.rate = 0.9;
  const voice = speechSynthesis.getVoices().find((v) => v.lang && v.lang.startsWith(I18N.lang));
  if (voice) u.voice = voice;
  speechSynthesis.speak(u);
}

let player = null;
async function playVoice(m, btn) {
  if (player && !player.paused) { player.pause(); return; }
  try {
    const url = await invoke("chat_file", { id: m.id });
    player = new Audio(url);
    btn.classList.add("playing");
    player.addEventListener("ended", () => btn.classList.remove("playing"));
    player.addEventListener("pause", () => btn.classList.remove("playing"));
    await player.play();
  } catch {
    showError(t("Impossible d'écouter ce message pour l'instant."));
  }
}

// ------------------------------------------------------------------ erreurs
function showError(text) {
  $("error").textContent = text;
  $("error").classList.remove("hidden");
  clearTimeout(showError.t);
  showError.t = setTimeout(() => $("error").classList.add("hidden"), 6000);
}
function friendly(e) {
  const s = String(e);
  if (s === "offline") return t("Pas d'internet pour le moment. Réessayez dans un instant.");
  if (s === "too_soon") return t("Vous avez envoyé beaucoup de messages. Attendez un peu.");
  return t("Oups, le message n'est pas parti. Réessayez.");
}

// ------------------------------------------------------------------ écrire
$("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("text").value.trim();
  if (!text) return $("text").focus();
  $("send").disabled = true;
  try {
    addMessage(await invoke("chat_send_text", { text }), { animate: true });
    $("text").value = "";
  } catch (err) {
    showError(friendly(err));
  } finally {
    $("send").disabled = false;
    $("text").focus();
  }
});
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("form").requestSubmit(); }
});

// ------------------------------------------------------------------ parler (message vocal)
let rec = null, chunks = [], recStart = 0, recTimer = null, recStream = null;
$("talk").addEventListener("click", async () => {
  try {
    recStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch {
    return showError(t("Le micro ne fonctionne pas. Vérifiez qu'il est bien branché."));
  }
  const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm"].find((t) => MediaRecorder.isTypeSupported(t));
  rec = new MediaRecorder(recStream, mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : undefined);
  chunks = [];
  rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
  rec.start(500);
  recStart = Date.now();
  $("form").classList.add("hidden");
  document.querySelector(".actions").classList.add("hidden");
  $("recording").classList.remove("hidden");
  $("rec-send").focus();
  recTimer = setInterval(() => {
    const s = (Date.now() - recStart) / 1000;
    $("rec-time").textContent = duration(s);
    if (s >= 180) $("rec-send").click();              // 3 minutes au plus
  }, 250);
});

function stopRecording() {
  clearInterval(recTimer);
  recStream?.getTracks().forEach((t) => t.stop());
  $("recording").classList.add("hidden");
  $("form").classList.remove("hidden");
  document.querySelector(".actions").classList.remove("hidden");
  return new Promise((resolve) => {
    if (!rec || rec.state === "inactive") return resolve();
    rec.onstop = resolve;
    rec.stop();
  });
}
$("rec-cancel").addEventListener("click", async () => { await stopRecording(); chunks = []; $("talk").focus(); });
$("rec-send").addEventListener("click", async () => {
  const seconds = (Date.now() - recStart) / 1000;
  await stopRecording();
  if (seconds < 0.8 || !chunks.length) return showError(t("Le message était trop court. Appuyez sur « Parler » et parlez."));
  const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
  const b64 = await new Promise((res) => {
    const r = new FileReader();
    r.onload = () => res(String(r.result).split(",")[1]);
    r.readAsDataURL(blob);
  });
  $("talk").disabled = true;
  try {
    addMessage(await invoke("chat_send_voice", { dataB64: b64, mime: blob.type, durationS: seconds }), { animate: true });
  } catch (err) {
    showError(friendly(err));
  } finally {
    $("talk").disabled = false;
  }
});

// ------------------------------------------------------------------ montrer mon écran
$("screen").addEventListener("click", async () => {
  $("screen").disabled = true;
  try {
    addMessage(await invoke("chat_send_screen"), { animate: true });
  } catch (err) {
    showError(friendly(err));
  } finally {
    $("screen").disabled = false;
  }
});

$("viewer-close").addEventListener("click", () => $("viewer").classList.add("hidden"));
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("viewer").classList.add("hidden"); });

// ------------------------------------------------------------------ temps réel et « lu »
function markReadIfVisible() {
  if (document.visibilityState === "visible" && document.hasFocus()) invoke("chat_mark_read").catch(() => {});
}
listen("chat-message", ({ payload: m }) => {
  addMessage(m, { animate: true });
  if (m.sender === "helper") {
    $("ding").play().catch(() => {});
    markReadIfVisible();
  }
});
window.addEventListener("focus", markReadIfVisible);
document.addEventListener("visibilitychange", markReadIfVisible);

async function init() {
  const s = await invoke("get_state").catch(() => ({}));
  await I18N_READY;
  makeFormats();
  helper = s.helper_name || t("votre proche");
  fillTemplates({ helper });
  try {
    const list = await invoke("chat_list");
    for (const m of list) addMessage(m);
    if (!list.length) $("empty").classList.remove("hidden");
  } catch (err) {
    showError(friendly(err));
  }
  markReadIfVisible();
  $("text").focus();
}
init();
