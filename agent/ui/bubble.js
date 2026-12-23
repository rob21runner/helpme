"use strict";
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

const body = document.body;
const pill = document.getElementById("pill");
const label = document.getElementById("label");
const sound = document.getElementById("sent-sound");

let helper = "";
let expanded = false;
let busy = false;          // un message de résultat est affiché
let hoverTimer = null, leaveTimer = null;

const TEXT = {
  idle: () => t("Demander de l'aide à {helper}", { helper }),
  sending: () => t("J'envoie à {helper}…", { helper }),
  sent: () => t("C'est envoyé à {helper} !", { helper }),
  already: () => t("{helper} a déjà reçu votre demande.", { helper }),
  offline: () => t("Pas d'internet… Réessayez plus tard."),
  error: () => t("Oups, ça n'a pas marché. Réessayez."),
};

function setState(state) {
  body.classList.remove("state-sent", "state-already", "state-error", "sending");
  if (state === "sending") body.classList.add("sending");
  if (state === "sent") body.classList.add("state-sent");
  if (state === "already") body.classList.add("state-already");
  if (state === "offline" || state === "error") body.classList.add("state-error");
  label.textContent = TEXT[state]();
  pill.setAttribute("aria-label", label.textContent);
}

let watchTimer = null;

async function expand() {
  if (expanded || dragging) return;
  expanded = true;
  await invoke("bubble_expand", { expanded: true }).catch(() => {});
  body.classList.add("expanded");
  watchCursor();
}

// Replie la bulle quand la souris est partie depuis ~1,2 s (vérifie la vraie position du curseur).
function watchCursor() {
  clearInterval(watchTimer);
  let away = 0;
  watchTimer = setInterval(async () => {
    if (!expanded) { clearInterval(watchTimer); return; }
    if (busy) { away = 0; return; }
    away = (await invoke("cursor_over_bubble")) ? 0 : away + 1;
    if (away >= 3) { clearInterval(watchTimer); collapse(); }
  }, 400);
}

async function collapse() {
  if (!expanded || busy) return;
  expanded = false;
  body.classList.remove("expanded");
  await new Promise((r) => setTimeout(r, 230));   // laisse l'animation se terminer
  if (!expanded) await invoke("bubble_expand", { expanded: false }).catch(() => {});
}

async function sendHelp(trigger = "button") {
  if (busy) return;
  busy = true;
  clearTimeout(leaveTimer);
  await expand();
  setState("sending");
  let outcome;
  try {
    // filet de sécurité côté page : si l'application ne répond plus, on affiche l'échec au lieu de tourner sans fin
    const giveUp = new Promise((_, reject) => setTimeout(() => reject("offline"), 90000));
    outcome = await Promise.race([invoke("send_help", { trigger }), giveUp]);   // "sent" | "already"
    if (outcome === "sent") sound.play().catch(() => {});
  } catch (e) {
    outcome = String(e) === "offline" ? "offline" : "error";
  }
  setState(outcome);
  setTimeout(() => { busy = false; setState("idle"); collapse(); }, outcome === "sent" ? 6000 : 4500);
}

// ------------------------------------------------------------------ survol / clic / déplacement
pill.addEventListener("mouseenter", () => {
  clearTimeout(leaveTimer);
  hoverTimer = setTimeout(expand, 350);
});
pill.addEventListener("mouseleave", () => {
  clearTimeout(hoverTimer);
  leaveTimer = setTimeout(collapse, 1200);
});

let down = null, dragged = false, dragging = false;
pill.addEventListener("mousedown", (e) => {
  if (e.button !== 0) return;
  down = { x: e.screenX, y: e.screenY, grabY: Math.round(e.clientY * window.devicePixelRatio) };
  dragged = false;
});
window.addEventListener("mousemove", (e) => {
  if (!down || dragged) return;
  if (!(e.buttons & 1)) { down = null; return; }   // relâchement manqué : pas de glisser
  if (Math.hypot(e.screenX - down.x, e.screenY - down.y) > 12) {
    dragged = true;
    const grabY = down.grabY;
    down = null;
    if (!busy) { body.classList.remove("expanded"); expanded = false; invoke("bubble_expand", { expanded: false }); }
    dragging = true;
    // refusé (bouton déjà relâché) : aucun « bubble-drag-end » ne viendra, la bouée doit rester utilisable
    invoke("bubble_drag_begin", { grabY }).then((ok) => { if (!ok) dragging = false; }, () => { dragging = false; });
  }
});
window.addEventListener("mouseup", () => { down = null; });

// ------------------------------------------------------------------ messages
const msgBtn = document.getElementById("msg-btn");
function showUnread(n) {
  for (const id of ["logo-badge", "msg-badge"]) {
    const b = document.getElementById(id);
    b.textContent = n > 9 ? "9+" : String(n);
    b.classList.toggle("hidden", !n);
  }
  msgBtn.setAttribute("aria-label", n ? tn(n, "Messages : {n} non lu", "Messages : {n} non lus") : t("Messages"));
  body.classList.toggle("has-unread", n > 0);
}
msgBtn.addEventListener("mousedown", (e) => e.stopPropagation());     // jamais de glisser depuis ce bouton
msgBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  invoke("chat_open");
  collapse();
});
listen("chat-unread", (e) => {
  showUnread(e.payload);
  if (e.payload) {
    body.classList.add("attention");
    setTimeout(() => body.classList.remove("attention"), 1300);
  }
});
I18N_READY.then(() => invoke("chat_unread")).then(showUnread);

pill.addEventListener("click", () => {
  if (dragged) { dragged = false; return; }
  if (!expanded) { clearTimeout(hoverTimer); expand(); return; }   // 1er clic sur la bouée seule : on déplie
  sendHelp("button");
});
pill.addEventListener("contextmenu", (e) => { e.preventDefault(); invoke("bubble_menu"); });
pill.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); sendHelp("button"); }
});

// ------------------------------------------------------------------ événements de l'application
async function refresh() {
  const s = await invoke("get_state");
  await I18N_READY;
  helper = s.helper_name || t("votre proche");
  body.classList.toggle("side-left", s.side === "left");
  body.classList.toggle("side-right", s.side !== "left");
  if (!busy) setState("idle");
}

listen("config-changed", refresh);
listen("bubble-side", (e) => {
  body.classList.toggle("side-left", e.payload === "left");
  body.classList.toggle("side-right", e.payload !== "left");
});
listen("tray-help", () => sendHelp("tray"));
listen("bubble-drag-end", () => { dragging = false; });
listen("attention", () => {
  body.classList.add("attention");
  setTimeout(() => body.classList.remove("attention"), 1300);
});

refresh();

// Signe de vie : si cette page se bloque, l'application s'en aperçoit et se relance.
const alive = () => invoke("bubble_alive").catch(() => {});
alive();
setInterval(alive, 20000);
