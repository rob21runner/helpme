"use strict";
// Bouton « œil » pour afficher le mot de passe saisi. Ajouté à chaque champ mot de passe de la page.
// Le bouton est placé hors de l'étiquette du champ : un lecteur d'écran l'annonce à part
// (« Afficher le mot de passe, bouton bascule »), et le nom du champ reste « Mot de passe ».
// Le mot de passe est masqué de nouveau à l'envoi du formulaire.

const REVEAL_ICONS = {
  show: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><circle cx="12" cy="12" r="3.2075" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>',
  hide: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/><circle cx="12" cy="12" r="3.2075" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M4 4l16 16" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
};

function setReveal(btn, input, shown) {
  input.type = shown ? "text" : "password";
  btn.setAttribute("aria-pressed", String(shown));
  btn.innerHTML = shown ? REVEAL_ICONS.hide : REVEAL_ICONS.show;
}

function addRevealButtons(root = document) {
  for (const input of root.querySelectorAll('input[type="password"]')) {
    const label = input.closest("label") || input;
    if (label.parentElement.classList.contains("pw")) continue;
    const wrap = document.createElement("div");
    wrap.className = "pw";
    label.replaceWith(wrap);
    wrap.append(label);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "reveal";
    btn.setAttribute("aria-label", "Afficher le mot de passe");
    btn.setAttribute("aria-controls", input.id);
    setReveal(btn, input, false);
    btn.addEventListener("click", () => {
      setReveal(btn, input, input.type === "password");
      input.focus();
    });
    wrap.append(btn);
    input.form?.addEventListener("submit", () => setReveal(btn, input, false));
  }
}

/** Le champ change de rôle (mot de passe ↔ adresse e-mail) : bouton visible seulement pour un mot de passe. */
function setPasswordField(input, isPassword) {
  const btn = input.closest(".pw")?.querySelector(".reveal");
  if (btn) {
    btn.hidden = !isPassword;
    if (isPassword) setReveal(btn, input, false);
  }
  input.type = isPassword ? "password" : "email";
}

addRevealButtons();
