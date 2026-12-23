"use strict";
const el = (id) => document.getElementById(id);
const hashArg = (re) => (location.hash.match(re) || [])[1] || null;
const invite = hashArg(/^#\/invite\/([\w-]+)$/);
const verifyToken = hashArg(/^#\/verify\/([\w-]+)$/);
const resetToken = hashArg(/^#\/reset\/([\w-]+)$/);
let after = "/app";                   // page ouverte une fois connecté

async function post(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json", "x-helpme": "1" },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = data.detail;
    throw new Error(Array.isArray(d) ? t("Vérifiez les champs du formulaire.") : t(d || "Connexion impossible"));
  }
  return data;
}

function showError(e) { el("error").textContent = e.message || String(e); }

const VIEWS = { login: "form", register: "register", sent: "sent", verifying: "verifying", forgot: "forgot", reset: "reset", setup: "setup" };
function show(which) {
  for (const [name, id] of Object.entries(VIEWS)) el(id).classList.toggle("hidden", name !== which);
  el("error").textContent = "";
  const focus = { login: "email", register: "reg-name", sent: "sent", forgot: "forgot-email", reset: "reset-password", setup: "setup-code" }[which];
  if (focus) el(focus).focus();
}

async function joinAndGo() {
  if (!invite) return (location.href = after);
  const r = await post(`/api/invites/${invite}/accept`);
  location.href = `/app#/device/${r.device_id}`;
}

el("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  el("error").textContent = "";
  try {
    await post("/api/auth/login", { email: el("email").value, password: el("password").value });
    await joinAndGo();
  } catch (err) { showError(err); }
});

el("register").addEventListener("submit", async (e) => {
  e.preventDefault();
  el("error").textContent = "";
  const body = {
    name: el("reg-name").value, email: el("reg-email").value, password: el("reg-password").value, locale: I18N.lang,
    accept_terms: el("reg-terms").checked,
  };
  try {
    // invitation : l'adresse est confirmée par e-mail avant la création du compte, puis l'invitation est acceptée
    if (invite) await post(`/api/invites/${invite}/register`, body);
    el("sent-text").textContent = t("Nous avons envoyé un lien à {email}. Ouvrez-le pour activer votre compte : il est valable 24 heures.",
      { email: body.email.trim() });
    show("sent");
  } catch (err) { showError(err); }
});
el("to-register").addEventListener("click", () => show("register"));
el("to-forgot").addEventListener("click", () => {
  el("forgot-email").value = el("email").value;
  show("forgot");
});
el("forgot-back").addEventListener("click", () => show("login"));
el("forgot").addEventListener("submit", async (e) => {
  e.preventDefault();
  el("error").textContent = "";
  const email = el("forgot-email").value.trim();
  try {
    await post("/api/auth/password/forgot", { email });
    // même message que le compte existe ou non
    el("sent-text").textContent = t("Si un compte existe avec {email}, un lien pour choisir un nouveau mot de passe vient de lui être envoyé. Il est valable une heure.", { email });
    show("sent");
  } catch (err) { showError(err); }
});
el("reset").addEventListener("submit", async (e) => {
  e.preventDefault();
  el("error").textContent = "";
  try {
    const r = await post("/api/auth/password/reset", { token: resetToken, password: el("reset-password").value });
    location.href = r.go || "/app";
  } catch (err) { showError(err); }
});
el("setup").addEventListener("submit", async (e) => {
  e.preventDefault();
  el("error").textContent = "";
  try {
    const r = await post("/api/auth/setup", {
      code: el("setup-code").value, name: el("setup-name").value, email: el("setup-email").value,
      password: el("setup-password").value,
    });
    location.href = r.go || "/app";
  } catch (err) { showError(err); }
});
el("to-login").addEventListener("click", () => show("login"));
el("sent-back").addEventListener("click", () => show("login"));

async function verify() {
  show("verifying");
  history.replaceState(null, "", "/login");          // le lien ne reste pas dans l'historique
  try {
    const r = await post("/api/auth/verify", { token: verifyToken });
    location.href = r.go || "/app";
  } catch (err) {
    show("login");
    showError(err);
  }
}

(async () => {
  await setupI18n(new URLSearchParams(location.search).get("lang"));
  fillLangMenu(el("lang"), () => {
    // le choix du menu l'emporte sur la langue passée par le site (?lang=…)
    const url = new URL(location.href);
    url.searchParams.delete("lang");
    location.replace(url);
  });
  const options = await fetch("/api/auth/options").then((r) => (r.ok ? r.json() : null)).catch(() => null) || {};
  el("to-register").classList.toggle("hidden", !invite);
  if (options.setup) return show("setup");
  show("login");

  if (verifyToken) return verify();
  if (resetToken) {
    history.replaceState(null, "", "/login");        // le lien ne reste pas dans l'historique
    return show("reset");
  }
  if (location.hash === "#/forgot") show("forgot");
  if (!invite) return;

  const r = await fetch(`/api/invites/${invite}`);
  if (!r.ok) {
    el("error").textContent = t("Ce lien d'invitation n'est plus valable. Demandez-en un nouveau.");
    return;
  }
  const info = await r.json();
  el("invite-title").textContent = t("{inviter} vous invite à aider « {device} »", { inviter: info.inviter, device: info.device_label });
  el("invite").classList.remove("hidden");
  el("login-intro").textContent = t("Connectez-vous pour accepter l'invitation.");
  el("login-go").textContent = t("Se connecter et rejoindre");
  // déjà connecté ? on rejoint directement
  const me = await fetch("/api/me");
  if (me.ok) return joinAndGo().catch(showError);
  show("register");
})();
