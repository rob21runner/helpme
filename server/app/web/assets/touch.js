"use strict";
// Prise en main depuis un téléphone ou une tablette : gestes, zoom et clavier à l'écran.
// Un doigt agit sur l'ordinateur, deux doigts déplacent et agrandissent seulement la vue :
//   toucher = clic · deux fois = double-clic · glisser = faire défiler · appui long = clic droit ·
//   appui long puis glisser = déplacer (bouton gauche maintenu) · deux doigts = zoom.
// Utilise rc, stage, sendInput, videoPoint… définis dans app.js.

const TOUCH = { MOVE: 10, HOLD: 450, DOUBLE: 350, NEAR: 30, MAX_ZOOM: 6 };
const touches = new Map();                                 // doigts posés : pointerId → { x, y }
const gesture = { mode: "", start: null, last: null, timer: 0, tap: null, pinch: null, wheel: 0 };
const view = { z: 1, x: 0, y: 0 };                         // agrandissement et décalage de l'image, en pixels CSS

// ------------------------------------------------------------------ vue (zoom)
function pictureSize() {                                   // taille de l'image dans la scène, sans zoom
  const v = $("remote-video"), w = stage.clientWidth, hgt = stage.clientHeight;
  const k = v.videoWidth ? Math.min(w / v.videoWidth, hgt / v.videoHeight) : 0;
  return { w: v.videoWidth * k, h: v.videoHeight * k, k };
}
function applyView() {
  const p = pictureSize();
  view.z = Math.min(TOUCH.MAX_ZOOM, Math.max(1, view.z));
  const maxX = Math.max(0, (p.w * view.z - stage.clientWidth) / 2), maxY = Math.max(0, (p.h * view.z - stage.clientHeight) / 2);
  view.x = Math.min(maxX, Math.max(-maxX, view.x));
  view.y = Math.min(maxY, Math.max(-maxY, view.y));
  const tr = view.z === 1 && !view.x && !view.y ? "" : `translate(${view.x}px, ${view.y}px) scale(${view.z})`;
  for (const id of ["remote-video", "secure-frame"]) $(id).style.transform = tr;
}
function resetView() { Object.assign(view, { z: 1, x: 0, y: 0 }); applyView(); }

function twoFingers() {
  const [a, b] = [...touches.values()], r = stage.getBoundingClientRect();
  return { d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
           x: (a.x + b.x) / 2 - r.left - r.width / 2, y: (a.y + b.y) / 2 - r.top - r.height / 2 };
}

// ------------------------------------------------------------------ gestes
const at = (p) => videoPoint({ clientX: p.x, clientY: p.y });
function click(p, b) {
  const pt = at(p);
  if (!pt) return;
  noteGesture();
  sendInput({ t: "down", b, ...pt });
  sendInput({ t: "up", b, ...pt });
}
function endDrag(p) {
  noteGesture();
  sendInput({ t: "up", b: 0, ...(at(p) || at(gesture.start) || { x: 0.5, y: 0.5 }) });
}
function mark(p) {                                         // rond sous le doigt : l'appui long est pris en compte
  const r = stage.getBoundingClientRect(), dot = $("touch-dot");
  dot.classList.toggle("hidden", !p);
  if (p) { dot.style.left = `${p.x - r.left}px`; dot.style.top = `${p.y - r.top}px`; }
}

stage.addEventListener("pointerdown", (e) => {
  if (e.pointerType !== "touch") return;
  showTouchBar();
  resumeMedia();
  if (!rc.live || e.target.closest("button")) return;
  e.preventDefault();
  hideTouchHelp();
  try { stage.setPointerCapture(e.pointerId); } catch { /* doigt déjà levé */ }
  const p = { x: e.clientX, y: e.clientY };
  touches.set(e.pointerId, p);
  clearTimeout(gesture.timer);
  if (touches.size === 1) {
    Object.assign(gesture, { mode: "wait", start: p, last: p, wheel: 0 });
    gesture.timer = setTimeout(() => {
      if (gesture.mode !== "wait") return;
      gesture.mode = "hold";
      mark(gesture.start);
      navigator.vibrate?.(12);
    }, TOUCH.HOLD);
  } else if (touches.size === 2) {
    if (gesture.mode === "drag") endDrag(gesture.last);
    mark(null);
    gesture.mode = "view";
    gesture.pinch = { ...twoFingers(), view: { ...view } };
  }
});

stage.addEventListener("pointermove", (e) => {
  if (!touches.has(e.pointerId)) return;
  const p = { x: e.clientX, y: e.clientY };
  touches.set(e.pointerId, p);
  if (gesture.mode === "view") {
    if (touches.size < 2) return;
    const now = twoFingers(), from = gesture.pinch;
    const z = Math.min(TOUCH.MAX_ZOOM, Math.max(1, from.view.z * now.d / from.d));
    // le point pris entre les doigts reste entre les doigts
    Object.assign(view, { z, x: now.x - (from.x - from.view.x) * z / from.view.z, y: now.y - (from.y - from.view.y) * z / from.view.z });
    return applyView();
  }
  const far = Math.hypot(p.x - gesture.start.x, p.y - gesture.start.y) > TOUCH.MOVE;
  if (gesture.mode === "wait" && far) {
    clearTimeout(gesture.timer);
    gesture.mode = "scroll";
    const pt = at(gesture.start);
    if (pt) sendInput({ t: "move", ...pt });               // c'est ce qui se trouve sous le doigt qui défile
  } else if (gesture.mode === "hold" && far) {
    gesture.mode = "drag";
    mark(null);
    const pt = at(gesture.start);
    if (pt) sendInput({ t: "down", b: 0, ...pt });
  }
  if (gesture.mode === "scroll") {
    // le contenu suit le doigt ; envoyé par crans entiers, que tous les programmes comprennent
    gesture.wheel += (gesture.last.y - p.y) / (pictureSize().k * view.z || 1);
    const notches = Math.trunc(gesture.wheel / 100);
    if (notches) {
      gesture.wheel -= notches * 100;
      sendInput({ t: "wheel", dx: 0, dy: notches * 100 });
    }
  } else if (gesture.mode === "drag") {
    const pt = at(p);
    if (pt) sendMove(pt);
  }
  gesture.last = p;
});

function touchEnd(e, canceled) {
  if (!touches.delete(e.pointerId)) return;
  clearTimeout(gesture.timer);
  mark(null);
  const p = { x: e.clientX, y: e.clientY }, mode = gesture.mode;
  gesture.mode = touches.size ? (mode === "view" ? "view" : "") : "";
  if (touches.size === 1 && mode === "view") gesture.mode = "done";      // le doigt restant ne clique pas
  if (mode === "drag") endDrag(canceled ? gesture.last : p);
  if (canceled) return;
  if (mode === "hold") click(gesture.start, 2);
  if (mode === "wait") {
    // Windows veut deux clics au même endroit : le second toucher reprend la place du premier
    const now = performance.now(), prev = gesture.tap;
    const twice = prev && now - prev.t < TOUCH.DOUBLE && Math.hypot(p.x - prev.x, p.y - prev.y) < TOUCH.NEAR;
    const target = twice ? prev : gesture.start;
    gesture.tap = twice ? null : { ...target, t: now };
    click(target, 0);
  }
}
stage.addEventListener("pointerup", (e) => touchEnd(e, false));
stage.addEventListener("pointercancel", (e) => touchEnd(e, true));

// ------------------------------------------------------------------ clavier du téléphone
// Un champ invisible reçoit la saisie. On compare son contenu avant et après : la correction automatique et les mots
// proposés par le clavier arrivent ainsi justes (effacer la fin du mot, puis taper la nouvelle).
const typing = $("touch-type");
const SEED = "\n".repeat(40);                              // de quoi effacer, même quand rien n'a été tapé
let typed = SEED;
function resetTyping() { typing.value = typed = SEED; typing.setSelectionRange(SEED.length, SEED.length); }
function pressKey(code) {
  sendInput({ t: "key", code, down: true });
  sendInput({ t: "key", code, down: false });
}
function canType() {
  if (rc.caps?.typing) return true;
  flashStatus(t("L'ordinateur doit d'abord mettre à jour Help Me. Il le fait tout seul : réessayez dans quelques heures."));
  return false;
}
typing.addEventListener("input", (e) => {
  const now = typing.value;
  let same = 0;
  while (same < typed.length && same < now.length && typed[same] === now[same]) same++;
  const added = now.slice(same), removed = typed.length - same;
  typed = now;
  if (rc.live && canType()) {
    for (let i = 0; i < Math.min(removed, 200); i++) pressKey("Backspace");
    if (e.inputType === "insertFromPaste" || added.length > 200) pasteText(added);
    else if (added) sendInput({ t: "text", s: added });
  }
  if (!e.isComposing && (now.length > 400 || now.length < 12)) resetTyping();
});
typing.addEventListener("compositionend", () => { if (typed.length > 400) setTimeout(resetTyping); });
const DIRECT = new Set(["Escape", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown", "Delete"]);
typing.addEventListener("keydown", (e) => {                // clavier physique relié à la tablette
  if (!DIRECT.has(e.code)) return;
  e.preventDefault();
  pressKey(e.code);
});
typing.addEventListener("focus", () => { resetTyping(); $("touch-keyboard").setAttribute("aria-pressed", "true"); });
typing.addEventListener("blur", () => $("touch-keyboard").setAttribute("aria-pressed", "false"));

$("touch-bar").addEventListener("mousedown", (e) => { if (e.target.closest("button")) e.preventDefault(); });   // le clavier reste ouvert
$("touch-keyboard").addEventListener("click", () => {
  if (document.activeElement === typing) return typing.blur();
  if (canType()) typing.focus({ preventScroll: true });
});
$("touch-paste").addEventListener("click", async () => {
  if (!rc.caps?.paste) return void canType();
  try {
    const text = await navigator.clipboard.readText();
    if (text) pasteText(text);
    else flashStatus(t("Rien à coller : copiez d'abord un texte sur ce téléphone."));
  } catch {
    flashStatus(t("Le téléphone n'a pas donné le texte copié. Réessayez en acceptant « Coller »."));
  }
});
for (const btn of $("touch-bar").querySelectorAll("[data-keys]")) {
  btn.addEventListener("click", () => {
    const keys = btn.dataset.keys;
    if (/^[A-Z]\w*$/.test(keys)) return pressKey(keys);   // une seule touche : comprise par toutes les versions
    if (!canType()) return;
    if (keys === "ctrl+c") noteGesture();
    sendInput({ t: "shortcut", k: keys });
  });
}

// ------------------------------------------------------------------ mise en page
function fitRemote() {                                     // la scène occupe ce que le clavier laisse libre
  const vv = window.visualViewport, box = $("remote");
  if (!vv || vv.scale > 1.0184) return;
  const covered = touchReady() && window.innerHeight - vv.height > 80;
  box.style.height = covered ? `${vv.height}px` : "";
  box.style.top = covered ? `${vv.offsetTop}px` : "";
  box.style.bottom = covered ? "auto" : "";
  box.classList.toggle("remote--typing", covered && vv.height < 330);
  applyView();
}
window.visualViewport?.addEventListener("resize", fitRemote);
window.visualViewport?.addEventListener("scroll", fitRemote);
window.addEventListener("resize", fitRemote);

const touchReady = () => !$("touch-bar").classList.contains("hidden");
function showTouchBar() { if (rc.live) $("touch-bar").classList.remove("hidden"); }
function hideTouchHelp() {
  if ($("touch-help").classList.contains("hidden")) return;
  $("touch-help").classList.add("hidden");
  try { localStorage.setItem("hm-touch-help", "1"); } catch { /* navigation privée */ }
}
let awake = null;
function touchStart() {                                    // appelé par app.js quand l'écran distant s'affiche
  resetView();
  if (!matchMedia("(pointer: coarse)").matches) return;
  showTouchBar();
  let seen = null;
  try { seen = localStorage.getItem("hm-touch-help"); } catch { /* navigation privée */ }
  $("touch-help").classList.toggle("hidden", !!seen);
  navigator.wakeLock?.request("screen").then((lock) => { if (rc.live) awake = lock; else lock.release(); }).catch(() => {});
}
function touchStop() {
  clearTimeout(gesture.timer);
  touches.clear();
  Object.assign(gesture, { mode: "", tap: null });
  mark(null);
  typing.blur();
  $("touch-bar").classList.add("hidden");
  $("touch-help").classList.add("hidden");
  awake?.release().catch(() => {});
  awake = null;
  fitRemote();
  resetView();
}
