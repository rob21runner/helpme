"use strict";
// Fenêtres d'accueil et de changement d'aidant : jamais de barre de défilement. La fenêtre prend la hauteur de son texte
// (langue, texte agrandi dans Windows) ; sur un écran trop petit, c'est le contenu qui rétrécit un peu.
(() => {
  const own = window.__TAURI__.window.getCurrentWindow();
  const root = document.documentElement;
  const MARGIN = 48;                                       // barre de titre, comme fit_height dans lib.rs
  const SMALLEST = 0.6;
  let asked = 0;

  const over = () => root.scrollHeight > root.clientHeight;

  async function fit() {
    root.style.zoom = "";
    if (!over()) return;
    const wanted = root.scrollHeight, room = screen.availHeight - MARGIN;
    if (innerHeight < room && asked !== wanted) {
      asked = wanted;
      const { LogicalSize } = window.__TAURI__.dpi;
      await own.setSize(new LogicalSize(innerWidth, Math.min(wanted, room))).catch(() => {});
      await own.center().catch(() => {});                  // la nouvelle taille ramène ici par « resize »
    }
    for (let z = 0.96; over() && z >= SMALLEST; z -= 0.04) root.style.zoom = z.toFixed(2);
  }

  // une fois la police arrivée : celle de secours prend plus de place
  Promise.all(["400 17px Robfont", "700 17px Robfont"].map((f) => document.fonts.load(f))).catch(() => {}).then(() => {
    addEventListener("resize", fit);
    new ResizeObserver(fit).observe(document.querySelector("main"));
  });
})();
