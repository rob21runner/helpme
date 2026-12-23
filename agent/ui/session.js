"use strict";
// Fenêtre de prise de contrôle : accord de la personne aidée, puis partage écran + micro en WebRTC.
// L'image et le son partent directement vers l'aidant (chiffrés) ; le serveur ne relaie que l'établissement.
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const win = window.__TAURI__.window.getCurrentWindow();
const $ = (id) => document.getElementById(id);

const ASK_SECONDS = 60;
let info = null, pc = null, screen = null, mic = null, ended = false, timer = null, dc = null;

function play(src, times = 1) {
  const a = new Audio(src);
  let n = 0;
  a.addEventListener("ended", () => { if (++n < times) a.play().catch(() => {}); });
  a.play().catch(() => {});
}

// ------------------------------------------------------------------ 1. accord
async function init() {
  info = await invoke("remote_info");
  if (!info) return win.close();
  await I18N_READY;
  // un nom démesuré pousserait les boutons hors de la fenêtre
  if (info.helper_name.length > 32) info.helper_name = `${info.helper_name.slice(0, 31).trim()}…`;
  const helper = info.helper_name;
  fillTemplates({ helper });
  play("ring.mp3", 2);
  let left = ASK_SECONDS;
  const tick = () => {
    $("countdown").textContent = t("Sans réponse, la demande sera refusée dans {n} s.", { n: left });
    if (left-- <= 0) decline(t("Pas de réponse : la demande a été refusée."));
  };
  tick();
  timer = setInterval(tick, 1000);
  $("yes").focus();
}

async function decline(text) {
  clearInterval(timer);
  await invoke("remote_answer", { accepted: false });
  bye(t("D'accord"), text || t("{helper} ne verra pas votre écran.", { helper: info.helper_name }));
}

$("no").addEventListener("click", () => decline());
$("yes").addEventListener("click", accept);

// ------------------------------------------------------------------ 2. session
async function accept() {
  clearInterval(timer);
  $("yes").disabled = $("no").disabled = true;
  if (!(await invoke("remote_answer", { accepted: true }))) return bye(t("Connexion perdue"), t("Vérifiez votre connexion à internet."));
  $("ask").classList.add("hidden");
  document.body.classList.add("compact");
  $("bar").classList.remove("hidden");
  $("bar").classList.add("waiting");
  $("bar-text").textContent = t("Connexion avec {helper}…", { helper: info.helper_name });
  await invoke("remote_compact", { width: barWidth() });
  try {
    await start();
  } catch (e) {
    console.error(e);
    stop("error");
  }
}

// Largeur de la barre : celle de ses textes les plus longs (selon la langue et le prénom), pour ne rien couper.
function barWidth() {
  const bar = $("bar"), text = $("bar-text"), micro = $("mic");
  const keep = [text.textContent, micro.textContent];
  bar.classList.add("measure");
  let width = 0;
  for (const tx of [t("Connexion avec {helper}…", { helper: info.helper_name }), t("{helper} vous aide", { helper: info.helper_name })]) {
    for (const mx of [t("Micro"), t("Micro coupé")]) {
      text.textContent = tx; micro.textContent = mx;
      width = Math.max(width, bar.getBoundingClientRect().width);
    }
  }
  bar.classList.remove("measure");
  [text.textContent, micro.textContent] = keep;
  return Math.min(Math.ceil(width) + 4, 760);
}

async function start() {
  screen = await navigator.mediaDevices.getDisplayMedia({
    video: { frameRate: { ideal: 30, max: 30 }, cursor: "always" }, audio: false,
  });
  const video = screen.getVideoTracks()[0];
  video.contentHint = "detail";                         // privilégie la netteté du texte
  video.addEventListener("ended", () => stop("screen"));
  mic = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  }).catch(() => null);
  $("mic").classList.toggle("hidden", !mic);

  pc = new RTCPeerConnection({ iceServers: info.ice_servers || [] });
  const vSender = pc.addTrack(video, screen);
  if (mic) pc.addTrack(mic.getAudioTracks()[0], mic);
  else pc.addTransceiver("audio", { direction: "recvonly" });

  const params = vSender.getParameters();
  params.degradationPreference = "maintain-resolution";
  params.encodings = (params.encodings && params.encodings.length ? params.encodings : [{}]).map((e) => ({ ...e, maxBitrate: 6_000_000 }));
  await vSender.setParameters(params).catch(() => {});

  // Canal de données : souris/clavier de l'aidant → ici ; état du module administrateur → aidant.
  dc = pc.createDataChannel("input", { ordered: true });
  dc.onmessage = (e) => {
    let ev;
    try { ev = JSON.parse(e.data); } catch { return; }
    if (ev.t === "install-elevation") return installElevation();
    if (ev.t === "paste") return receivePaste(ev);
    inOrder("remote_input", { event: ev });
  };
  dc.onopen = () => {
    send({ t: "hello", paste: true, typing: true });       // ce que cet agent sait faire de plus que les premiers
    if (elevation) send(elevation);
  };

  pc.onicecandidate = (e) => { if (e.candidate) invoke("remote_signal", { data: { candidate: e.candidate.toJSON() } }); };
  pc.ontrack = (e) => {
    if (e.track.kind === "audio") $("voice").srcObject = e.streams[0] || new MediaStream([e.track]);
  };
  pc.onconnectionstatechange = () => {
    if (pc.connectionState === "connected") {
      $("bar").classList.remove("waiting");
      $("bar-text").textContent = t("{helper} vous aide", { helper: info.helper_name });
      play("start.mp3");
    } else if (pc.connectionState === "failed") {
      stop("network");
    }
  };

  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);
  await invoke("remote_signal", { data: { type: "offer", sdp: offer.sdp } });
}

listen("remote-signal", async ({ payload: d }) => {
  if (!pc || !d) return;
  try {
    if (d.type === "answer") await pc.setRemoteDescription({ type: "answer", sdp: d.sdp });
    else if (d.candidate) await pc.addIceCandidate(d.candidate);
  } catch (e) { console.error(e); }
});

// ------------------------------------------------------------------ module administrateur (UAC)
let elevation = null, frameId = 0;
const CHUNK = 60000;                                       // reste sous la taille maximale d'un message WebRTC
function send(msg) { if (dc?.readyState === "open") dc.send(JSON.stringify(msg)); }

listen("remote-elevation", ({ payload }) => { elevation = { t: "elevation", ...payload }; send(elevation); });
listen("remote-desktop", ({ payload: m }) => {
  if (!m) return;
  if (m.t === "secure") return send({ t: "secure", on: !!m.on });
  if (m.t === "frame" && m.jpeg) {                         // image du bureau sécurisé, découpée en morceaux
    const id = ++frameId, n = Math.ceil(m.jpeg.length / CHUNK);
    for (let i = 0; i < n; i++) send({ t: "frame", id, i, n, d: m.jpeg.slice(i * CHUNK, (i + 1) * CHUNK) });
  }
});

// ------------------------------------------------------------------ gestes de l'aidant, un par un
// Tauri exécute les commandes en parallèle : un collage, plus long, se faisait doubler par « Ctrl relâché » et ne tapait
// qu'un « v ». Chaque geste attend donc la fin du précédent ; des déplacements de souris en attente, seul le dernier compte.
const gestures = [];
let playing = false;
async function inOrder(cmd, args, done) {
  const last = gestures[gestures.length - 1];
  if (args.event?.t === "move" && last?.args.event?.t === "move") last.args = args;
  else gestures.push({ cmd, args, done });
  if (playing) return;
  playing = true;
  while (gestures.length) {
    const g = gestures.shift();
    const result = await invoke(g.cmd, g.args).catch(() => false);
    g.done?.(result);
  }
  playing = false;
}

// ------------------------------------------------------------------ copier-coller (texte seulement)
const CLIP_MAX = 100000, CLIP_CHUNK = 10000;               // comme dans clipboard.rs et dans la page de l'aidant
let paste = null;
function receivePaste(m) {                                 // texte de l'aidant, en morceaux envoyés dans l'ordre
  if (!Number.isInteger(m.n) || m.n < 1 || m.n > CLIP_MAX / CLIP_CHUNK || typeof m.d !== "string") return;
  if (m.i === 0) paste = { id: m.id, parts: [] };
  if (!paste || paste.id !== m.id || paste.parts.length !== m.i) return;
  paste.parts.push(m.d);
  if (paste.parts.length < m.n) return;
  const text = paste.parts.join("");
  paste = null;
  inOrder("remote_paste", { text, ctrl: m.ctrl === true }, (ok) => { if (!ok) send({ t: "paste-failed" }); });
}
let clipId = 0;
listen("remote-clipboard", ({ payload: m }) => {           // ce que l'aidant vient de copier ici (voir clipboard.rs)
  if (!m) return;
  if (typeof m.text !== "string") return send({ t: "clip", other: true, long: !!m.long });
  const id = ++clipId, n = Math.ceil(m.text.length / CLIP_CHUNK);
  for (let i = 0; i < n; i++) send({ t: "clip", id, i, n, d: m.text.slice(i * CLIP_CHUNK, (i + 1) * CLIP_CHUNK) });
});

async function installElevation() {
  send({ t: "elevation", installing: true });
  const ok = await invoke("remote_elevation_install").catch(() => false);
  if (!ok) send({ t: "elevation", available: false, installed: false, refused: true });
}

$("mic").addEventListener("click", () => {
  const track = mic && mic.getAudioTracks()[0];
  if (!track) return;
  track.enabled = !track.enabled;
  $("mic").setAttribute("aria-pressed", String(track.enabled));
  $("mic").textContent = track.enabled ? t("Micro") : t("Micro coupé");
});

$("stop").addEventListener("click", () => stop("stopped"));

// ------------------------------------------------------------------ 3. fin
function cleanup() {
  ended = true;
  for (const s of [screen, mic]) s?.getTracks().forEach((t) => t.stop());
  try { pc?.close(); } catch { /* déjà fermé */ }
  pc = null;
}

async function stop(reason) {
  if (ended) return;
  cleanup();
  await invoke("remote_end", { reason });
  play("end.mp3");
  bye(t("C'est terminé"), reason === "network"
    ? t("La connexion a été interrompue.")
    : t("{helper} ne voit plus votre écran.", { helper: info.helper_name }));
}

listen("remote-ended", ({ payload: reason }) => {
  if (ended) return;
  const wasLive = !!pc;
  cleanup();
  clearInterval(timer);
  if (wasLive) play("end.mp3");
  bye(t("C'est terminé"), reason === "helper" || reason === "helper_gone"
    ? t("{helper} a terminé et ne voit plus votre écran.", { helper: info.helper_name })
    : reason === "timeout" ? t("La demande a expiré.") : t("La session est terminée."));
});

async function bye(title, text) {
  ended = true;
  document.body.classList.remove("compact");
  $("bar").classList.add("hidden");
  $("ask").classList.add("hidden");
  $("bye-title").textContent = title;
  $("bye-text").textContent = text;
  $("bye").classList.remove("hidden");
  await win.setSize(new window.__TAURI__.dpi.LogicalSize(520, 300)).catch(() => {});
  await win.center().catch(() => {});
  setTimeout(() => win.close(), 4000);
}

init();
