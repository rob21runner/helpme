"use strict";
const { invoke } = window.__TAURI__.core;
const win = window.__TAURI__.window.getCurrentWindow();

const input = document.getElementById("code");
const msg = document.getElementById("msg");
const go = document.getElementById("go");

const ERRORS = {
  invalid_code: "Ce code ne fonctionne pas. Vérifiez-le, ou demandez-en un nouveau à votre proche.",
  offline: "Pas de connexion à internet. Vérifiez votre connexion puis réessayez.",
  other: "Quelque chose n'a pas marché. Réessayez dans un moment.",
};   // traduits à l'affichage

// Majuscules + tiret automatique : ABCD-1234
input.addEventListener("input", () => {
  const raw = input.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
  input.value = raw.length > 4 ? `${raw.slice(0, 4)}-${raw.slice(4)}` : raw;
  msg.textContent = "";
});

let auto = false;   // code fourni par l'installeur personnalisé

const form = document.getElementById("form");
form.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (input.value.replace("-", "").length !== 8) {
    msg.className = "msg error";
    msg.textContent = t("Le code fait 8 caractères.");
    return;
  }
  go.disabled = true;
  msg.className = "msg";
  msg.textContent = t("Un instant…");
  try {
    const r = await invoke("enroll", { code: input.value, informed: true });
    document.getElementById("done-text").textContent =
      t("La petite bouée est maintenant sur le côté de votre écran. Si vous avez besoin de {helper}, cliquez simplement dessus.", { helper: r.helper_name });
    document.getElementById("step-code").classList.add("hidden");
    document.getElementById("step-done").classList.remove("hidden");
    document.getElementById("close").focus();
  } catch (err) {
    msg.className = "msg error";
    msg.textContent = auto && String(err) === "invalid_code"
      ? t("Ce programme d'installation a expiré. Demandez un code à votre proche et tapez-le ici.")
      : t(ERRORS[String(err)] || ERRORS.other);
    if (auto && String(err) === "invalid_code") input.value = "";
    auto = false;
    go.disabled = false;
    input.focus();
  }
});

// 1) Information de la personne aidée, toujours en premier : rien n'est appairé avant « J'ai compris ».
document.getElementById("privacy").addEventListener("click", (e) => {
  e.preventDefault();
  invoke("open_privacy").catch(() => {});
});
document.getElementById("understood").addEventListener("click", async () => {
  document.getElementById("step-info").classList.add("hidden");
  document.getElementById("step-code").classList.remove("hidden");
  // 2) Installeur téléchargé depuis le dashboard : le code est déjà connu, on s'appaire sans le redemander.
  const code = await invoke("installer_code").catch(() => null);
  if (code) {
    auto = true;
    input.value = code;
    form.requestSubmit();
  } else {
    input.focus();
  }
});

document.getElementById("close").addEventListener("click", () => win.close());
