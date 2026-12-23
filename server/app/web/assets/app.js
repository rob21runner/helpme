"use strict";
// Dashboard Help Me. Toute donnée venant des agents (titres de fenêtres, noms de programmes…) est insérée
// en texte (textContent), jamais en HTML : aucune injection possible depuis un ordinateur appairé.

const $ = (id) => document.getElementById(id);
const state = { me: null, devices: [], selected: null, snapshot: null, installer: null, tab: "requests" };

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;            // CSSOM : autorisé par la CSP
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}
const icon = (name) => {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
};

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { "x-helpme": "1", ...(typeof opts.body === "string" ? { "content-type": "application/json" } : {}), ...(opts.headers || {}) },
  });
  if (r.status === 401) { location.href = `/login${location.hash.startsWith("#/invite/") ? location.hash : ""}`; throw new Error("401"); }
  if (!r.ok) {
    const d = (await r.json().catch(() => ({}))).detail;
    throw new Error(Array.isArray(d) ? t("Vérifiez les champs du formulaire.") : t(d || r.statusText));
  }
  return r;
}
const getJSON = async (path, opts) => (await api(path, opts)).json();

// ------------------------------------------------------------------ formats
const fmtDate = (iso) => iso ? new Intl.DateTimeFormat(I18N.locale, { dateStyle: "long", timeStyle: "short" }).format(new Date(iso)) : "—";
const fmtShort = (iso) => {
  const d = new Date(iso), today = new Date();
  const sameDay = d.toDateString() === today.toDateString();
  const yest = new Date(today - 864e5).toDateString() === d.toDateString();
  const time = new Intl.DateTimeFormat(I18N.locale, { timeStyle: "short" }).format(d);
  if (sameDay) return t("Aujourd'hui, {time}", { time });
  if (yest) return t("Hier, {time}", { time });
  return new Intl.DateTimeFormat(I18N.locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(d);
};
function ago(iso) {
  if (!iso) return t("jamais");
  const s = (Date.now() - new Date(iso)) / 1000;
  const rtf = new Intl.RelativeTimeFormat(I18N.lang, { numeric: "auto" });
  if (s < 60) return t("à l'instant");
  if (s < 3600) return rtf.format(-Math.round(s / 60), "minute");
  if (s < 86400) return rtf.format(-Math.round(s / 3600), "hour");
  return rtf.format(-Math.round(s / 86400), "day");
}
const gb = (b) => b == null ? "—" : t("{n} Go", { n: (b / 1024 ** 3).toLocaleString(I18N.locale, { maximumFractionDigits: 1 }) });
const pct = (a, b) => (b ? Math.round((a / b) * 100) : 0);
const duration = (s) => {
  if (s == null) return "—";
  const d = Math.floor(s / 86400), hh = Math.floor((s % 86400) / 3600);
  return d ? t("{d} j {h} h", { d, h: hh }) : t("{h} h {m} min", { h: hh, m: Math.floor((s % 3600) / 60) });
};
const ttlText = (iso) => {
  const hours = Math.round((new Date(iso) - Date.now()) / 36e5);
  return hours >= 48 ? t("{n} jours", { n: Math.round(hours / 24) }) : t("{n} heures", { n: hours });
};
const statusText = (d) => d.online ? t("En ligne") : t("Vu {when}", { when: ago(d.last_seen_at) });
const isOwner = (d) => !!d && !!state.me && d.owner_id === state.me.id;
// « OUTLOOK.EXE » → « Outlook », « chrome.exe » → « Chrome »
const appName = (exe) => {
  const n = exe.replace(/\.exe$/i, "");
  return n.charAt(0).toUpperCase() + (n === n.toUpperCase() ? n.slice(1).toLowerCase() : n.slice(1));
};

// ------------------------------------------------------------------ navigation
function hideDeviceViews() {
  for (const id of ["welcome", "device-view", "messages-view", "device-tabs", "alerts"]) $(id).classList.add("hidden");
}
function setView(view) { document.body.dataset.view = view; }

function renderToolbar() {
  const d = state.devices.find((x) => x.id === state.selected);
  $("rename").classList.toggle("hidden", !isOwner(d));
  $("control").classList.toggle("hidden", !d);
  $("repair").classList.toggle("hidden", !d);
  $("share").classList.toggle("hidden", !d);
  if (d) {
    $("control").disabled = !d.online;
    $("control").title = d.online ? "" : t("L'ordinateur doit être allumé et connecté à internet.");
  }
  $("remove").classList.toggle("hidden", !isOwner(d));
  $("admin-open").setAttribute("aria-current", state.admin ? "true" : "false");
  $("account-open").setAttribute("aria-current", state.account ? "true" : "false");
  if (state.account) {
    $("title").textContent = t("Mon compte");
    $("subtitle").replaceChildren(t("Vos données, vos documents"));
    document.title = `${t("Mon compte")} – Help Me`;
    return;
  }
  if (state.admin) {
    $("title").textContent = t("Administration");
    $("subtitle").replaceChildren(t("Gestion du service Help Me"));
    document.title = `${t("Administration")} – Help Me`;
    return;
  }
  if (!d) {
    $("title").textContent = state.me ? t("Bonjour {name}", { name: state.me.name }) : t("Bonjour");
    $("subtitle").replaceChildren(state.devices.length
      ? (() => {
          const unseen = state.devices.reduce((n, x) => n + x.unseen, 0);
          const unread = state.devices.reduce((n, x) => n + (x.unread_messages || 0), 0);
          const parts = [unseen && tn(unseen, "{n} demande d'aide à regarder", "{n} demandes d'aide à regarder"),
                         unread && tn(unread, "{n} message non lu", "{n} messages non lus")].filter(Boolean);
          return parts.length ? parts.join(" · ") : t("Tout est calme.");
        })()
      : "");
    document.title = "Help Me";
    return;
  }
  $("title").textContent = d.label;
  $("subtitle").replaceChildren(h("span", { class: `dot${d.online ? " on" : ""}`, "aria-hidden": "true" }), statusText(d),
    d.hostname ? ` · ${d.hostname}` : "",
    isOwner(d) ? (d.helpers > 1 ? ` · ${tn(d.helpers - 1, "partagé avec {n} aidant", "partagé avec {n} aidants")}` : "")
      : ` · ${t("partagé par {name}", { name: d.owner_name })}`);
  document.title = `${d.label} – Help Me`;
}

// ------------------------------------------------------------------ appareils
function renderDevices() {
  const box = $("devices");
  box.replaceChildren();
  if (!state.devices.length) {
    box.append(h("p", { class: "sidebar-empty" }, t("Aucun appareil pour l'instant.")));
  }
  for (const d of state.devices) {
    box.append(h("button", {
      class: "device-item", type: "button", "aria-current": state.selected === d.id ? "true" : null,
      onclick: () => selectDevice(d.id),
      "aria-label": [d.label, statusText(d),
        d.unseen && tn(d.unseen, "{n} demande d'aide non lue", "{n} demandes d'aide non lues"),
        d.unread_messages && tn(d.unread_messages, "{n} message non lu", "{n} messages non lus"),
        d.alerts_unseen && t("alerte de sécurité")].filter(Boolean).join(", "),
    },
      h("span", { class: "name" }, d.label),
      d.alerts_unseen ? h("span", { class: "pill count danger", "aria-hidden": "true" }, "!")
        : d.unseen + (d.unread_messages || 0) ? h("span", { class: "pill count", "aria-hidden": "true" }, d.unseen + (d.unread_messages || 0)) : null,
      h("span", { class: "status", "aria-hidden": "true" }, h("span", { class: `dot${d.online ? " on" : ""}` }), statusText(d)),
    ));
  }
  const hasDevices = state.devices.length > 0;
  $("welcome-title").textContent = hasDevices ? t("Choisissez un appareil") : t("Aidez vos proches en un clic");
  $("welcome-text").textContent = hasDevices
    ? t("Quand un proche clique sur sa bouée, sa demande apparaît ici avec une capture de son écran.")
    : t("Installez Help Me sur l'ordinateur d'un proche : une petite bouée s'affiche sur son écran. Quand il clique dessus, vous recevez une capture de son écran et l'état de sa machine.");
  $("welcome-add").classList.toggle("hidden", hasDevices);
  renderToolbar();
}

async function loadDevices() {
  state.devices = await getJSON("/api/devices");
  if (state.selected && !state.devices.some((d) => d.id === state.selected)) closeDevice();
  renderDevices();
}

function closeDevice() {
  closeAdmin();
  state.selected = state.snapshot = null;
  $("device-view").classList.add("hidden");
  $("messages-view").classList.add("hidden");
  $("alerts").classList.add("hidden");
  $("device-tabs").classList.add("hidden");
  $("welcome").classList.remove("hidden");
  history.replaceState(null, "", "/");
  setView("list");
  renderDevices();
}

async function selectDevice(id, snapshotId, tab) {
  const changed = state.selected !== id || state.admin;
  closeAdmin();
  state.selected = id;
  setView("device");
  renderDevices();
  $("welcome").classList.add("hidden");
  $("device-tabs").classList.remove("hidden");
  if (changed) $("alerts").replaceChildren();
  loadAlerts(id);
  const want = tab || (snapshotId ? "requests" : state.tab);
  if (want !== state.tab || changed) showTab(want, true);
  else $("device-view").classList.toggle("hidden", state.tab !== "requests");
  if (state.tab === "messages") return;
  const snaps = await getJSON(`/api/devices/${id}/snapshots`);
  renderRequests(snaps);
  const target = snapshotId || (snaps.some((s) => s.id === state.snapshot) ? state.snapshot : snaps[0]?.id);
  if (target) openSnapshot(target);
  else {
    state.snapshot = null;
    $("snapshot").replaceChildren(h("div", { class: "list" }, h("p", { class: "list-empty" },
      t("Aucune demande pour l'instant. Quand votre proche cliquera sur sa bouée, sa demande apparaîtra ici."))));
  }
}

function renderRequests(snaps) {
  const list = $("requests");
  list.replaceChildren();
  if (!snaps.length) list.append(h("p", { class: "list-empty" }, t("Aucune demande.")));
  for (const s of snaps) {
    list.append(h("button", {
      class: "list-row request", type: "button", role: "listitem", "data-id": s.id,
      "aria-current": state.snapshot === s.id ? "true" : null, onclick: () => openSnapshot(s.id),
    },
      h("span", { class: "when" }, fmtShort(s.created_at),
        s.seen ? null : h("span", { class: "pill" }, t("Nouvelle"))),
      h("span", { class: "what" }, s.active_window || t("Fenêtre inconnue"))));
  }
}

// ------------------------------------------------------------------ demande d'aide (capture)
function row(k, v) {
  return h("div", { class: "list-row" }, h("span", { class: "k" }, k), h("span", { class: "v" }, v));
}
function meter(k, v, ratio) {
  return h("div", { class: "list-row" }, h("div", { class: "meter" },
    h("div", { class: "row" }, h("span", { class: "k" }, k), h("span", { class: "v" }, v)),
    h("div", { class: `bar${ratio >= 90 ? " warn" : ""}`, role: "meter", "aria-valuemin": "0", "aria-valuemax": "100",
      "aria-valuenow": String(Math.round(ratio)), "aria-label": t("{k} : {n} %", { k, n: Math.round(ratio) }) },
      h("i", { style: `width:${Math.min(100, Math.max(0, ratio))}%` }))));
}

async function openSnapshot(id) {
  state.snapshot = id;
  const s = await getJSON(`/api/snapshots/${id}`);
  history.replaceState(null, "", `#/snapshot/${id}`);
  const d = s.data || {}, sys = d.system || {}, mem = d.memory || {}, cpu = d.cpu || {};
  const disks = (d.disks || []).filter((k) => k.total > 0).slice(0, 4);
  const procs = (d.processes || []).slice(0, 12);

  // replaceChildren() écrirait « null » pour une capture absente : on filtre
  $("snapshot").replaceChildren(...[
    h("div", { class: "snap-head" },
      h("div", {},
        h("h2", { class: "t-title-2" }, d.active_app ? t("Dans {app}", { app: appName(d.active_app) }) : t("Demande d'aide")),
        h("p", { class: "t-secondary" }, `${fmtDate(s.created_at)} · ${s.active_window || t("fenêtre inconnue")}`)),
      s.has_screenshot ? h("a", { class: "btn btn--tinted", href: `/api/snapshots/${id}/screenshot`, target: "_blank", rel: "noopener" },
        icon("open"), t("Ouvrir l'image")) : null),
    s.has_screenshot
      ? h("a", { class: "shot", href: `/api/snapshots/${id}/screenshot`, target: "_blank", rel: "noopener", "aria-label": t("Agrandir la capture d'écran") },
          h("img", { src: `/api/snapshots/${id}/screenshot`, alt: t("Écran de {name} au moment de la demande", { name: s.device_label }) }))
      : null,
    h("div", { id: "diag" }),
    h("div", { class: "facts-grid" },
      h("section", {},
        h("h3", { class: "t-section" }, t("État de l'ordinateur")),
        h("div", { class: "list" },
          cpu.usage_pct != null ? meter(t("Processeur"), `${Math.round(cpu.usage_pct)} %`, cpu.usage_pct) : null,
          mem.total ? meter(t("Mémoire"), t("{used} sur {total}", { used: gb(mem.used), total: gb(mem.total) }), pct(mem.used, mem.total)) : null,
          ...disks.map((k) => meter(t("Disque {name}", { name: k.mount.replace(/\\$/, "") }), t("{n} libres", { n: gb(k.available) }), pct(k.total - k.available, k.total))))),
      h("section", {},
        h("h3", { class: "t-section" }, t("Système")),
        h("div", { class: "list" },
          row("Windows", sys.os || "—"),
          row(t("Nom de l'ordinateur"), sys.hostname || "—"),
          row(t("Allumé depuis"), duration(sys.uptime_s)),
          row(t("Modèle du processeur"), cpu.model || "—"),
          row(t("Version de Help Me"), d.agent_version || "—")))),
    procs.length ? h("section", {},
      h("h3", { class: "t-section" }, t("Programmes les plus gourmands")),
      h("div", { class: "list" }, h("table", { class: "procs" },
        h("thead", {}, h("tr", {}, h("th", { scope: "col" }, t("Programme")), h("th", { scope: "col" }, t("Processeur")), h("th", { scope: "col" }, t("Mémoire")))),
        h("tbody", {}, procs.map((p) => h("tr", {},
          h("td", {}, p.name), h("td", {}, `${(p.cpu_pct ?? 0).toLocaleString(I18N.locale, { maximumFractionDigits: 1 })} %`),
          h("td", {}, t("{n} Mo", { n: Math.round((p.memory ?? 0) / 1024 ** 2).toLocaleString(I18N.locale) })))))))) : null,
  ].filter(Boolean));

  loadDiagnosis(id);
  for (const b of $("requests").querySelectorAll(".request")) {
    const on = b.dataset.id === id;
    if (on) { b.setAttribute("aria-current", "true"); b.querySelector(".pill")?.remove(); } else b.removeAttribute("aria-current");
  }
  await loadDevices();
}

// ------------------------------------------------------------------ ajouter un appareil
const add = { label: "", code: null, expires: null };

function addStep(step) {
  for (const id of ["add-name", "add-how", "add-downloaded", "add-code"]) $(id).classList.toggle("hidden", id !== step);
  fillTemplates($("add-dialog"), { name: add.label, ttl: add.expires ? ttlText(add.expires) : t("3 jours"), file: add.file || "" });
  $("add-dialog").querySelector(`#${step} .btn--prominent, #${step} input`)?.focus();
}

async function openAdd() {
  add.label = ""; add.code = add.expires = null;
  $("add-label").value = "";
  $("add-error").classList.add("hidden");
  addStep("add-name");
  $("add-dialog").showModal();
  state.installer = await getJSON("/api/installer").catch(() => ({ available: false }));
}

$("add").addEventListener("click", openAdd);
$("welcome-add").addEventListener("click", openAdd);

$("add-next").addEventListener("click", () => {
  add.label = $("add-label").value.trim();
  if (!add.label) return $("add-label").focus();
  const available = state.installer?.available;
  $("download").classList.toggle("hidden", !available);
  $("installer-note").textContent = available
    ? t("Ouvrez ce fichier sur l'ordinateur de votre proche, ou envoyez-le-lui. Il s'installe et se connecte tout seul : rien à taper.")
    : t("L'installeur n'est pas encore disponible sur ce serveur. Utilisez un code d'appairage.");
  $("show-code").textContent = available ? t("Help Me est déjà installé ? Obtenir un code") : t("Obtenir un code d'appairage");
  $("show-code").className = available ? "btn btn--plain" : "btn btn--prominent btn--large btn--block";
  addStep("add-how");
});
$("add-label").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("add-next").click(); } });
$("add-cancel").addEventListener("click", () => $("add-dialog").close());
for (const b of document.querySelectorAll("[data-close]")) b.addEventListener("click", () => b.closest("dialog").close());

function addBody() {
  const body = { label: add.label };
  return JSON.stringify(body);
}

function addError(text) {
  $("add-error").textContent = text;
  $("add-error").classList.remove("hidden");
}

$("download").addEventListener("click", async () => {
  const btn = $("download");
  btn.disabled = true;
  try {
    const r = await api("/api/installer", { method: "POST", body: addBody() });
    const name = (r.headers.get("content-disposition") || "").match(/filename="?([^";]+)"?/)?.[1] || "HelpMe-Installer.exe";
    add.expires = r.headers.get("x-enrollment-expires");
    const url = URL.createObjectURL(await r.blob());
    const a = h("a", { href: url, download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    add.file = name;
    addStep("add-downloaded");
  } catch (e) {
    addError(t("Le téléchargement n'a pas abouti ({error}). Réessayez, ou utilisez un code.", { error: e.message }));
  } finally {
    btn.disabled = false;
  }
});

$("show-code").addEventListener("click", async () => {
  try {
    const r = await getJSON("/api/enrollments", { method: "POST", body: addBody() });
    add.code = r.code; add.expires = r.expires_at;
    $("code").textContent = r.code;
    addStep("add-code");
  } catch (e) {
    addError(t("Impossible de créer un code ({error}).", { error: e.message }));
  }
});

// ------------------------------------------------------------------ renommer / retirer
$("rename").addEventListener("click", () => {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  $("rename-label").value = d.label;
  $("rename-dialog").showModal();
  $("rename-label").select();
});
$("rename-go").addEventListener("click", async () => {
  const label = $("rename-label").value.trim();
  if (!label) return $("rename-label").focus();
  await getJSON(`/api/devices/${state.selected}`, { method: "PATCH", body: JSON.stringify({ label }) });
  $("rename-dialog").close();
  await loadDevices();
});
$("rename-label").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); $("rename-go").click(); } });

$("remove").addEventListener("click", () => {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  fillTemplates($("remove-dialog"), { name: d.label });
  $("remove-dialog").showModal();
});
$("remove-go").addEventListener("click", async () => {
  await api(`/api/devices/${state.selected}`, { method: "DELETE" });
  $("remove-dialog").close();
  closeDevice();
  await loadDevices();
});

$("back").addEventListener("click", closeDevice);
$("logout").addEventListener("click", async () => {
  await api("/api/auth/logout", { method: "POST" });
  location.href = "/login";
});

// ------------------------------------------------------------------ partager l'accès à un ordinateur
function shareError(text) {
  $("share-error").textContent = text;
  $("share-error").classList.toggle("hidden", !text);
}

async function loadShare() {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  let data;
  try { data = await getJSON(`/api/devices/${d.id}/members`); } catch (e) { return shareError(e.message); }
  $("share-owner-tools").classList.toggle("hidden", !data.is_owner);
  $("share-intro").textContent = data.is_owner
    ? t("Les aidants invités voient les demandes d'aide, échangent des messages et peuvent prendre la main ou lancer une réparation. Vous seul pouvez renommer, retirer ou partager cet ordinateur.")
    : t("{name} partage cet ordinateur avec vous. Vous pouvez vous retirer à tout moment.", { name: d.owner_name });
  $("share-members").replaceChildren(...data.members.map((m) => {
    const me = m.user_id === state.me.id;
    let action = null;
    if (m.role === "helper" && (data.is_owner || me)) {
      action = h("button", { class: "btn btn--plain destructive-text", type: "button",
        onclick: () => removeMember(d, m, me) }, me ? t("Me retirer") : t("Retirer"));
    }
    return h("div", { class: "list-row member-row", role: "listitem" },
      h("span", { class: "who" }, h("span", { class: "k" }, me ? t("{name} (vous)", { name: m.name }) : m.name),
        h("span", { class: "v t-secondary" }, m.email)),
      h("span", { class: "role" }, m.role === "owner" ? t("Propriétaire") : t("Aidant")),
      action);
  }));
  $("share-invites").replaceChildren(...data.invites.map((i) =>
    h("div", { class: "list-row", role: "listitem" },
      h("span", { class: "k" }, i.note || t("Invitation en attente")),
      h("span", { class: "v t-secondary" }, t("expire dans {ttl}", { ttl: ttlText(i.expires_at) })),
      h("button", { class: "btn btn--plain", type: "button", onclick: async () => {
        await api(`/api/invites/${i.id}`, { method: "DELETE" }).catch((e) => shareError(e.message));
        loadShare();
      } }, t("Annuler")))));
  $("share-invites").classList.toggle("hidden", !data.invites.length);
}

async function removeMember(d, m, me) {
  shareError("");
  try {
    await api(`/api/devices/${d.id}/members/${m.user_id}`, { method: "DELETE" });
  } catch (e) { return shareError(e.message); }
  if (me) {
    $("share-dialog").close();
    state.devices = state.devices.filter((x) => x.id !== d.id);
    closeDevice();
  } else loadShare();
}

$("share").addEventListener("click", () => {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  fillTemplates($("share-dialog"), { name: d.label });
  shareError("");
  $("share-link").classList.add("hidden");
  $("share-note").value = "";
  $("share-members").replaceChildren();
  $("share-invites").replaceChildren();
  $("share-dialog").showModal();
  loadShare();
});

$("share-create").addEventListener("click", async () => {
  shareError("");
  try {
    const r = await getJSON(`/api/devices/${state.selected}/invites`, { method: "POST", body: JSON.stringify({ note: $("share-note").value.trim() }) });
    // l'adresse que l'aidant utilise déjà est la bonne, même derrière un proxy
    $("share-url").value = location.origin + r.path;
    $("share-link").classList.remove("hidden");
    $("share-note").value = "";
    $("share-url").select();
    loadShare();
  } catch (e) { shareError(e.message); }
});

$("share-copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("share-url").value);
    $("share-copy").textContent = t("Lien copié");
  } catch {
    $("share-url").select();
    $("share-copy").textContent = t("Copiez avec Ctrl+C");
  }
  setTimeout(() => { $("share-copy").textContent = t("Copier le lien"); }, 2500);
});

// Lien d'invitation ouvert en étant déjà connecté : on propose de rejoindre.
async function offerJoin(token) {
  history.replaceState(null, "", "/");
  let info;
  try {
    info = await getJSON(`/api/invites/${token}`);
  } catch (e) {
    return toastText(t("Ce lien d'invitation n'est plus valable. Demandez-en un nouveau."));
  }
  $("join-title").textContent = t("{inviter} vous invite à aider « {device} »", { inviter: info.inviter, device: info.device_label });
  $("join-error").classList.add("hidden");
  $("join-go").onclick = async () => {
    try {
      const r = await getJSON(`/api/invites/${token}/accept`, { method: "POST" });
      $("join-dialog").close();
      await loadDevices();
      selectDevice(r.device_id);
    } catch (e) {
      $("join-error").textContent = e.message;
      $("join-error").classList.remove("hidden");
    }
  };
  $("join-dialog").showModal();
}

// ------------------------------------------------------------------ onglets de l'appareil
function showTab(tab, reload = false) {
  const prev = state.tab;
  state.tab = tab;
  $("tab-requests").setAttribute("aria-selected", String(tab === "requests"));
  $("tab-messages").setAttribute("aria-selected", String(tab === "messages"));
  $("device-view").classList.toggle("hidden", tab !== "requests");
  $("messages-view").classList.toggle("hidden", tab !== "messages");
  updateMessagesBadge();
  if (tab === "messages" && (reload || prev !== "messages" || chat.device !== state.selected)) loadMessages();
  if (tab === "requests" && prev === "messages" && state.selected && !reload) selectDevice(state.selected);
}
$("tab-requests").addEventListener("click", () => showTab("requests"));
$("tab-messages").addEventListener("click", () => showTab("messages"));
$("device-tabs").addEventListener("keydown", (e) => {          // flèches gauche/droite, comme un contrôle segmenté
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  const next = state.tab === "requests" ? "messages" : "requests";
  showTab(next);
  $(next === "messages" ? "tab-messages" : "tab-requests").focus();
});

// ------------------------------------------------------------------ messages (discussion permanente)
const chat = { device: null, ids: new Set(), lastDay: "", lastSender: "", rec: null, chunks: [], recStart: 0, recTimer: null, cancelled: false };
const timeOnly = (iso) => new Intl.DateTimeFormat(I18N.locale, { timeStyle: "short" }).format(new Date(iso));
const dayOf = (iso) => {
  const d = new Date(iso), today = new Date();
  if (d.toDateString() === today.toDateString()) return t("Aujourd'hui");
  if (new Date(today - 864e5).toDateString() === d.toDateString()) return t("Hier");
  return new Intl.DateTimeFormat(I18N.locale, { weekday: "long", day: "numeric", month: "long" }).format(d);
};
const mmss = (s) => { s = Math.max(0, Math.round(s || 0)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };

function updateMessagesBadge() {
  const d = state.devices.find((x) => x.id === state.selected);
  const n = d?.unread_messages || 0;
  $("tab-messages-badge").textContent = n;
  $("tab-messages-badge").classList.toggle("hidden", !n);
  $("tab-messages").setAttribute("aria-label", n ? tn(n, "Messages, {n} non lu", "Messages, {n} non lus") : t("Messages"));
}

async function loadMessages() {
  const id = state.selected;
  chat.device = id;
  chat.ids.clear();
  chat.lastDay = chat.lastSender = "";
  $("thread").replaceChildren();
  let list = [];
  try {
    list = await getJSON(`/api/devices/${id}/messages?limit=100`);
  } catch (e) {
    return msgError(t("Impossible de charger les messages : {error}", { error: e.message }));
  }
  if (chat.device !== id) return;
  const d = state.devices.find((x) => x.id === id);
  if (!list.length) {
    $("thread").append(h("p", { class: "list-empty", id: "thread-empty" },
      t("Écrivez à {name} : votre message s'ouvre en grand sur son écran, et la réponse peut se faire à l'oral.", { name: d?.label || t("votre proche") })));
  }
  for (const m of list) addMessage(m);
  scrollThread();
  markRead();
  $("msg-text").focus();
}

function markRead() {
  const d = state.devices.find((x) => x.id === chat.device);
  if (!d || document.hidden || state.tab !== "messages" || state.selected !== d.id) return;
  if (d.unread_messages) {
    d.unread_messages = 0;
    renderDevices();
    updateMessagesBadge();
  }
  api(`/api/devices/${d.id}/messages/read`, { method: "POST" }).catch(() => {});
}

function addMessage(m) {
  if (chat.ids.has(m.id) || m.device_id !== chat.device) return;
  chat.ids.add(m.id);
  $("thread-empty")?.remove();
  const day = dayOf(m.created_at);
  if (day !== chat.lastDay) {
    chat.lastDay = day;
    chat.lastSender = "";
    $("thread").append(h("p", { class: "day" }, day));
  }
  const d = state.devices.find((x) => x.id === m.device_id);
  const mine = m.sender === "helper" && (!m.author_id || m.author_id === state.me.id);
  const who = m.sender === "helper" ? (mine ? t("Vous") : m.author) : (d?.label || t("Votre proche"));
  let body;
  if (m.kind === "audio") {
    body = h("button", { class: "voice", type: "button", "aria-label": t("Message vocal de {name}, {duration}", { name: who, duration: mmss(m.duration_s) }) },
      h("span", { class: "play" }, icon("play")), h("span", { class: "track" }), mmss(m.duration_s));
    body.addEventListener("click", () => playVoice(m, body));
  } else if (m.kind === "image") {
    body = h("a", { class: "bubble media", href: `/api/messages/${m.id}/file`, target: "_blank", rel: "noopener" },
      h("img", { class: "photo", src: `/api/messages/${m.id}/file`, alt: m.sender === "helper" ? t("Image envoyée") : t("Photo de l'écran de {name}", { name: who }), loading: "lazy" }));
  } else {
    body = h("div", { class: "bubble" }, m.text);
  }
  const senderKey = m.sender === "helper" ? `helper:${m.author_id || ""}` : m.sender;
  const same = chat.lastSender === senderKey;
  chat.lastSender = senderKey;
  const meta = m.sender === "helper" ? `${timeOnly(m.created_at)}${m.read ? ` · ${t("Lu")}` : ""}` : timeOnly(m.created_at);
  $("thread").append(h("div", { class: `msg ${m.sender}${same ? " same" : ""}`, "data-id": m.id, "aria-label": `${who}, ${timeOnly(m.created_at)}` },
    !mine && m.sender === "helper" && !same ? h("span", { class: "author" }, m.author) : null,
    body, h("span", { class: "meta" }, meta)));
}

function scrollThread() { $("thread").scrollTop = $("thread").scrollHeight; }

let voicePlayer = null;
function playVoice(m, btn) {
  if (voicePlayer && voicePlayer.dataset.id === m.id && !voicePlayer.paused) { voicePlayer.pause(); return; }
  voicePlayer?.pause();
  voicePlayer = new Audio(`/api/messages/${m.id}/file`);
  voicePlayer.dataset.id = m.id;
  const setIcon = (name) => btn.querySelector(".play").replaceChildren(icon(name));
  voicePlayer.addEventListener("playing", () => setIcon("pause"));
  voicePlayer.addEventListener("pause", () => setIcon("play"));
  voicePlayer.addEventListener("ended", () => setIcon("play"));
  voicePlayer.play().catch(() => msgError(t("Impossible de lire ce message vocal.")));
}

function msgError(text) {
  $("msg-error").textContent = text;
  $("msg-error").classList.remove("hidden");
  clearTimeout(msgError.t);
  msgError.t = setTimeout(() => $("msg-error").classList.add("hidden"), 7000);
}

function autosize() {
  const area = $("msg-text");
  area.style.height = "auto";
  area.style.height = `${Math.min(area.scrollHeight + 2, 160)}px`;
  $("msg-send").disabled = !area.value.trim() && !chat.rec;
}
$("msg-text").addEventListener("input", autosize);
$("msg-text").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("composer").requestSubmit(); }
});

async function sendMedia(kind, blob, extra = {}) {
  const form = new FormData();
  form.append("kind", kind);
  for (const [k, v] of Object.entries(extra)) form.append(k, v);
  form.append("file", blob, kind === "audio" ? "voix.webm" : "image");
  addMessage(await getJSON(`/api/devices/${chat.device}/messages/media`, { method: "POST", body: form }));
  scrollThread();
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (chat.rec) return stopVoice(true);
  const text = $("msg-text").value.trim();
  if (!text || !chat.device) return;
  $("msg-send").disabled = true;
  try {
    const m = await getJSON(`/api/devices/${chat.device}/messages`, { method: "POST", body: JSON.stringify({ text }) });
    $("msg-text").value = "";
    addMessage(m);
    scrollThread();
  } catch (err) {
    msgError(t("Le message n'est pas parti : {error}", { error: err.message }));
  } finally {
    autosize();
    $("msg-text").focus();
  }
});

$("msg-image").addEventListener("click", () => $("msg-image-file").click());
$("msg-image-file").addEventListener("change", async () => {
  const f = $("msg-image-file").files[0];
  $("msg-image-file").value = "";
  if (!f) return;
  if (f.size > 6e6) return msgError(t("Cette image est trop lourde (6 Mo au plus)."));
  try { await sendMedia("image", f); } catch (err) { msgError(t("L'image n'est pas partie : {error}", { error: err.message })); }
});

$("msg-voice").addEventListener("click", async () => {
  if (chat.rec) return stopVoice(true);
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch {
    return msgError(t("Autorisez le micro dans votre navigateur pour envoyer un message vocal."));
  }
  const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/webm"].find((t) => MediaRecorder.isTypeSupported(t));
  const rec = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 32000 } : undefined);
  chat.rec = rec;
  chat.chunks = [];
  chat.cancelled = false;
  rec.ondataavailable = (ev) => ev.data.size && chat.chunks.push(ev.data);
  rec.onstop = async () => {
    stream.getTracks().forEach((t) => t.stop());
    const seconds = (Date.now() - chat.recStart) / 1000;
    const blob = new Blob(chat.chunks, { type: rec.mimeType || "audio/webm" });
    chat.rec = null;
    $("composer").classList.remove("recording");
    $("rec-bar").classList.add("hidden");
    $("msg-text").classList.remove("hidden");
    $("msg-voice").setAttribute("aria-label", t("Enregistrer un message vocal"));
    autosize();
    if (chat.cancelled) return;
    if (seconds < 0.8) return msgError(t("Message vocal trop court."));
    try { await sendMedia("audio", blob, { duration_s: seconds.toFixed(1) }); }
    catch (err) { msgError(t("Le message vocal n'est pas parti : {error}", { error: err.message })); }
  };
  rec.start(500);
  chat.recStart = Date.now();
  $("composer").classList.add("recording");
  $("msg-text").classList.add("hidden");
  $("rec-bar").classList.remove("hidden");
  $("rec-time").textContent = "0:00";
  $("msg-voice").setAttribute("aria-label", t("Arrêter et envoyer le message vocal"));
  $("msg-send").disabled = false;
  clearInterval(chat.recTimer);
  chat.recTimer = setInterval(() => {
    const s = (Date.now() - chat.recStart) / 1000;
    $("rec-time").textContent = mmss(s);
    if (s >= 180) stopVoice(true);
  }, 250);
});
function stopVoice(send) {
  clearInterval(chat.recTimer);
  if (!chat.rec) return;
  chat.cancelled = !send;
  chat.rec.stop();
}
$("rec-cancel").addEventListener("click", () => stopVoice(false));

function onMessageEvent(msg) {
  const m = msg.message;
  const viewing = state.selected === m.device_id && state.tab === "messages";
  if (viewing) {
    addMessage(m);
    scrollThread();
    if (m.sender === "device") markRead();
  }
  if (m.sender !== "device") return;
  $("ding").play().catch(() => {});
  if (!viewing || document.hidden) {
    const what = m.kind === "audio" ? t("Message vocal") : m.kind === "image" ? t("Photo de son écran") : m.text;
    messageToast(msg.device, what);
    if (canNotifyHere() && document.hidden) {
      const n = new Notification(msg.device.label, { body: what, icon: "/brand/logo/helpme-buoy.svg", tag: `msg-${m.device_id}` });
      n.onclick = () => { window.focus(); selectDevice(m.device_id, null, "messages"); };
    }
  }
}
function onMessageRead(msg) {
  if (msg.device_id !== chat.device) return;
  const read = ` · ${t("Lu")}`;
  for (const el of $("thread").querySelectorAll(".msg.helper .meta")) {
    if (!el.textContent.endsWith(read)) el.textContent += read;
  }
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) markRead(); });

function messageToast(device, text) {
  const node = h("button", { class: "toast", type: "button", role: "status",
    onclick: () => { node.remove(); selectDevice(device.id, null, "messages"); } },
    h("img", { src: "/brand/logo/helpme-buoy.svg", alt: "" }),
    h("div", {}, h("strong", {}, device.label), h("span", {}, text.length > 90 ? `${text.slice(0, 90)}…` : text)));
  document.body.append(node);
  setTimeout(() => node.remove(), 8000);
}

// ------------------------------------------------------------------ alertes de sécurité (anti-arnaque)
const ALERT_HELP = {
  remote_tool: "Un logiciel de prise en main vient de s'ouvrir. Si ce n'est pas vous, appelez votre proche tout de suite : un faux support technique est peut-être en ligne avec lui.",
  scam_page: "Une fausse alerte de sécurité est affichée. Un avertissement est apparu sur son écran avec un bouton pour fermer la page.",
  remote_banking: "Sa banque est ouverte pendant qu'un logiciel de prise en main tourne. Appelez-le immédiatement.",
};
// Titre et détail dans la langue de l'aidant (les anciennes alertes n'ont que le texte français d'origine).
function alertTitle(a) {
  const label = a.label || (a.tool ? appName(a.tool) : "");
  if (a.kind === "remote_tool" && label) return t("{label} vient de s'ouvrir", { label });
  if (a.kind === "scam_page") return t("Fausse alerte de sécurité à l'écran");
  if (a.kind === "remote_banking" && label) return t("Banque ouverte pendant que {label} tourne", { label });
  return a.title || t("Alerte de sécurité");
}
function alertDetail(a) {
  if (a.evidence && a.evidence_source === "screen") return t("Texte affiché : « {text} »", { text: a.evidence });
  if (a.evidence) return t("Page : « {text} »", { text: a.evidence });
  if (a.kind === "remote_tool" && a.tool) return t("Logiciel de prise en main à distance ({exe}).", { exe: a.tool });
  return a.detail;
}

async function loadAlerts(id) {
  const box = $("alerts");
  let data;
  try { data = await getJSON(`/api/devices/${id}/alerts`); } catch { return; }
  if (state.selected !== id) return;
  const open = data.alerts.filter((a) => !a.seen);
  box.replaceChildren(...open.map((a) => h("article", { class: `alert-card ${a.severity}` },
    h("div", { class: "alert-icon" }, icon("shield")),
    h("div", { class: "alert-body" },
      h("strong", {}, alertTitle(a)),
      h("p", {}, ALERT_HELP[a.kind] ? t(ALERT_HELP[a.kind]) : ""),
      alertDetail(a) ? h("p", { class: "t-secondary" }, alertDetail(a)) : null,
      h("span", { class: "t-secondary" }, fmtShort(a.created_at))),
    h("div", { class: "alert-actions" },
      a.kind === "remote_tool" && a.tool && isOwner(state.devices.find((x) => x.id === id))   // décision du propriétaire
        ? h("button", { class: "btn btn--plain", type: "button", onclick: () => ackAlert(a, true),
            title: t("Ne plus alerter pour ce logiciel sur cet appareil") }, t("C'est moi, je l'utilise"))
        : null,
      h("button", { class: "btn btn--tinted", type: "button", onclick: () => ackAlert(a, false) }, t("Vu"))))));
  box.classList.toggle("hidden", !open.length);
}

async function ackAlert(a, allow) {
  await api(`/api/alerts/${a.id}/seen`, { method: "POST", body: JSON.stringify({ allow_tool: allow }) }).catch(() => {});
  loadAlerts(a.device_id);
}

function alertToast(device, alert) {
  const node = h("button", { class: "toast danger", type: "button", role: "alert",
    onclick: () => { node.remove(); selectDevice(device.id); } },
    h("span", { class: "alert-icon" }, icon("shield")),
    h("div", {}, h("strong", {}, `${device.label} : ${alertTitle(alert)}`), h("span", {}, t("Cliquez pour voir l'alerte"))));
  document.body.append(node);
  setTimeout(() => node.remove(), 15000);
}

function onAlertEvent(msg) {
  $("ding").play().catch(() => {});
  alertToast(msg.device, msg.alert);
  if (canNotifyHere()) {
    const n = new Notification(`⚠️ ${msg.device.label}`, { body: alertTitle(msg.alert), icon: "/brand/logo/helpme-buoy.svg", tag: `alert-${msg.alert.id}`, requireInteraction: true });
    n.onclick = () => { window.focus(); selectDevice(msg.device.id); };
  }
  if (state.selected === msg.device.id) loadAlerts(msg.device.id);
}

// ------------------------------------------------------------------ réparations en un clic
let catalog = [];
let confirmRestart = null;

async function runAction(kind, params = {}, source = "manual") {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  try {
    const a = await getJSON(`/api/devices/${d.id}/actions`, { method: "POST", body: JSON.stringify({ kind, params, source }) });
    toastText(t("{action} : c'est lancé sur « {name} ».", { action: t(a.label), name: d.label }));
    if ($("repair-dialog").open) loadRepairHistory();
    return a;
  } catch (e) {
    const text = `${e.message}`;
    if ($("repair-dialog").open) { $("repair-error").textContent = text; $("repair-error").classList.remove("hidden"); }
    else toastText(text);
  }
}

function actionStateText(a) {
  if (a.state === "running") return t("En cours…");
  const result = a.result ? t(a.result, a.result_vars || undefined) : "";
  if (a.state === "done") return result || t("Réussi");
  return result ? t("Échec : {reason}", { reason: result }) : t("Échec");
}

async function loadRepairHistory() {
  const list = await getJSON(`/api/devices/${state.selected}/actions`).catch(() => []);
  $("repair-history").replaceChildren(...(list.length ? list.slice(0, 6).map((a) =>
    h("div", { class: "list-row" },
      h("span", { class: "k" }, a.params?.app ? `${t(a.label)} (${a.params.app})` : t(a.label)),
      h("span", { class: `v state-${a.state}` }, `${actionStateText(a)} · ${fmtShort(a.created_at)}`)))
    : [h("p", { class: "list-empty" }, t("Aucune réparation pour l'instant."))]));
}

async function openRepair() {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d) return;
  if (!catalog.length) catalog = await getJSON("/api/actions/catalog").catch(() => []);
  fillTemplates($("repair-dialog"), { name: d.label });
  $("repair-intro").textContent = d.online
    ? t("Chaque réparation s'annonce sur l'écran de {name}. Rien d'autre que cette liste ne peut être lancé à distance.", { name: d.label })
    : t("L'ordinateur doit être allumé et connecté pour lancer une réparation.");
  $("repair-error").classList.add("hidden");
  $("repair-app").classList.add("hidden");
  confirmRestart = null;
  $("repair-list").replaceChildren(...catalog.map((c) => {
    const b = h("button", { class: "list-row repair-row", type: "button", role: "listitem", disabled: !d.online },
      h("span", { class: "repair-text" }, h("span", { class: "k" }, t(c.label)), h("span", { class: "v" }, t(c.when))));
    b.addEventListener("click", () => {
      if (c.kind === "close_app") return showAppPicker();
      if (c.kind === "restart_pc" && confirmRestart !== b) {
        confirmRestart = b;
        b.querySelector(".v").textContent = t("Cliquez encore pour confirmer : {name} redémarrera dans 2 minutes (annulable sur place).", { name: d.label });
        b.classList.add("confirm");
        return;
      }
      runAction(c.kind);
    });
    return b;
  }));
  $("repair-dialog").showModal();
  loadRepairHistory();
}

async function showAppPicker() {
  $("repair-app").classList.remove("hidden");
  const last = state.devices.find((x) => x.id === state.selected)?.last_snapshot;
  let names = [];
  if (last) {
    const s = await getJSON(`/api/snapshots/${last.id}`).catch(() => null);
    names = (s?.data?.processes || []).map((p) => p.name).filter((n) => /\.exe$/i.test(n));
  }
  $("repair-app-options").replaceChildren(...[...new Set(names)].map((n) => h("option", { value: n })));
  $("repair-app-name").focus();
}
$("repair-app-go").addEventListener("click", () => {
  const app = $("repair-app-name").value.trim();
  if (!app) return $("repair-app-name").focus();
  runAction("close_app", { app: /\.exe$/i.test(app) ? app : `${app}.exe` });
});
$("repair").addEventListener("click", openRepair);

function onActionResult(msg) {
  const a = msg.action;
  const d = state.devices.find((x) => x.id === a.device_id);
  toastText(`${d ? `${d.label} · ` : ""}${t(a.label)} : ${actionStateText(a)}`);
  if ($("repair-dialog").open && state.selected === a.device_id) loadRepairHistory();
}

// ------------------------------------------------------------------ pré-diagnostic par IA
const URGENCY = { low: "Pas urgent", medium: "À regarder bientôt", high: "Urgent" };

function renderDiagnosis(box, snapshotId, payload) {
  const d = payload?.diagnosis;
  if (!payload?.enabled && !d) { box.replaceChildren(); return; }
  if (!d) {           // rien n'est analysé tant que l'aidant ne le demande pas
    let what = t("L'IA regarde la capture et l'état de l'ordinateur, et propose une cause et des réparations."), closed = false;
    box.replaceChildren(h("section", { class: "diag" },
      h("div", { class: "diag-head" }, icon("sparkle"), h("strong", {}, t("Pré-diagnostic par IA"))),
      h("p", { class: "t-secondary" }, what),
      h("button", { class: "btn btn--tinted", type: "button", disabled: closed,
        onclick: (e) => { e.currentTarget.disabled = true; rerunDiagnosis(snapshotId); } }, icon("sparkle"), t("Analyser avec l'IA"))));
    return;
  }
  if (d.state === "pending") {
    box.replaceChildren(h("section", { class: "diag pending", "aria-busy": "true" },
      h("div", { class: "diag-head" }, icon("sparkle"), h("strong", {}, t("Analyse en cours…"))),
      h("p", { class: "t-secondary" }, t("Le pré-diagnostic arrive dans quelques secondes."))));
    return;
  }
  if (d.state === "failed") {
    box.replaceChildren(h("section", { class: "diag failed" },
      h("div", { class: "diag-head" }, icon("sparkle"), h("strong", {}, t("Pré-diagnostic indisponible"))),
      h("p", { class: "t-secondary" }, t(d.error || "L'analyse n'a pas abouti.")),
      h("button", { class: "btn btn--tinted", type: "button", onclick: () => rerunDiagnosis(snapshotId) }, t("Relancer l'analyse"))));
    return;
  }
  const online = state.devices.find((x) => x.id === state.selected)?.online;
  box.replaceChildren(h("section", { class: `diag${d.scam_suspected ? " scam" : ""}` },
    h("div", { class: "diag-head" }, icon("sparkle"), h("strong", {}, t("Pré-diagnostic")),
      h("span", { class: "pill ai" }, t("Généré par IA")),
      d.scam_suspected ? h("span", { class: "pill danger" }, t("Arnaque probable")) : null,
      d.urgency ? h("span", { class: `pill urgency-${d.urgency}` }, URGENCY[d.urgency] ? t(URGENCY[d.urgency]) : d.urgency) : null),
    h("p", { class: "diag-summary" }, d.summary),
    d.cause ? h("p", {}, h("span", { class: "t-secondary" }, `${t("Cause probable :")} `), d.cause) : null,
    d.steps?.length ? h("ol", { class: "diag-steps" }, d.steps.map((s) => h("li", {}, s))) : null,
    d.actions?.length ? h("div", { class: "diag-actions" }, d.actions.map((a) =>
      h("button", { class: "btn btn--prominent", type: "button", disabled: !online,
        title: online ? "" : t("L'ordinateur doit être connecté"),
        onclick: (e) => { e.currentTarget.disabled = true; runAction(a.kind, a.app ? { app: a.app } : {}, "diagnosis"); } },
        icon("wrench"), a.app ? `${t(a.label)} (${a.app})` : t(a.label)))) : null,
    h("p", { class: "diag-note t-secondary" }, d.model
      ? t("Rédigé automatiquement par une intelligence artificielle ({model}) : elle peut se tromper. Vérifiez avant d'agir.", { model: d.model })
      : t("Rédigé automatiquement par une intelligence artificielle : elle peut se tromper. Vérifiez avant d'agir."))));
}

async function loadDiagnosis(snapshotId) {
  const box = $("diag");
  if (!box) return;
  const payload = await getJSON(`/api/snapshots/${snapshotId}/diagnosis`).catch(() => null);
  if (state.snapshot === snapshotId) renderDiagnosis(box, snapshotId, payload);
}

async function rerunDiagnosis(snapshotId) {
  await api(`/api/snapshots/${snapshotId}/diagnosis`, { method: "POST" }).catch((e) => toastText(e.message));
  loadDiagnosis(snapshotId);
}

function onDiagnosisReady(msg) {
  if (state.snapshot === msg.snapshot_id && $("diag")) renderDiagnosis($("diag"), msg.snapshot_id, { enabled: true, diagnosis: msg.diagnosis });
}

// ------------------------------------------------------------------ administration (réservée à l'administrateur)
const adm = { saved: null, provider: "claude" };

function admForm() {
  return {
    enabled: $("adm-enabled").checked, provider: adm.provider,
    model_first: $("adm-model-first").value.trim(), model_complex: $("adm-model-complex").value.trim(),
    model_expert: $("adm-model-expert").value.trim(), local_url: $("adm-local-url").value.trim(),
    local_model: $("adm-local-model").value.trim(),
  };
}

function admRefresh() {
  const f = admForm();
  $("adm-claude").setAttribute("aria-checked", String(adm.provider === "claude"));
  $("adm-local").setAttribute("aria-checked", String(adm.provider === "local"));
  $("adm-claude-group").classList.toggle("hidden", adm.provider !== "claude");
  $("adm-local-group").classList.toggle("hidden", adm.provider !== "local");
  $("adm-privacy").textContent = !f.enabled
    ? t("Désactivé : aucune capture n'est analysée.")
    : adm.provider === "claude"
      ? t("Les captures d'écran et l'état de la machine sont envoyés à Anthropic pour l'analyse. À mentionner dans votre politique de confidentialité.")
      : t("Les captures d'écran restent sur votre serveur d'IA : rien ne part chez un tiers.");
  $("adm-save").disabled = JSON.stringify(f) === JSON.stringify(adm.saved);
}

function admStatus(text, kind = "") {
  $("adm-status").textContent = text;
  $("adm-status").className = `admin-status ${kind}`;
}

async function openAdmin(tab = "overview") {
  closeAdmin();
  state.admin = true;
  state.selected = state.snapshot = null;
  setView("device");
  hideDeviceViews();
  $("admin-view").classList.remove("hidden");
  renderDevices();
  await showAdminTab(tab);      // admin.js : vue d'ensemble, comptes, réglages
}

async function loadAdminSettings() {
  admStatus("");
  $("adm-limits-status").textContent = "";
  let s;
  try { s = await getJSON("/api/admin/settings"); } catch (e) { return admStatus(e.message, "error"); }
  const d = s.diagnosis;
  adm.saved = { enabled: d.enabled, provider: d.provider, model_first: d.model_first, model_complex: d.model_complex, model_expert: d.model_expert,
    local_url: d.local_url, local_model: d.local_model };
  adm.provider = d.provider;
  $("adm-enabled").checked = d.enabled;
  $("adm-model-first").value = d.model_first;
  $("adm-model-complex").value = d.model_complex;
  $("adm-model-expert").value = d.model_expert;
  $("adm-local-url").value = d.local_url;
  $("adm-local-model").value = d.local_model;
  $("adm-creds").textContent = t(s.anthropic_credentials || "Aucune détectée sur le serveur");
  $("adm-creds").classList.toggle("state-failed", !s.anthropic_credentials);
  adm.limits = s.ai_limits;
  $("adm-quota").value = s.ai_limits.monthly_quota;
  $("adm-budget").value = s.ai_limits.daily_budget_usd;
  $("adm-limits-save").disabled = true;
  renderCosts(s);
  adm.relay = s.relay.limits;
  $("adm-relay-kind").textContent = s.relay.kind === "cloudflare" ? "Cloudflare" : s.relay.kind === "coturn" ? "coturn" : t("Aucun");
  $("adm-relay-session").value = adm.relay.session_minutes;
  $("adm-relay-month").value = adm.relay.monthly_hours;
  $("adm-relay-gb").value = adm.relay.alert_gb;
  $("adm-relay-save").disabled = true;
  $("adm-relay-status").textContent = "";
  const LEGAL_FIELDS = {
    legal_operator: t("Nom ou raison sociale"), legal_address: t("Adresse"), legal_email: t("E-mail de contact"),
    legal_publisher: t("Directeur de la publication"), legal_host: t("Hébergeur"),
  };
  $("adm-legal").replaceChildren(...(s.legal_missing?.length
    ? s.legal_missing.map((k) => row(LEGAL_FIELDS[k] || k, h("span", { class: "state-failed" }, t("À renseigner"))))
    : [row(t("Pages légales"), t("Complètes"))]));
  admRefresh();
}

function closeAdmin() {
  state.admin = state.account = false;
  $("admin-view").classList.add("hidden");
  $("account-view").classList.add("hidden");
}

$("admin-open").addEventListener("click", () => openAdmin());
$("adm-claude").addEventListener("click", () => { adm.provider = "claude"; admRefresh(); });
$("adm-local").addEventListener("click", () => { adm.provider = "local"; admRefresh(); });
for (const id of ["adm-enabled", "adm-model-first", "adm-model-complex", "adm-model-expert", "adm-local-url", "adm-local-model"]) $(id).addEventListener("input", admRefresh);

$("adm-test").addEventListener("click", async () => {
  admStatus(t("Test en cours…"));
  $("adm-test").disabled = true;
  try {
    const r = await getJSON("/api/admin/diagnosis/test", { method: "POST", body: JSON.stringify(admForm()) });
    admStatus(r.template ? t(r.template, r.vars) : r.message, r.ok ? "ok" : "error");
  } catch (e) {
    admStatus(e.message, "error");
  } finally {
    $("adm-test").disabled = false;
  }
});

$("adm-save").addEventListener("click", async () => {
  try {
    adm.saved = await getJSON("/api/admin/settings/diagnosis", { method: "PUT", body: JSON.stringify(admForm()) });
    $("adm-local-url").value = adm.saved.local_url;
    admStatus(t("Réglages enregistrés."), "ok");
  } catch (e) {
    admStatus(e.message, "error");
  }
  admRefresh();
});

const fmtUsd = (n) => new Intl.NumberFormat(I18N.locale, { style: "currency", currency: "USD", maximumFractionDigits: n && n < 0.1 ? 4 : 2 }).format(n || 0);

function renderCosts(s) {
  const c = s.ai_costs;
  const rows = [
    row(t("Aujourd'hui"), s.ai_limits.daily_budget_usd
      ? t("{spent} sur {budget}", { spent: fmtUsd(c.today_usd), budget: fmtUsd(s.ai_limits.daily_budget_usd) })
      : fmtUsd(c.today_usd)),
    row(t("Ce mois-ci"), fmtUsd(c.month_usd)),
    row(t("Analyses ce mois-ci"), String(c.analyses_month)),
    row(t("Coût moyen d'une analyse"), c.analyses_month ? fmtUsd(c.avg_usd) : "—"),
  ];
  for (const d of c.top_devices) {
    rows.push(row(t("{device} ({owner})", { device: d.label, owner: d.owner }),
      tn(d.analyses, "{cost} · {n} analyse", "{cost} · {n} analyses", { cost: fmtUsd(d.cost_usd) })));
  }
  $("adm-costs").replaceChildren(...rows);
}

function limitsForm() {
  return { monthly_quota: Number($("adm-quota").value), daily_budget_usd: Number($("adm-budget").value) };
}
for (const id of ["adm-quota", "adm-budget"]) {
  $(id).addEventListener("input", () => {
    $("adm-limits-save").disabled = JSON.stringify(limitsForm()) === JSON.stringify(adm.limits);
  });
}
$("adm-limits-save").addEventListener("click", async () => {
  const st = $("adm-limits-status");
  try {
    adm.limits = await getJSON("/api/admin/settings/ai-limits", { method: "PUT", body: JSON.stringify(limitsForm()) });
    st.textContent = t("Réglages enregistrés.");
    st.className = "admin-status ok";
    $("adm-limits-save").disabled = true;
  } catch (e) {
    st.textContent = e.message;
    st.className = "admin-status error";
  }
});

const relayForm = () => ({ session_minutes: Number($("adm-relay-session").value), monthly_hours: Number($("adm-relay-month").value),
                           alert_gb: Number($("adm-relay-gb").value) });
for (const id of ["adm-relay-session", "adm-relay-month", "adm-relay-gb"]) {
  $(id).addEventListener("input", () => { $("adm-relay-save").disabled = JSON.stringify(relayForm()) === JSON.stringify(adm.relay); });
}
$("adm-relay-save").addEventListener("click", async () => {
  const st = $("adm-relay-status");
  try {
    adm.relay = await getJSON("/api/admin/settings/relay-limits", { method: "PUT", body: JSON.stringify(relayForm()) });
    st.textContent = t("Réglages enregistrés.");
    st.className = "admin-status ok";
    $("adm-relay-save").disabled = true;
  } catch (e) {
    st.textContent = e.message;
    st.className = "admin-status error";
  }
});

const fmtDay = (iso) => new Intl.DateTimeFormat(I18N.locale, { dateStyle: "long" }).format(new Date(iso));

// ------------------------------------------------------------------ mon compte : données personnelles et documents
function daysText(n) {
  return n > 0 ? tn(n, "{n} jour", "{n} jours") : t("sans limite");
}

async function openAccount() {
  closeAdmin();
  state.account = true;
  state.selected = state.snapshot = null;
  history.replaceState(null, "", "#/account");
  setView("device");
  hideDeviceViews();
  $("account-view").classList.remove("hidden");
  renderDevices();
  $("acc-name").textContent = state.me.name;
  $("acc-email").textContent = state.me.email;
  $("acc-password-label").textContent = state.me.has_password === false ? t("Créer un mot de passe") : t("Changer le mot de passe");
  renderPush();
  loadChannels(discordResult());
  const p = await getJSON("/api/me/privacy").catch(() => null);
  if (!p) return;
  const r = p.retention;
  $("acc-retention").textContent = t("Effacement automatique : demandes d'aide et captures après {snap}, messages après {msg}, alertes après {alerts}.",
    { snap: daysText(r.snapshots), msg: daysText(r.messages), alerts: daysText(r.alerts) });
  $("acc-terms").textContent = p.terms_accepted_at ? t("Conditions acceptées le {date}.", { date: fmtDay(p.terms_accepted_at) }) : "";
}

$("account-open").addEventListener("click", openAccount);

// ------------------------------------------------------------------ notifications sur l'appareil (page fermée comprise)
// problem : pourquoi ce navigateur n'a pas pu s'abonner ; tried : la personne vient de cliquer « Activer » ;
// elsewhere : déjà prévenue autrement (e-mail, Discord)
const push = { reg: null, sub: null, key: "", busy: false, problem: "", tried: false, elsewhere: false };
const PUSH_WAIT_MS = 20000;            // certains navigateurs ne répondent jamais quand leur service est bloqué
const pushSupported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const isApplePhone = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const pushPref = () => `hm_push_${state.me?.id || ""}`;             // "on", "off" ou "later", par compte
function pushChoice(value) {
  try { if (value) localStorage.setItem(pushPref(), value); return localStorage.getItem(pushPref()); } catch { return null; }
}
/** Sans abonnement, la page ouverte prévient elle-même ; avec, le service worker s'en charge. */
const canNotifyHere = () => !push.sub && "Notification" in window && Notification.permission === "granted";

const keyBytes = (b64) => Uint8Array.from(atob(b64.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const sameKey = (sub, bytes) => {
  const k = sub.options?.applicationServerKey;
  return !k || (k.byteLength === bytes.length && new Uint8Array(k).every((v, i) => v === bytes[i]));
};

/** Pourquoi ça bloque, et quoi faire : Brave coupe d'office le service de notification de Google. */
const pushBlocked = () => (navigator.brave
  ? t("Brave bloque les notifications. Dans brave://settings/privacy, autorisez les services Google pour la messagerie push, puis relancez Brave.")
  : t("Ce navigateur n'arrive pas à joindre son service de notification. Un VPN, un antivirus ou un bloqueur peut l'en empêcher."));

function pushSubscribe() {
  const late = new Promise((_, no) => setTimeout(() => no(new Error("service de notification muet")), PUSH_WAIT_MS));
  return Promise.race([subscribeHere(), late]);
}

async function subscribeHere() {
  const bytes = keyBytes(push.key);
  let sub = await push.reg.pushManager.getSubscription();
  if (sub && !sameKey(sub, bytes)) { await sub.unsubscribe(); sub = null; }      // clé du serveur changée
  sub = sub || await push.reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes });
  const { endpoint, keys } = sub.toJSON();
  await api("/api/push/subscribe", { method: "POST", body: JSON.stringify({ endpoint, keys, locale: I18N.lang }) });
  push.sub = sub;
  push.problem = "";
  if (!push.busy) renderPush();        // réponse arrivée après coup
}

/** Appelée par un clic : le navigateur n'accepte de poser la question qu'à ce moment-là. */
async function enablePush() {
  if (push.busy) return;
  push.busy = push.tried = true;
  push.problem = "";
  renderPush();
  try {
    if (await Notification.requestPermission() === "granted") {
      pushChoice("on");                // c'est demandé : l'encart ne revient plus aux visites suivantes
      await pushSubscribe();
    }
  } catch (e) {
    console.error(e);
    push.problem = pushBlocked();
  }
  push.busy = false;
  renderPush();
}

async function disablePush() {
  if (push.busy) return;
  push.busy = true;
  const sub = push.sub;
  let error = "";
  try {
    if (sub) {
      await api("/api/push/unsubscribe", { method: "POST", body: JSON.stringify({ endpoint: sub.endpoint }) });
      push.sub = null;
      await sub.unsubscribe().catch(() => {});
    }
    pushChoice("off");
  } catch (e) {
    error = e.message;
  }
  push.busy = false;
  renderPush(error);
}

function renderPush(message = "") {
  const needsHome = !pushSupported && isApplePhone && !installed;
  const denied = pushSupported && Notification.permission === "denied";
  const on = !!push.sub;
  $("push-switch").checked = on;
  $("push-switch").disabled = !push.reg || denied || push.busy;
  $("push-test").classList.toggle("hidden", !on);
  $("push-note").textContent = message || (
    needsHome ? t("Sur iPhone et iPad : touchez Partager, puis « Sur l'écran d'accueil ». Ouvrez Help Me depuis cette icône et activez les notifications ici.")
    : !pushSupported ? t("Ce navigateur ne permet pas les notifications page fermée.")
    : denied ? t("Les notifications sont bloquées pour ce site : autorisez-les dans les réglages du navigateur, puis rechargez la page.")
    : push.problem && !on ? push.problem
    : on ? t("Vous êtes prévenu ici des demandes d'aide, des messages et des alertes, même page fermée. À activer sur chacun de vos appareils.")
    : t("Demandes d'aide, messages et alertes, même page fermée. À activer sur chacun de vos appareils."));
  // Proposé une seule fois, à qui n'est prévenu d'aucune façon. Un clic sur « Activer » le fait disparaître, sauf si le
  // navigateur bloque : il dit alors pourquoi, et disparaît à la fermeture.
  const failed = push.tried && !!push.problem;
  const asked = pushSupported && Notification.permission === "granted";
  const offer = !on && !denied && (failed || (!asked && !pushChoice() && !push.elsewhere && (needsHome || !!push.reg)));
  $("push-card").classList.toggle("hidden", !offer);
  $("push-enable").classList.toggle("hidden", needsHome);
  $("push-enable").disabled = push.busy;
  $("push-enable").textContent = failed ? t("Réessayer") : t("Activer");
  $("push-later").textContent = failed ? t("Fermer") : t("Plus tard");
  $("push-card-text").textContent = failed ? push.problem : needsHome
    ? t("Touchez Partager, puis « Sur l'écran d'accueil ». Ouvrez Help Me depuis cette icône pour activer les notifications.")
    : t("Une notification sur cet appareil dès qu'un proche demande de l'aide.");
}

async function initPush() {
  if (!pushChoice()) {
    push.elsewhere = !!(await getJSON("/api/notifications").catch(() => null))?.channels.some((c) => !c.problem);
  }
  if (pushSupported) {
    try {
      push.key = (await getJSON("/api/push/key")).public_key;
      await navigator.serviceWorker.register("/sw.js");
      push.reg = await navigator.serviceWorker.ready;
      renderPush();                   // l'interrupteur n'attend pas la réponse du navigateur
      // déjà autorisé sur cet appareil : on (re)confirme l'abonnement à chaque visite, sauf refus explicite
      if (Notification.permission === "granted" && pushChoice() !== "off") {
        await pushSubscribe();
        pushChoice("on");
      }
    } catch (e) {
      console.warn("notifications", e);
      if (Notification.permission === "granted") push.problem = pushBlocked();
    }
  }
  renderPush();
}

$("push-enable").addEventListener("click", enablePush);
$("push-later").addEventListener("click", () => {
  if (!push.problem) pushChoice("later");
  push.tried = false;
  renderPush();
});
$("push-switch").addEventListener("change", (e) => (e.target.checked ? enablePush() : disablePush()));
$("push-test").addEventListener("click", async () => {
  const btn = $("push-test");
  btn.disabled = true;
  try {
    await api("/api/push/test", { method: "POST", body: JSON.stringify({ endpoint: push.sub.endpoint }) });
    renderPush(t("Essai envoyé : il arrive dans quelques secondes. Rien ne s'affiche ? Vérifiez le mode Ne pas déranger de l'appareil."));
  } catch (e) {
    renderPush(e.message);
  } finally {
    btn.disabled = false;
  }
});
navigator.serviceWorker?.addEventListener("message", (e) => {
  if (e.data?.type === "open") openFromHash(String(e.data.hash || ""));
});

// ------------------------------------------------------------------ autres notifications : e-mail, Discord
const channels = { list: [], open: null, busy: false };
const channelKind = (c) => c.kind === "email" ? t("E-mail") : c.kind === "discord_dm" ? t("Message privé Discord") : t("Salon Discord");
function channelSummary(c) {
  if (c.problem) return t("À relier à nouveau");
  if (c.events.length === 3) return t("Tout");
  const names = { help: t("Demandes d'aide"), message: t("Messages"), alert: t("Alertes de sécurité") };
  return c.events.map((e) => names[e]).join(", ");
}

async function loadChannels(note = "") {
  const r = await getJSON("/api/notifications").catch(() => null);
  $("channels").classList.toggle("hidden", !r);
  if (!r) return;
  channels.list = r.channels;
  push.elsewhere = r.channels.some((c) => !c.problem);
  if (push.elsewhere) $("push-card").classList.add("hidden");
  $("channel-list").replaceChildren(...r.channels.map((c) => h("button", { class: "list-row row-link", type: "button", onclick: () => openChannel(c) },
    h("span", { class: "k" }, c.label ? `${channelKind(c)} · ${c.label}` : channelKind(c)),
    h("span", { class: c.problem ? "v v--bad" : "v" }, channelSummary(c)))));
  $("channel-list").classList.toggle("hidden", !r.channels.length);
  $("channels-note").textContent = note || (r.channels.some((c) => c.problem)
    ? t("Discord n'accepte plus nos messages à cet endroit : retirez-le, puis ajoutez-le à nouveau.")
    : r.channels.length ? "" : t("Par e-mail ou sur Discord, en plus de vos appareils."));
  $("channel-email").classList.toggle("hidden", !r.email || r.channels.some((c) => c.kind === "email"));
  $("channel-email-to").textContent = state.me.email;
  $("channel-discord").classList.toggle("hidden", !r.discord.connect);
  $("channel-dm").classList.toggle("hidden", !r.discord.dm || r.channels.some((c) => c.kind === "discord_dm" && !c.problem));
  $("channel-kinds").classList.toggle("hidden", ![...$("channel-kinds").children].some((el) => !el.classList.contains("hidden")));
  $("channel-webhook").classList.toggle("hidden", r.discord.connect);
  $("channel-url-go").classList.toggle("hidden", r.discord.connect);
}

function channelError(message = "") {
  $("channel-add-error").textContent = message;
  $("channel-add-error").classList.toggle("hidden", !message);
}
$("channel-add").addEventListener("click", () => {
  channelError();
  $("channel-url").value = "";
  $("channel-add-dialog").showModal();
});

async function addChannel(path, body) {
  if (channels.busy) return;
  channels.busy = true;
  channelError();
  try {
    const c = await getJSON(path, { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) });
    $("channel-add-dialog").close();
    await loadChannels();
    openChannel(c);
  } catch (e) {
    channelError(e.message);
  } finally {
    channels.busy = false;
  }
}
$("channel-email").addEventListener("click", () => addChannel("/api/notifications/email"));
$("channel-url-go").addEventListener("click", () => addChannel("/api/notifications/discord", { url: $("channel-url").value.trim() }));
$("channel-url").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); $("channel-url-go").click(); }      // sinon Entrée ferme la fenêtre
});

function openChannel(c) {
  channels.open = c;
  $("channel-title").textContent = channelKind(c);
  $("channel-text").textContent = c.kind === "email" ? t("À {email}. Plusieurs messages d'affilée ne donnent qu'un e-mail.", { email: state.me.email })
    : c.kind === "discord_dm" ? t("Help Me vous écrit en privé sur Discord.")
    : t("Les membres de ce salon voient ces notifications.");
  $("channel-name-row").classList.toggle("hidden", c.kind === "email");
  $("channel-name").value = c.label;
  for (const e of ["help", "message", "alert"]) $(`channel-${e}`).checked = c.events.includes(e);
  $("channel-away").checked = c.only_away;
  $("channel-status").textContent = c.problem ? t("Discord n'accepte plus nos messages à cet endroit : retirez-le, puis ajoutez-le à nouveau.") : "";
  $("channel-dialog").showModal();
}

$("channel-form").addEventListener("submit", async (e) => {
  if (e.submitter?.value === "cancel") return;
  e.preventDefault();
  const events = ["help", "message", "alert"].filter((k) => $(`channel-${k}`).checked);
  try {
    await api(`/api/notifications/${channels.open.id}`, { method: "PATCH",
      body: JSON.stringify({ events, only_away: $("channel-away").checked, label: $("channel-name").value }) });
    $("channel-dialog").close();
    await loadChannels();
  } catch (err) {
    $("channel-status").textContent = err.message;
  }
});
$("channel-test").addEventListener("click", async () => {
  const btn = $("channel-test");
  btn.disabled = true;
  $("channel-status").textContent = t("Envoi…");
  try {
    await api(`/api/notifications/${channels.open.id}/test`, { method: "POST" });
    $("channel-status").textContent = channels.open.kind === "email"
      ? t("Essai envoyé. Rien n'arrive ? Regardez dans les courriers indésirables.") : t("Essai envoyé : regardez dans Discord.");
  } catch (err) {
    $("channel-status").textContent = err.message;
  } finally {
    btn.disabled = false;
  }
});
$("channel-remove").addEventListener("click", async () => {
  try {
    await api(`/api/notifications/${channels.open.id}`, { method: "DELETE" });
    $("channel-dialog").close();
    await loadChannels();
  } catch (err) {
    $("channel-status").textContent = err.message;
  }
});

/** Retour de Discord : /app?discord=ok#/account */
function discordResult() {
  const result = new URLSearchParams(location.search).get("discord");
  if (!result) return "";
  history.replaceState(null, "", location.pathname + location.hash);
  return result === "ok" ? t("C'est relié. Un essai vient d'arriver sur Discord.")
    : result === "cancelled" ? t("Rien n'a été relié.")
    : result === "refused" ? t("Discord n'autorise pas Help Me à vous écrire en privé. Choisissez plutôt un salon.")
    : result === "full" ? t("Vous avez atteint le nombre maximal de canaux.")
    : t("Discord n'a pas pu être relié. Réessayez.");
}

/** Notification touchée alors que la page est déjà ouverte : on va droit au sujet. */
async function openFromHash(hash) {
  if (hash === "#/account") return openAccount();
  const [, kind, id] = hash.match(/^#\/(snapshot|messages|device)\/([a-f0-9]+)$/) || [];
  if (!kind) return;
  if (kind === "snapshot") {
    const s = await getJSON(`/api/snapshots/${id}`).catch(() => null);
    if (s) await selectDevice(s.device_id, id);
  } else if (state.devices.some((d) => d.id === id)) {
    await selectDevice(id, null, kind === "messages" ? "messages" : undefined);
  }
}
// lien reçu par e-mail alors que le tableau de bord est déjà ouvert dans cet onglet (replaceState ne déclenche rien ici)
window.addEventListener("hashchange", () => { if (state.me) openFromHash(location.hash); });

// mot de passe : le changer ; un compte qui n'en a pas en crée un par e-mail
$("acc-password").addEventListener("click", async () => {
  if (state.me.has_password === false) {
    try {
      await getJSON("/api/auth/password/forgot", { method: "POST", body: JSON.stringify({ email: state.me.email }) });
      toastText(t("Nous vous avons envoyé un lien pour créer votre mot de passe."));
    } catch (err) { toastText(err.message); }
    return;
  }
  $("password-form").reset();
  $("password-error").textContent = "";
  $("password-dialog").showModal();
  $("pw-current").focus();
});
$("password-cancel").addEventListener("click", () => $("password-dialog").close());
$("password-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("password-error").textContent = "";
  $("password-go").disabled = true;
  try {
    await getJSON("/api/me/password", { method: "PUT", body: JSON.stringify({ current: $("pw-current").value, new: $("pw-new").value }) });
    $("password-dialog").close();
    toastText(t("Mot de passe changé. Les autres appareils ont été déconnectés."));
  } catch (err) { $("password-error").textContent = err.message; }
  $("password-go").disabled = false;
});
$("acc-delete").addEventListener("click", () => {
  // compte sans mot de passe : on fait saisir l'adresse e-mail
  const noPassword = state.me && state.me.has_password === false;
  $("delete-label").textContent = noPassword ? t("Votre adresse e-mail") : t("Mot de passe");
  setPasswordField($("delete-password"), !noPassword);
  $("delete-password").autocomplete = noPassword ? "off" : "current-password";
  $("delete-password").value = "";
  $("delete-error").textContent = "";
  $("delete-dialog").showModal();
});
$("delete-cancel").addEventListener("click", () => $("delete-dialog").close());

/* Maintenir pour confirmer : il faut garder le bouton enfoncé HOLD_MS (souris, doigt, Espace ou Entrée).
   Relâcher avant la fin annule ; la jauge revient en arrière. Valider le formulaire avec Entrée ne supprime rien. */
const HOLD_MS = 2000;
function holdToConfirm(btn, onConfirm, canStart) {
  const fill = btn.querySelector(".hold__fill");
  let t0 = 0, raf = 0, ratio = 0, holding = false;
  const paint = () => { fill.style.transform = `scaleX(${ratio})`; };
  function frame(now) {
    ratio = Math.min(1, (now - t0) / HOLD_MS);
    paint();
    if (ratio >= 1) { holding = false; btn.classList.remove("is-holding"); btn.classList.add("is-done"); onConfirm(); return; }
    raf = requestAnimationFrame(frame);
  }
  function start(e) {
    if (holding || btn.disabled || btn.classList.contains("is-done")) return;
    if (!canStart()) return;
    e.preventDefault();
    holding = true;
    btn.classList.add("is-holding");
    t0 = performance.now() - ratio * HOLD_MS;
    raf = requestAnimationFrame(frame);
  }
  function stop() {
    if (!holding) return;
    holding = false;
    cancelAnimationFrame(raf);
    btn.classList.remove("is-holding");
    const from = ratio, t1 = performance.now();
    const back = (now) => {                    // la jauge se vide doucement : on voit que rien n'a été fait
      if (holding) return;
      ratio = Math.max(0, from - (now - t1) / 300);
      paint();
      if (ratio > 0) requestAnimationFrame(back);
    };
    requestAnimationFrame(back);
  }
  btn.addEventListener("pointerdown", (e) => { if (e.button === 0) { btn.setPointerCapture(e.pointerId); start(e); } });
  btn.addEventListener("pointerup", stop);
  btn.addEventListener("pointercancel", stop);
  btn.addEventListener("lostpointercapture", stop);
  btn.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) start(e); });
  btn.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") stop(); });
  btn.addEventListener("blur", stop);
  btn.addEventListener("contextmenu", (e) => e.preventDefault());
  return { reset() { ratio = 0; paint(); btn.classList.remove("is-done", "is-holding"); } };
}

const deleteHold = holdToConfirm($("delete-go"), async () => {
  $("delete-go").disabled = true;
  try {
    const v = $("delete-password").value;
    const body = state.me && state.me.has_password === false ? { email: v } : { password: v };
    await getJSON("/api/me", { method: "DELETE", body: JSON.stringify(body) });
    location.href = "/login";
  } catch (err) {
    $("delete-error").textContent = err.message;
    $("delete-go").disabled = false;
    deleteHold.reset();
  }
}, () => {
  if ($("delete-password").value) { $("delete-error").textContent = ""; return true; }
  $("delete-error").textContent = state.me && state.me.has_password === false
    ? t("Saisissez votre adresse e-mail.") : t("Saisissez votre mot de passe.");
  $("delete-password").focus();
  return false;
});
$("delete-form").addEventListener("submit", (e) => {
  e.preventDefault();             // Entrée dans le champ : rappeler le geste, ne rien supprimer
  $("delete-error").textContent = t("Maintenez le bouton enfoncé deux secondes pour confirmer. Relâchez pour annuler.");
});
$("delete-dialog").addEventListener("close", () => deleteHold.reset());

// interrupteurs : petit écrasement quand ils changent d'état
document.addEventListener("change", (e) => {
  const sw = e.target.closest?.(".switch");
  if (!sw || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  sw.classList.remove("is-squashing");
  void sw.offsetWidth;
  sw.classList.add("is-squashing");
});
document.addEventListener("animationend", (e) => { if (e.target.classList?.contains("is-squashing")) e.target.classList.remove("is-squashing"); });

// conditions à accepter avant d'utiliser le service (première fois, ou nouvelle version)
function requireTerms() {
  return new Promise((resolve) => {
    const dlg = $("terms-dialog");
    const sync = () => { $("terms-go").disabled = !($("terms-check").checked && $("terms-consent").checked); };
    $("terms-check").addEventListener("change", sync);
    $("terms-consent").addEventListener("change", sync);
    dlg.addEventListener("cancel", (e) => e.preventDefault());      // pas de fermeture par Échap
    $("terms-logout").addEventListener("click", async () => {
      await api("/api/auth/logout", { method: "POST" }).catch(() => {});
      location.href = "/login";
    });
    $("terms-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("terms-go").disabled = true;
      try {
        state.me = await getJSON("/api/me/terms", { method: "POST", body: JSON.stringify({ version: state.me.legal_version }) });
        dlg.close();
        resolve();
      } catch (err) {
        toastText(err.message);
        sync();
      }
    });
    dlg.showModal();
  });
}

// ------------------------------------------------------------------ temps réel
function toast(device) {
  const node = h("button", { class: "toast", type: "button", role: "status", onclick: () => { node.remove(); selectDevice(device.id); } },
    h("img", { src: "/brand/logo/helpme-buoy.svg", alt: "" }),
    h("div", {}, h("strong", {}, t("{name} demande de l'aide", { name: device.label })), h("span", {}, t("Cliquez pour voir son écran"))));
  document.body.append(node);
  setTimeout(() => node.remove(), 8000);
}

let ws = null;
let wsDropped = false;
/** Le serveur n'écrit pas ailleurs à quelqu'un qui a déjà le tableau de bord sous les yeux. */
function tellVisible() {
  if (ws?.readyState === 1) ws.send(JSON.stringify({ type: "visible", value: !document.hidden }));
}
document.addEventListener("visibilitychange", tellVisible);
function connect() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/dashboard`);
  const ping = setInterval(() => ws.readyState === 1 && ws.send("ping"), 25000);
  // Après une coupure (redémarrage du serveur, wifi…), les événements envoyés pendant ce temps sont perdus,
  // par exemple « l'ordinateur est de nouveau en ligne » : on relit l'état des appareils.
  ws.onopen = () => {
    if (wsDropped) loadDevices().catch(() => {});
    wsDropped = false;
    tellVisible();
  };
  ws.onmessage = async (ev) => {
    const msg = JSON.parse(ev.data);
    if (typeof msg.type === "string" && msg.type.startsWith("control.")) return onControl(msg);
    if (msg.type === "message.read") return onMessageRead(msg);
    if (msg.type === "action.result") return onActionResult(msg);
    if (msg.type === "diagnosis.ready") return onDiagnosisReady(msg);
    if (msg.type === "device.removed") {
      state.devices = state.devices.filter((d) => d.id !== msg.device_id);
      if (state.selected === msg.device_id) closeDevice(); else renderDevices();
      return;
    }
    if (msg.device) {
      const i = state.devices.findIndex((d) => d.id === msg.device.id);
      if (i >= 0) state.devices[i] = msg.device; else state.devices.push(msg.device);
      renderDevices();
      updateMessagesBadge();
    }
    if (msg.type === "message.new") return onMessageEvent(msg);
    if (msg.type === "alert.new") return onAlertEvent(msg);
    if (msg.type === "snapshot.new") {
      $("ding").play().catch(() => {});
      toast(msg.device);
      if (canNotifyHere() && document.hidden) {
        const n = new Notification("Help Me", { body: t("{name} demande de l'aide", { name: msg.device.label }), icon: "/brand/logo/helpme-buoy.svg" });
        n.onclick = () => { window.focus(); selectDevice(msg.device.id); };
      }
      if (state.selected === msg.device.id) selectDevice(msg.device.id, msg.snapshot?.id);
    }
  };
  ws.onclose = () => {
    clearInterval(ping);
    wsDropped = true;
    if (rc.session) {                       // le serveur a mis fin à la session : on ferme proprement ici aussi
      teardown();
      rc.session = null;
      remoteStatus(t("Session terminée"));
      stageMessage(t("La connexion au serveur a été perdue."), { closable: true });
      $("remote-end").textContent = t("Fermer");
    }
    setTimeout(connect, 3000);
  };
}

// ------------------------------------------------------------------ prise de contrôle (WebRTC)
// L'agent propose (écran + micro), le dashboard répond (micro de l'aidant) ; souris/clavier par canal de données.
// Le serveur ne relaie que la signalisation, après l'accord de la personne aidée.
const rc = { session: null, device: null, pc: null, dc: null, mic: null, iceServers: [], pending: [], live: false, ready: null };

const END_TEXT = {
  declined: "{name} a refusé la prise de contrôle.",
  timeout: "{name} n'a pas répondu à temps.",
  stopped: "{name} a arrêté la session.",
  closed: "{name} a fermé la session.",
  helped: "{name} a arrêté la session.",
  device_gone: "L'ordinateur s'est déconnecté.",
  offline: "L'ordinateur n'est pas connecté.",
  network: "La connexion a été interrompue.",
  screen: "Le partage d'écran s'est arrêté.",
  error: "Le partage d'écran n'a pas pu démarrer sur l'ordinateur.",
  relay_limit: "La connexion passait par notre relais, limité dans le temps. Vous pouvez redemander la main.",
  relay_blocked: "L'accès au relais de connexion est suspendu pour votre compte. Réessayez en Wi-Fi, ou écrivez au support.",
};
// Pas de chemin direct, et le relais est refusé à ce compte.
const RELAY_REFUSED = {
  month: "Votre réseau ou le sien bloque la connexion directe, et votre temps de relais du mois est épuisé. Réessayez en Wi-Fi.",
  blocked: END_TEXT.relay_blocked,
};
const ERROR_TEXT = {
  offline: "L'ordinateur n'est pas connecté. Il doit être allumé et relié à internet.",
  busy: "Une prise de contrôle est déjà en cours sur cet ordinateur.",
  not_found: "Cet appareil n'existe plus.",
};

function stageMessage(text, { waiting = false, closable = false } = {}) {
  $("stage-msg").classList.toggle("hidden", !text);
  $("stage-msg").classList.toggle("waiting", waiting);
  $("stage-text").textContent = text || "";
  $("remote-close").classList.toggle("hidden", !closable);
}
let statusTimer = 0;
function remoteStatus(text) {
  clearTimeout(statusTimer);
  statusTimer = 0;
  rc.status = $("remote-status").textContent = text;
}
function flashStatus(text) {                               // message bref, puis retour à l'état de la session
  clearTimeout(statusTimer);
  $("remote-status").textContent = text;
  statusTimer = setTimeout(() => remoteStatus(rc.status || ""), 5000);
}
function showRemoteControls(on) { for (const el of document.querySelectorAll(".remote-only")) el.classList.toggle("hidden", !on); }

function startControl() {
  const d = state.devices.find((x) => x.id === state.selected);
  if (!d || !d.online) return;
  if (!ws || ws.readyState !== WebSocket.OPEN) return toastText(t("Connexion au serveur perdue. Réessayez dans un instant."));
  Object.assign(rc, { session: null, device: d, pc: null, dc: null, mic: null, pending: [], live: false, ready: null,
                      caps: null, remoteText: null, remoteNewer: false, left: false, localSeen: null, gestureAt: 0 });
  $("remote-title").textContent = d.label;
  remoteStatus(t("Demande envoyée"));
  showRemoteControls(false);
  $("stage").classList.remove("live");
  $("remote-video").srcObject = null;
  stageMessage(t("En attente de l'accord… Une fenêtre s'est ouverte sur l'écran de « {name} » : la personne doit cliquer sur « Oui, je veux bien ».", { name: d.label }), { waiting: true });
  $("remote-end").textContent = t("Annuler");
  $("remote").classList.remove("hidden");
  $("remote-end").focus();
  ws.send(JSON.stringify({ type: "control.request", device_id: d.id }));
}

async function onControl(msg) {
  if (msg.type === "control.error") {
    if (!$("remote").classList.contains("hidden")) {
      remoteStatus(t("Impossible de démarrer"));
      stageMessage(t(ERROR_TEXT[msg.reason] || "La prise de contrôle n'a pas pu démarrer."), { closable: true });
      $("remote-end").textContent = t("Fermer");
    }
    return;
  }
  if (msg.type === "control.pending") { rc.session = msg.session; return; }
  if (msg.session !== rc.session) return;

  if (msg.type === "control.answer" && msg.accepted) {
    rc.iceServers = msg.ice_servers || [];
    Object.assign(rc, { relay: msg.relay, relayMinutes: msg.relay_minutes || 0, path: null });
    remoteStatus(t("Accord donné · connexion…"));
    stageMessage(t("Connexion à l'écran…"), { waiting: true });
    $("remote-end").textContent = t("Terminer");
    rc.ready = preparePeer(msg.session);
    await rc.ready;
  } else if (msg.type === "control.signal") {
    await onSignal(msg.data, msg.session);
  } else if (msg.type === "control.relay") {
    remoteStatus(tn(msg.minutes, "Connexion par le relais : fin dans {n} minute. Vous pourrez redemander la main.",
      "Connexion par le relais : fin dans {n} minutes. Vous pourrez redemander la main."));
  } else if (msg.type === "control.ended") {
    const name = rc.device?.label || t("La personne");
    teardown();
    rc.session = null;
    remoteStatus(t("Session terminée"));
    stageMessage(t(END_TEXT[msg.reason] || "La session est terminée.", { name }), { closable: true });
    $("remote-end").textContent = t("Fermer");
  }
}

async function preparePeer(session) {
  const mic = await (async () => navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  }))().catch(() => null);
  if (session !== rc.session) return mic?.getTracks().forEach((t) => t.stop());   // terminée pendant la question du micro
  rc.mic = mic;
  const pc = rc.pc = new RTCPeerConnection({ iceServers: rc.iceServers });
  rc.kinds = new Set();
  rc.giveUp = setTimeout(() => { if (rc.pc === pc && !rc.live) networkFailed(); }, 40000);
  pc.onicecandidate = (e) => {
    if (!e.candidate) return;
    rc.kinds.add(/ typ (\w+)/.exec(e.candidate.candidate)?.[1] || "?");
    sendControl("control.signal", { data: { candidate: e.candidate.toJSON() } });
  };
  pc.ontrack = (e) => {
    const stream = e.streams[0] || new MediaStream([e.track]);
    if (e.track.kind === "video") $("remote-video").srcObject = stream;
    else $("remote-audio").srcObject = stream;
    resumeMedia();
  };
  pc.ondatachannel = (e) => {
    rc.dc = e.channel;
    rc.dc.onmessage = (m) => { try { onAgentMessage(JSON.parse(m.data)); } catch { /* ignoré */ } };
  };
  pc.onconnectionstatechange = () => {
    if (pc.connectionState === "connected" && !rc.live) {
      rc.live = true;
      clearTimeout(rc.giveUp);
      $("snd-start").play().catch(() => {});
      remoteStatus(rc.mic ? t("Vous avez la main · micro ouvert") : t("Vous avez la main · micro indisponible"));
      stageMessage("");
      showRemoteControls(true);
      $("remote-mic").classList.toggle("hidden", !rc.mic);
      $("stage").classList.add("live");
      $("stage").focus();
      touchStart();
      resumeMedia();
      reportPath();
      rc.pathTimer = setInterval(reportPath, PATH_EVERY_MS);
    } else if (pc.connectionState === "failed") {
      networkFailed();
    }
  };
}

/** Dit au serveur si la connexion est directe ou passe par le relais, et combien d'octets y sont passés depuis la dernière
    fois. Le relais est payant et limité dans le temps, pas la connexion directe. */
const PATH_EVERY_MS = 20000;
async function reportPath() {
  const pc = rc.pc;
  if (!pc || !rc.live || !rc.iceServers.some((s) => s.credential)) return;
  const stats = await pc.getStats().catch(() => null);
  if (!stats || pc !== rc.pc) return;
  const all = [...stats.values()];
  const chosen = all.find((s) => s.type === "transport" && s.selectedCandidatePairId)?.selectedCandidatePairId;
  const pair = chosen ? stats.get(chosen)
    : all.find((s) => s.type === "candidate-pair" && (s.selected || (s.nominated && s.state === "succeeded")));
  if (!pair) return;
  const relay = [pair.localCandidateId, pair.remoteCandidateId].some((id) => stats.get(id)?.candidateType === "relay");
  const total = (pair.bytesSent || 0) + (pair.bytesReceived || 0);
  const seen = rc.path?.seen || {};           // déjà compté, par chemin : la connexion peut en changer et y revenir
  if (relay && !rc.path?.relay && rc.relayMinutes) {
    flashStatus(tn(rc.relayMinutes, "Connexion par le relais : {n} minute au plus.", "Connexion par le relais : {n} minutes au plus."));
  }
  sendControl("control.path", { relay, bytes: relay ? Math.max(0, total - (seen[pair.id] || 0)) : 0 });
  rc.path = { relay, seen: { ...seen, [pair.id]: total } };
}

// Connexion impossible : on dit quoi faire, et le journal du serveur garde de quoi comprendre (jamais d'adresse IP).
function networkFailed() {
  const relay = rc.iceServers.some((s) => s.credential), wasLive = rc.live;
  const browser = /(iPhone|iPad|Android|Mac OS X|Windows|Linux)/.exec(navigator.userAgent)?.[1] || "?";
  const engine = /(Firefox|Edg|CriOS|Chrome|Safari)/.exec(navigator.userAgent)?.[1] || "?";
  endControl("network", `${browser} ${engine}, ${rc.pc?.iceConnectionState || "?"}, ${[...(rc.kinds || [])].join("/") || "aucun"}`);
  remoteStatus(t("Connexion impossible"));
  stageMessage(wasLive ? t("La connexion a été interrompue.")
    : RELAY_REFUSED[rc.relay] ? t(RELAY_REFUSED[rc.relay])
    : relay ? t("La connexion n'a pas pu s'établir. Vérifiez votre connexion à internet, puis réessayez.")
      : t("Votre réseau ou le sien bloque la connexion directe. C'est fréquent en 4G et en 5G : réessayez en Wi-Fi."), { closable: true });
  $("remote-end").textContent = t("Fermer");
}

// Safari et les téléphones en économie d'énergie refusent parfois de lire l'image ou le son sans un geste.
function resumeMedia() {
  const blocked = (e) => {
    if (e?.name !== "NotAllowedError" || !rc.live) return;
    stageMessage(t("Votre navigateur attend votre accord pour afficher l'écran."));
    $("remote-play").classList.remove("hidden");
  };
  if ($("remote-video").srcObject) $("remote-video").play()?.catch(blocked);
  if ($("remote-audio").srcObject) $("remote-audio").play()?.catch(() => {});    // réessayé au premier toucher
}

async function onSignal(d, session) {
  // L'offre de l'ordinateur arrive souvent avant la réponse à « Autoriser le micro ? » : elle attend, sinon elle est perdue.
  await rc.ready;
  const pc = rc.pc;
  if (!pc || !d || session !== rc.session) return;
  try {
    if (d.type === "offer") {
      await pc.setRemoteDescription({ type: "offer", sdp: d.sdp });
      const audio = pc.getTransceivers().find((t) => t.receiver.track.kind === "audio");
      if (audio && rc.mic) {
        await audio.sender.replaceTrack(rc.mic.getAudioTracks()[0]);
        audio.direction = "sendrecv";
      }
      const answer = await pc.createAnswer();
      await pc.setLocalDescription(answer);
      sendControl("control.signal", { data: { type: "answer", sdp: answer.sdp } });
      for (const c of rc.pending.splice(0)) await pc.addIceCandidate(c).catch(() => {});
    } else if (d.candidate) {
      if (pc.remoteDescription) await pc.addIceCandidate(d.candidate);
      else rc.pending.push(d.candidate);
    }
  } catch (e) {
    console.error(e);
  }
}

// ---------------------------------------------------- module administrateur (fenêtres UAC)
const frames = new Map();
function onAgentMessage(m) {
  const btn = $("remote-elevate");
  if (m.t === "hello") {
    rc.caps = m;
  } else if (m.t === "clip") {
    onRemoteClip(m);
  } else if (m.t === "paste-failed") {
    flashStatus(t("Le texte n'a pas pu être collé. Réessayez."));
  } else if (m.t === "elevation") {
    rc.elevation = m;
    btn.disabled = !!m.installing;
    btn.classList.toggle("hidden", !!m.available);
    if (m.installing) remoteStatus(t("Demandez-lui de cliquer « Oui » dans la fenêtre Windows qui vient de s'ouvrir."));
    else if (m.refused) remoteStatus(t("Activation annulée. Vous pourrez réessayer."));
    else if (m.available) remoteStatus(t("Vous avez la main · fenêtres administrateur incluses"));
  } else if (m.t === "secure") {
    rc.secure = !!m.on;
    $("secure-frame").classList.toggle("hidden", !rc.secure);
    $("stage").classList.toggle("secure", rc.secure);
    $("remote-status").classList.toggle("warn", rc.secure);
    remoteStatus(rc.secure ? t("Fenêtre administrateur affichée (image ralentie)") : t("Vous avez la main"));
    if (!rc.secure) frames.clear();
  } else if (m.t === "frame" && Number.isInteger(m.id) && m.n > 0 && m.n < 200) {
    const f = frames.get(m.id) || { parts: new Array(m.n), got: 0 };
    if (f.parts[m.i] === undefined) { f.parts[m.i] = String(m.d); f.got++; }
    frames.set(m.id, f);
    if (f.got === m.n) {
      $("secure-frame").src = "data:image/jpeg;base64," + f.parts.join("");
      for (const k of frames.keys()) if (k <= m.id) frames.delete(k);
    }
  }
}
$("remote-elevate").addEventListener("click", () => {
  sendInput({ t: "install-elevation" });
  $("remote-elevate").disabled = true;
});

function sendControl(type, extra = {}) {
  if (ws?.readyState === WebSocket.OPEN && rc.session) ws.send(JSON.stringify({ type, session: rc.session, ...extra }));
}

function teardown() {
  sendInput({ t: "release" });
  clearTimeout(rc.giveUp);
  clearInterval(rc.pathTimer);
  touchStop();
  $("remote-clip").classList.add("hidden");
  $("remote-play").classList.add("hidden");
  rc.mic?.getTracks().forEach((t) => t.stop());
  try { rc.pc?.close(); } catch { /* déjà fermé */ }
  if (rc.live) $("snd-end").play().catch(() => {});
  Object.assign(rc, { pc: null, dc: null, mic: null, live: false, clip: null, remoteText: null, localSeen: null });
  $("remote-video").srcObject = null;
  $("remote-audio").srcObject = null;
  $("secure-frame").classList.add("hidden");
  $("stage").classList.remove("secure");
  rc.secure = false;
  $("remote-elevate").classList.add("hidden");
  $("remote-elevate").disabled = false;
  $("remote-status").classList.remove("warn");
  frames.clear();
  $("stage").classList.remove("live");
  showRemoteControls(false);
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
}

function endControl(reason = "helper", detail = "") {
  if (rc.session) sendControl("control.end", { reason, detail });
  teardown();
  rc.session = null;
}

function closeRemote() {
  endControl();
  $("remote").classList.add("hidden");
  $("control").focus();
}

$("control").addEventListener("click", startControl);
$("remote-end").addEventListener("click", closeRemote);
$("remote-close").addEventListener("click", closeRemote);
$("remote-play").addEventListener("click", () => {
  $("remote-play").classList.add("hidden");
  stageMessage("");
  resumeMedia();
});
if (!document.fullscreenEnabled) $("remote-full").remove();   // iPhone : pas de plein écran pour une page
$("remote-mic").addEventListener("click", () => {
  const track = rc.mic?.getAudioTracks()[0];
  if (!track) return;
  track.enabled = !track.enabled;
  $("remote-mic").setAttribute("aria-pressed", String(track.enabled));
  $("remote-mic").querySelector("span").textContent = track.enabled ? t("Micro") : t("Micro coupé");
  remoteStatus(track.enabled ? t("Vous avez la main · micro ouvert") : t("Vous avez la main · micro coupé"));
});
$("remote-full")?.addEventListener("click", async () => {
  if (document.fullscreenElement) return document.exitFullscreen();
  await $("remote").requestFullscreen().catch(() => {});
  // En plein écran, Chromium peut aussi transmettre Échap, Alt+Tab, Windows…
  await navigator.keyboard?.lock?.().catch(() => {});
  $("stage").focus();
});

// ---------------------------------------------------- souris et clavier → ordinateur distant
const ctrlDown = new Set();                                // touches Ctrl enfoncées là-bas, d'après ce qui a été envoyé
function sendInput(ev) {
  if (rc.dc?.readyState !== "open") return ctrlDown.clear();
  if (ev.t === "release") ctrlDown.clear();
  else if (ev.t === "key" && ev.code.startsWith("Control")) ctrlDown[ev.down ? "add" : "delete"](ev.code);
  rc.dc.send(JSON.stringify(ev));
}
function videoPoint(e) {
  const v = $("remote-video");
  if (!v.videoWidth) return null;
  const r = v.getBoundingClientRect();
  const k = Math.min(r.width / v.videoWidth, r.height / v.videoHeight);
  const w = v.videoWidth * k, hgt = v.videoHeight * k;
  const x = (e.clientX - (r.left + (r.width - w) / 2)) / w;
  const y = (e.clientY - (r.top + (r.height - hgt) / 2)) / hgt;
  return x < 0 || y < 0 || x > 1 || y > 1 ? null : { x, y };
}
const BUTTON = { 0: 0, 1: 1, 2: 2 };
let movePending = null;
function sendMove(p) {
  if (!movePending) requestAnimationFrame(() => { sendInput({ t: "move", ...movePending }); movePending = null; });
  movePending = p;
}
const stage = $("stage");                                   // les doigts sont traités dans touch.js
stage.addEventListener("pointermove", (e) => {
  if (!rc.live || e.pointerType === "touch") return;
  const p = videoPoint(e);
  if (p) sendMove(p);
});
stage.addEventListener("pointerdown", (e) => {
  if (!rc.live || e.pointerType === "touch" || e.target.closest("button")) return;
  const p = videoPoint(e);
  if (!p || !(e.button in BUTTON)) return;
  e.preventDefault();
  stage.focus();
  stage.setPointerCapture(e.pointerId);
  sendInput({ t: "down", b: BUTTON[e.button], ...p });
});
stage.addEventListener("pointerup", (e) => {
  if (!rc.live || e.pointerType === "touch" || !(e.button in BUTTON) || e.target.closest("button")) return;
  const p = videoPoint(e) || movePending || { x: 0.5, y: 0.5 };
  noteGesture();
  sendInput({ t: "up", b: BUTTON[e.button], ...p });
});
stage.addEventListener("wheel", (e) => {
  if (!rc.live) return;
  e.preventDefault();
  const k = e.deltaMode === 1 ? 40 : e.deltaMode === 2 ? 400 : 1;
  sendInput({ t: "wheel", dx: e.deltaX * k, dy: e.deltaY * k });
}, { passive: false });
stage.addEventListener("contextmenu", (e) => { if (rc.live) e.preventDefault(); });
// Clavier Apple : ⌘ joue le rôle de Ctrl (⌘C, ⌘V…), sinon il ouvrirait le menu Démarrer.
const APPLE = /Mac|iPhone|iPad/.test(navigator.platform || "");
const keyName = (code) => (APPLE && code.startsWith("Meta") ? "ControlLeft" : code);
let pasteTimer = 0;
for (const type of ["keydown", "keyup"]) {
  stage.addEventListener(type, (e) => {
    if (!rc.live || !e.code || e.target !== stage) return;
    const down = type === "keydown", ctrl = e.ctrlKey || (APPLE && e.metaKey), letter = e.key.toLowerCase();
    if (down && ctrl && !e.altKey && letter === "v" && rc.caps?.paste && !rc.secure) {
      if (e.repeat) return e.preventDefault();
      // le navigateur donne le texte à coller par son événement « paste », sans rien demander ; s'il ne vient pas, Ctrl+V simple
      clearTimeout(pasteTimer);
      pasteTimer = setTimeout(() => { pasteTimer = 0; pressPaste(); }, 250);
      return;
    }
    e.preventDefault();
    if (down && ctrl && (letter === "c" || letter === "x")) noteGesture();
    if (down && e.key === "Enter") noteGesture();
    sendInput({ t: "key", code: keyName(e.code), down });
    // sur Mac, relâcher une touche pendant que ⌘ est tenue n'est jamais annoncé
    if (down && APPLE && e.metaKey && !e.code.startsWith("Meta")) sendInput({ t: "key", code: e.code, down: false });
  });
}
const leaveStage = () => { rc.left = true; sendInput({ t: "release" }); };
stage.addEventListener("blur", leaveStage);
window.addEventListener("blur", leaveStage);

// ---------------------------------------------------- copier-coller (texte seulement)
// Coller : le texte de l'aidant part vers l'ordinateur. Copier : l'ordinateur n'envoie que ce que l'aidant vient d'y
// copier (voir clipboard.rs) ; et cette page n'accepte un texte que juste après un geste de sa part.
const CLIP_MAX = 100000, CLIP_CHUNK = 10000;
let clipId = 0;
const sameText = (a, b) => typeof a === "string" && typeof b === "string" && a.replace(/\r\n/g, "\n") === b.replace(/\r\n/g, "\n");
function noteGesture() { rc.gestureAt = performance.now(); }

// Le navigateur donne parfois le texte après que l'aidant a relâché Ctrl (toujours, ou presque, au premier collage) :
// on se fie aux touches réellement enfoncées là-bas, sinon seul un « v » serait tapé.
function pressPaste() {                                     // colle ce que l'ordinateur a déjà dans son presse-papiers
  if (!ctrlDown.size) return sendInput({ t: "shortcut", k: "ctrl+v" });
  sendInput({ t: "key", code: "KeyV", down: true });
  sendInput({ t: "key", code: "KeyV", down: false });
}
function pasteText(text) {
  // L'ordinateur a plus récent (fichier, image ou texte mis en forme que l'aidant vient d'y copier) : on n'y touche pas.
  if (!text || sameText(text, rc.remoteText) || (rc.remoteNewer && (!rc.left || sameText(text, rc.localSeen)))) return pressPaste();
  if (text.length > CLIP_MAX) return flashStatus(t("Texte trop long : 100 000 caractères au maximum."));
  const id = ++clipId, n = Math.ceil(text.length / CLIP_CHUNK);
  for (let i = 0; i < n; i++) sendInput({ t: "paste", id, i, n, ctrl: ctrlDown.size > 0, d: text.slice(i * CLIP_CHUNK, (i + 1) * CLIP_CHUNK) });
  Object.assign(rc, { localSeen: text, remoteNewer: false, remoteText: null });
}
document.addEventListener("paste", (e) => {
  if (!rc.live || document.activeElement !== stage) return;
  e.preventDefault();
  if (!pasteTimer) return;
  clearTimeout(pasteTimer);
  pasteTimer = 0;
  pasteText(e.clipboardData?.getData("text/plain") || "");
});

async function onRemoteClip(m) {
  if (performance.now() - rc.gestureAt > 6000) return;
  Object.assign(rc, { left: false, remoteNewer: true });
  if (m.other) return void (m.long && flashStatus(t("Texte trop long : il est copié sur l'ordinateur, pas chez vous.")));
  if (typeof m.d !== "string" || !(m.n >= 1 && m.n <= CLIP_MAX / CLIP_CHUNK)) return;
  if (m.i === 0) rc.clip = { id: m.id, parts: [] };
  if (rc.clip?.id !== m.id || rc.clip.parts.length !== m.i) return;
  rc.clip.parts.push(m.d);
  if (rc.clip.parts.length < m.n) return;
  const text = rc.remoteText = rc.clip.parts.join("");
  rc.clip = null;
  try {
    await navigator.clipboard.writeText(text);
    clipKept();
  } catch {                                                 // Safari et Firefox veulent un clic ici
    $("remote-clip-text").textContent = text.trim().replace(/\s+/g, " ").slice(0, 80);
    $("remote-clip").classList.remove("hidden");
    remoteStatus(rc.status || "");
    rc.clipText = text;
  }
}
function clipKept() {
  rc.remoteNewer = false;
  $("remote-clip").classList.add("hidden");
  flashStatus(t("Texte copié : vous pouvez aussi le coller chez vous."));
}
$("remote-clip-keep").addEventListener("click", async () => {
  await navigator.clipboard.writeText(rc.clipText || "").then(clipKept, () => flashStatus(t("Votre navigateur a refusé la copie.")));
  stage.focus();
});
$("remote-clip-close").addEventListener("click", () => { $("remote-clip").classList.add("hidden"); stage.focus(); });
window.addEventListener("beforeunload", () => endControl());

function toastText(text) {
  const node = h("div", { class: "toast", role: "status" }, h("img", { src: "/brand/logo/helpme-buoy.svg", alt: "" }), h("div", {}, h("strong", {}, text)));
  document.body.append(node);
  setTimeout(() => node.remove(), 5000);
}

// ------------------------------------------------------------------ démarrage
(async () => {
  state.me = await getJSON("/api/me");
  await setupI18n(state.me.locale);
  fillLangMenu($("lang"), async (lang) => {
    await api("/api/me/locale", { method: "PUT", body: JSON.stringify({ locale: lang }) }).catch(() => {});
    location.reload();
  });
  if (!state.me.locale) api("/api/me/locale", { method: "PUT", body: JSON.stringify({ locale: I18N.lang }) }).catch(() => {});
  $("me-name").textContent = state.me.name;
  if (!state.me.terms_ok) await requireTerms();
  $("admin-open").classList.toggle("hidden", !state.me.admin);
  await loadDevices();
  const m = location.hash.match(/^#\/snapshot\/([a-f0-9]+)$/);
  const mm = location.hash.match(/^#\/messages\/([a-f0-9]+)$/);
  const md = location.hash.match(/^#\/device\/([a-f0-9]+)$/);
  const inv = location.hash.match(/^#\/invite\/([\w-]+)$/);
  if (inv) {
    offerJoin(inv[1]);
  } else if (md && state.devices.some((d) => d.id === md[1])) {
    await selectDevice(md[1]);
  } else if (location.hash === "#/account") {
    await openAccount();
  } else if (location.hash.startsWith("#/admin") && state.me.admin) {
    await openAdmin(adminTabFromHash(location.hash));
  } else if (mm && state.devices.some((d) => d.id === mm[1])) {
    await selectDevice(mm[1], null, "messages");
  } else if (m) {
    const s = await getJSON(`/api/snapshots/${m[1]}`).catch(() => null);
    if (s) await selectDevice(s.device_id, m[1]);
  } else if (state.devices.length && matchMedia("(min-width: 900px)").matches) {
    const urgent = state.devices.find((d) => d.unseen) || state.devices.find((d) => d.unread_messages) || state.devices[0];
    selectDevice(urgent.id, null, !urgent.unseen && urgent.unread_messages ? "messages" : undefined);
  }
  connect();
  initPush();
  setInterval(renderDevices, 60000);   // rafraîchit « vu il y a… »
})();
