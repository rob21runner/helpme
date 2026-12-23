"use strict";
// Avertissement anti-arnaque (fenêtre « alert ») ou annonce d'une réparation (fenêtre « notice »).
const { invoke } = window.__TAURI__.core;
const $ = (id) => document.getElementById(id);

function button(label, choice, primary = false) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = `big${primary ? " primary" : ""}`;
  b.textContent = label;
  b.addEventListener("click", () => invoke("alert_choice", { choice }));
  return b;
}

function rules(items) {
  $("w-rules").replaceChildren(...items.map((t) => { const li = document.createElement("li"); li.textContent = t; return li; }));
  $("w-rules").classList.toggle("hidden", !items.length);
}

function showAlert(helper, a) {
  document.body.className = "warn danger";
  const label = a.label || t("un programme de prise en main");
  const actions = [];
  if (a.kind === "remote_tool") {
    $("w-title").textContent = t("Attention : quelqu'un peut prendre la main sur votre ordinateur");
    $("w-text").textContent = t("Le programme « {label} » vient de s'ouvrir. Si une personne vous a appelé pour vous demander de l'installer, c'est une arnaque.", { label });
    actions.push(button(t("Fermer {label}", { label }), "close_tool", true), button(t("C'est moi qui l'ai ouvert"), "dismiss"));
  } else if (a.kind === "scam_page") {
    $("w-title").textContent = t("Cette page est une arnaque");
    $("w-text").textContent = t("Votre ordinateur n'a pas de virus. Microsoft n'affiche jamais de numéro à appeler et ne bloque jamais un ordinateur.");
    actions.push(button(t("Fermer la page piégée"), "close_browser", true), button(t("J'ai compris"), "dismiss"));
  } else {
    $("w-title").textContent = t("Danger : votre banque est ouverte pendant qu'un inconnu peut voir votre écran");
    $("w-text").textContent = t("Le programme « {label} » est ouvert en même temps que votre banque.", { label });
    actions.push(button(t("Tout fermer maintenant"), "close_all", true), button(t("J'ai compris"), "dismiss"));
  }
  rules([
    t("N'appelez aucun numéro affiché."),
    t("Ne donnez ni code, ni mot de passe, ni carte bancaire."),
    t("{helper} a été prévenu et va vous aider.", { helper }),
  ]);
  actions.push(button(t("Écrire à {helper}", { helper }), "write_helper"));
  $("w-actions").replaceChildren(...actions);
  $("w-sound").play().catch(() => {});
  actions[0].focus();
}

function showNotice(helper, n) {
  document.body.className = `warn notice ${n.state || "running"}`;
  $("w-icon").textContent = n.state === "failed" ? "!" : n.state === "done" ? "✓" : "…";
  // phrase-modèle du catalogue (« ferme le programme {app} ») précédée du nom de l'aidant, traduite en entier
  const sentence = n.notice_template
    ? t(`{helper} ${n.notice_template}`, { helper, ...(n.params || {}) })
    : n.notice ? `${helper} ${n.notice}` : t("{helper} répare votre ordinateur", { helper });
  if (n.kind === "restart_pc") {
    $("w-title").textContent = t("{helper} va redémarrer l'ordinateur dans 2 minutes", { helper });
    $("w-text").textContent = t("Enregistrez ce que vous êtes en train de faire. Vous pouvez aussi annuler.");
    $("w-actions").replaceChildren(button(t("Annuler le redémarrage"), "cancel_restart", true), button(t("D'accord"), "dismiss"));
  } else {
    $("w-title").textContent = n.state === "done" ? t("C'est réparé") : n.state === "failed" ? t("La réparation n'a pas marché") : `${sentence}…`;
    $("w-text").textContent = n.state === "running" ? t("Vous n'avez rien à faire.") : (n.message ? t(n.message, n.vars || undefined) : "");
    $("w-actions").replaceChildren(button(t("Fermer"), "dismiss"));
  }
  rules([]);
}

async function refresh() {
  const s = await invoke("alert_get");
  await I18N_READY;
  const helper = s.helper || t("Votre proche");
  if (!s.data) return;
  if (s.mode === "alert") showAlert(helper, s.data); else showNotice(helper, s.data);
}
window.refreshAlert = refresh;
refresh();
