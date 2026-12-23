"use strict";
// Changement d'aidant : code du nouvel aidant, puis confirmation avec son nom. Rien ne change avant « Confirmer ».
const { invoke } = window.__TAURI__.core;
const win = window.__TAURI__.window.getCurrentWindow();
const $ = (id) => document.getElementById(id);
const input = $("code"), go = $("go");

const ERRORS = {
  invalid_code: "Ce code ne fonctionne pas. Vérifiez-le, ou demandez-en un nouveau à votre proche.",
  offline: "Pas de connexion à internet. Vérifiez votre connexion puis réessayez.",
  too_soon: "Trop d'essais. Attendez quelques minutes puis réessayez.",
  other: "Quelque chose n'a pas marché. Réessayez dans un moment.",
};   // traduits à l'affichage

function show(step) {
  for (const id of ["step-code", "step-confirm", "step-done"]) $(id).classList.toggle("hidden", id !== step);
}
function say(el, text, error) {
  el.className = error ? "msg error" : "msg";
  el.textContent = text;
}
const explain = (err) => t(ERRORS[String(err)] || ERRORS.other);

input.addEventListener("input", () => {
  const raw = input.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
  input.value = raw.length > 4 ? `${raw.slice(0, 4)}-${raw.slice(4)}` : raw;
  $("msg").textContent = "";
});

$("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (input.value.replace("-", "").length !== 8) return say($("msg"), t("Le code fait 8 caractères."), true);
  go.disabled = true;
  say($("msg"), t("Un instant…"));
  try {
    const p = await invoke("transfer_preview", { code: input.value });
    if (p.same) {
      invoke("forget_installer_code").catch(() => {});
      return say($("msg"), t("{helper} s'occupe déjà de cet ordinateur : rien à changer.", { helper: p.new }));
    }
    $("confirm-title").textContent = t("Confier cet ordinateur à {helper} ?", { helper: p.new });
    $("new-can").textContent = t("{helper} pourra vous aider", { helper: p.new });
    $("old-cannot").textContent = t("{helper} n'y aura plus accès", { helper: p.current });
    $("confirm").textContent = t("Confier à {helper}", { helper: p.new });
    say($("msg"), "");
    say($("msg2"), "");
    show("step-confirm");
    $("cancel").focus();                       // le choix prudent d'abord
  } catch (err) {
    say($("msg"), explain(err), true);
    input.focus();
  } finally {
    go.disabled = false;
  }
});

$("cancel").addEventListener("click", () => {
  invoke("forget_installer_code").catch(() => {});
  win.close();
});
$("confirm").addEventListener("click", async () => {
  $("confirm").disabled = $("cancel").disabled = true;
  say($("msg2"), t("Un instant…"));
  try {
    await invoke("transfer", { code: input.value });
    const s = await invoke("get_state");
    $("done-text").textContent = t("Si vous avez besoin de {helper}, cliquez simplement sur la bouée.", { helper: s.helper_name });
    show("step-done");
    $("close").focus();
  } catch (err) {
    say($("msg2"), explain(err), true);
    $("confirm").disabled = $("cancel").disabled = false;
  }
});
$("close").addEventListener("click", () => win.close());

// Installeur téléchargé par le nouvel aidant et lancé ici : son code est déjà connu.
I18N_READY.then(() => invoke("installer_code")).then((code) => {
  if (!code) return;
  input.value = code;
  $("form").requestSubmit();
}).catch(() => {});
