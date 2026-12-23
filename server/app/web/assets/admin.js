"use strict";
// Administration : vue d'ensemble et comptes aidants (chargé après app.js, dont il reprend les outils : $, h, t, tn,
// getJSON, row, fmtUsd). Tout texte venant de la base est inséré en texte.

const ADM_TABS = {
  overview: "#/admin", customers: "#/admin/clients",
  settings: "#/admin/reglages",
};
const admState = {
  tab: "overview", days: 30, ready: false,
  cust: { q: "", items: [], total: 0, selected: null, timer: 0 },
};
const adminTabFromHash = (hash) => Object.keys(ADM_TABS).find((k) => ADM_TABS[k] === hash) || "overview";

// ------------------------------------------------------------------ outils
const fmtNum = (n) => new Intl.NumberFormat(I18N.locale).format(n);
/** « 20 mars » ; l'année n'est ajoutée qu'à plus de 10 mois d'aujourd'hui, pour lever le doute. */
const fmtDayShort = (iso) => {
  const d = new Date(iso);
  const year = Math.abs(d - Date.now()) > 300 * 86400e3 ? { year: "numeric" } : {};
  return new Intl.DateTimeFormat(I18N.locale, { day: "numeric", month: "short", ...year }).format(d);
};

function admMsg(id, text, kind = "") {
  $(id).textContent = text || "";
  $(id).className = `admin-status ${kind}`;
}

/** « 2 h 5 min », « 40 min » : durée relayée ; sans les minutes au-delà de 10 h si `short`. */
function fmtDuration(seconds, short) {
  if (short && seconds >= 36000) seconds = Math.round(seconds / 3600) * 3600;
  const unit = (n, u) => new Intl.NumberFormat(I18N.locale, { style: "unit", unit: u, unitDisplay: "short" }).format(n);
  const min = Math.round(seconds / 60), h = Math.floor(min / 60);
  if (seconds > 0 && !min) return `< ${unit(1, "minute")}`;
  return h ? [unit(h, "hour"), min % 60 ? unit(min % 60, "minute") : ""].filter(Boolean).join(" ") : unit(min, "minute");
}
const fmtSize = (bytes) => new Intl.NumberFormat(I18N.locale, { style: "unit", unitDisplay: "short", unit: bytes < 1e9 ? "megabyte" : "gigabyte",
  maximumFractionDigits: bytes < 1e9 || bytes >= 1e11 ? 0 : 1 }).format(bytes / (bytes < 1e9 ? 1e6 : 1e9));

/** Pastille de statut : la forme du signe double la couleur, et un texte l'accompagne toujours. */
function stIcon(kind) {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; };
  const svg = el("svg", { viewBox: "0 0 20 20", class: `st st--${kind}`, "aria-hidden": "true" });
  svg.append(el("circle", { cx: 10, cy: 10, r: 10, class: "st-bg" }));
  if (kind === "good") svg.append(el("path", { d: "M5.6 10.4l3 3 5.8-6.3", class: "st-line" }));
  else if (kind !== "none") svg.append(el("rect", { x: 8.8, y: 4.4, width: 2.4, height: 7.6, rx: 1.2, class: "st-fill" }),
    el("circle", { cx: 10, cy: 15, r: 1.5, class: "st-fill" }));
  return svg;
}
const status = (kind, text) => h("span", { class: "st-label" }, stIcon(kind), h("span", {}, text));
const tag = (text) => h("span", { class: "tag" }, text);

/** Groupe de boutons radio (contrôle segmenté), flèches du clavier comprises. */
function wireRadios(box, onChange) {
  const set = (v) => {
    for (const b of box.querySelectorAll("[role=radio]")) {
      const on = b.dataset.v === String(v);
      b.setAttribute("aria-checked", String(on));
      b.tabIndex = on ? 0 : -1;
    }
  };
  box.addEventListener("click", (e) => {
    const b = e.target.closest("[role=radio]");
    if (b && !b.disabled) { set(b.dataset.v); onChange(b.dataset.v); }
  });
  box.addEventListener("keydown", (e) => {
    const all = [...box.querySelectorAll("[role=radio]:not(.hidden)")];
    const i = all.indexOf(document.activeElement);
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
    if (i < 0 || !step) return;
    e.preventDefault();
    const next = all[(i + step + all.length) % all.length];
    next.focus();
    next.click();
  });
  return set;
}
function radios(label, items, value, onChange) {
  const box = h("div", { class: "segmented segmented--inline", role: "radiogroup", "aria-label": label },
    items.map(([v, text]) => h("button", { type: "button", role: "radio", "data-v": String(v) }, text)));
  wireRadios(box, onChange)(value);
  return box;
}
for (const [id, attr] of [
  ["adm-period", "days"],
]) {
  for (const b of $(id).querySelectorAll("[role=radio]")) b.dataset.v = b.dataset[attr];
}

function confirmAction(title, text, go, action) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-go").textContent = go;
  $("confirm-go").onclick = async () => {
    $("confirm-go").disabled = true;
    try { await action(); } finally { $("confirm-go").disabled = false; $("confirm-dialog").close(); }
  };
  $("confirm-dialog").showModal();
}

// ------------------------------------------------------------------ onglets
async function showAdminTab(tab) {
  admState.tab = tab;
  history.replaceState(null, "", ADM_TABS[tab]);
  for (const b of $("adm-tabs").querySelectorAll("[role=tab]")) {
    const on = b.dataset.tab === tab;
    b.setAttribute("aria-selected", String(on));
    b.tabIndex = on ? 0 : -1;
    $(b.getAttribute("aria-controls")).classList.toggle("hidden", !on);
  }
  $("adm-period").classList.toggle("hidden", tab !== "overview");
  $("admin-view").classList.toggle("is-wide", tab !== "settings");
  if (tab === "overview") await loadOverview();
  else if (tab === "customers") await loadCustomers();
  else await loadAdminSettings();
}

$("adm-tabs").addEventListener("click", (e) => {
  const b = e.target.closest("[role=tab]");
  if (b) showAdminTab(b.dataset.tab);
});
$("adm-tabs").addEventListener("keydown", (e) => {
  const all = [...$("adm-tabs").querySelectorAll("[role=tab]:not(.hidden)")];
  const i = all.indexOf(document.activeElement);
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (i < 0 || !step) return;
  e.preventDefault();
  const next = all[(i + step + all.length) % all.length];
  next.focus();
  showAdminTab(next.dataset.tab);
});
wireRadios($("adm-period"), (v) => { admState.days = Number(v); loadOverview(); });

// ------------------------------------------------------------------ vue d'ensemble
function kpi(label, value, note) {
  return h("div", { class: "tile" }, h("span", { class: "tile__k" }, label), h("span", { class: "tile__n" }, value),
    note ? h("span", { class: "tile__note" }, note) : null);
}
function card(title, sub, ...body) {
  return h("section", { class: "card" }, h("h3", { class: "card__title" }, title),
    sub ? h("p", { class: "card__sub" }, sub) : null, ...body);
}

async function loadOverview() {
  admMsg("ov-status", "");
  $("ov-dash").setAttribute("aria-busy", "true");
  let o;
  try { o = await getJSON(`/api/admin/overview?days=${admState.days}`); }
  catch (e) { return admMsg("ov-status", e.message, "error"); }
  finally { $("ov-dash").removeAttribute("aria-busy"); }
  const a = o.activity, days = o.days;
  const tiles = [kpi(t("Comptes aidants"), fmtNum(o.users))];
  tiles.push(kpi(t("Ordinateurs suivis"), fmtNum(o.devices.total), t("{n} en ligne en ce moment", { n: o.devices.online })));
  tiles.push(kpi(t("Coût de l'IA"), fmtUsd(o.ai.cost_usd),
    o.ai.daily_budget_usd ? t("Plafond : {budget} par jour", { budget: fmtUsd(o.ai.daily_budget_usd) }) : t("Sans plafond par jour")));
  $("ov-kpis").replaceChildren(...tiles);

  const cards = [];
  cards.push(card(t("Activité sur {n} jours", { n: days }), null, h("div", { class: "stats" },
    stat(t("Demandes d'aide"), a.help_requests, t("bouée cliquée")),
    stat(t("Prises en main"), a.control_sessions, a.control_median_min == null ? "" : a.control_median_min < 1 ? t("durée médiane : moins d'une minute") : t("durée médiane {n} min", { n: a.control_median_min })),
    stat(t("Messages échangés"), a.messages, t("texte, voix et photos")),
    stat(t("Réparations en un clic"), a.repairs, a.repairs_ok_pct != null ? t("{n} % réussies", { n: a.repairs_ok_pct }) : ""),
    stat(t("Pré-diagnostics IA"), a.diagnoses, a.diagnoses ? tn(a.diagnoses_failed, "{n} en échec", "{n} en échec") : ""),
    stat(t("Aidants invités"), a.invites_used, t("invitations acceptées")))));
  // à droite de l'activité : c'est là qu'on cherche par où passent les prises en main
  if (o.relay) cards.push(relayCard(o.relay), healthCard(o), shieldCard(o.shield, days));
  else cards.push(shieldCard(o.shield, days), healthCard(o));
  $("ov-dash").replaceChildren(...cards);
}

const stat = (label, n, note) => statText(label, fmtNum(n), note);
function statText(label, text, note) {
  return h("div", { class: "stat" }, h("span", { class: "stat__k" }, label), h("span", { class: "stat__n" }, text),
    h("span", { class: "stat__note" }, note || ""));
}

function stRow(kind, label, value, note) {
  return h("div", { class: "st-row" }, stIcon(kind), h("span", { class: "st-row__k" }, label),
    h("span", { class: "st-row__note" }, note || ""), h("span", { class: "st-row__v" }, value));
}

function shieldCard(shield, days) {
  const KINDS = [["scam_page", "critical", t("Fausses alertes de sécurité")],
                 ["remote_tool", "serious", t("Logiciel de prise en main ouvert")],
                 ["remote_banking", "critical", t("Banque ouverte pendant une prise en main")]];
  const known = new Set(KINDS.map((k) => k[0]));
  const other = Object.entries(shield).filter(([k]) => !known.has(k)).reduce((n, [, v]) => n + v.total, 0);
  const allowed = Object.values(shield).reduce((n, v) => n + v.allowed, 0);
  const total = Object.values(shield).reduce((n, v) => n + v.total, 0);
  const rows = KINDS.map(([k, kind, label]) => stRow(shield[k]?.total ? kind : "none", label, fmtNum(shield[k]?.total || 0)));
  if (other) rows.push(stRow("serious", t("Autres alertes"), fmtNum(other)));
  return card(t("Bouclier anti-arnaque"), t("Alertes envoyées aux aidants, {n} jours", { n: days }), h("div", { class: "st-list" }, rows),
    h("p", { class: "card__foot" }, !total ? t("Aucune alerte sur la période.")
      : allowed ? tn(allowed, "{n} concernait un outil autorisé par l'aidant.", "{n} concernaient des outils autorisés par l'aidant.") : ""));
}

/** Relais de connexion, mois en cours : ce qu'il a transporté, et pour qui. Un nom ouvre la fiche. */
function relayCard(r) {
  const sum = r.total, cap = r.limits.alert_gb;
  const body = [h("div", { class: "stats" },
    stat(t("Par le relais"), sum.sessions, tn(r.accepted, "sur {n} prise en main", "sur {n} prises en main")),
    statText(t("Temps relayé"), fmtDuration(sum.seconds, true), sum.users ? tn(sum.users, "{n} aidant", "{n} aidants") : ""),
    statText(t("Volume"), fmtSize(sum.bytes), cap ? t("alerte à {size}", { size: fmtSize(cap * 1e9) }) : ""))];
  if (r.top.length) {
    body.push(h("table", { class: "tbl tbl--relay" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, t("Aidant")), h("th", { scope: "col", class: "num" }, t("Temps relayé")),
        h("th", { scope: "col", class: "num" }, t("Volume")))),
      h("tbody", {}, r.top.map((u) => h("tr", {},
        h("td", {}, h("button", { class: "tbl-link", type: "button", onclick: async () => { await showAdminTab("customers"); openCustomer(u.id); } }, u.name),
          u.state === "ok" ? null : h("span", { class: "tbl-note" }, u.state === "blocked" ? t("Suspendu") : t("Limite atteinte"))),
        h("td", { class: "num" }, fmtDuration(u.seconds)), h("td", { class: "num" }, fmtSize(u.bytes)))))));
  } else {
    body.push(h("p", { class: "card__foot" }, t("Rien n'est passé par le relais ce mois-ci. Les aidants qui s'en servent s'afficheront ici.")));
  }
  return card(t("Relais de connexion"), t("Ce mois-ci, quand la connexion directe est impossible"), ...body);
}

function healthCard(o) {
  const hl = o.health, rows = [];
  const pct = hl.diagnoses_ok_pct;
  rows.push(stRow(pct == null ? "none" : pct >= 95 ? "good" : pct >= 80 ? "warning" : "serious", t("Pré-diagnostics IA"),
    pct == null ? "—" : t("{n} % réussis", { n: new Intl.NumberFormat(I18N.locale).format(pct) }),
    pct == null ? t("Aucune analyse sur la période") : ""));
  rows.push(stRow(!hl.agent_latest ? "none" : hl.agent_outdated ? "warning" : "good", t("Agent à jour"),
    hl.agent_latest ? t("{n} % en {version}", { n: hl.agent_latest_pct, version: hl.agent_latest }) : "—",
    !hl.agent_latest ? t("Aucun ordinateur") : hl.agent_outdated
      ? tn(hl.agent_outdated, "{n} ordinateur sur une version plus ancienne", "{n} ordinateurs sur une version plus ancienne") : t("Tous à jour")));
  rows.push(stRow(hl.pending_signups ? "warning" : "good", t("Inscriptions non confirmées"), fmtNum(hl.pending_signups),
    hl.pending_signups ? t("En attente du lien envoyé par e-mail") : ""));
  rows.push(stRow(hl.legal_missing ? "critical" : "good", t("Pages légales"),
    hl.legal_missing ? tn(hl.legal_missing, "{n} information à renseigner", "{n} informations à renseigner") : t("Complètes"),
    t("Identité de l'exploitant")));
  return card(t("Santé du service"), null, h("div", { class: "st-list" }, rows));
}

// ------------------------------------------------------------------ comptes aidants
function customerState(c) {
  if (c.state === "admin") return tag(t("Administrateur"));
  return null;
}

async function loadCustomers(append = false) {
  const c = admState.cust;
  const offset = append ? c.items.length : 0;
  let r, url = `/api/admin/customers?q=${encodeURIComponent(c.q)}&offset=${offset}`;
  try {
    r = await getJSON(url);
  } catch (e) {
    $("cust-count").textContent = e.message;
    return;
  }
  c.items = append ? [...c.items, ...r.items] : r.items;
  c.total = r.total;
  renderCustomerRows();
  if (!append && c.selected) openCustomer(c.selected, false);
}

function renderCustomerRows() {
  const c = admState.cust;
  $("cust-rows").replaceChildren(...(c.items.length ? c.items.map((u) =>
    h("button", { class: "list-row cust-row", type: "button", "aria-current": u.id === c.selected ? "true" : "false",
                  onclick: () => openCustomer(u.id) },
      h("span", { class: "who" }, h("span", { class: "k" }, u.name), h("span", { class: "v" }, u.email)),
      h("span", { class: "num", title: t("Ordinateurs") }, fmtNum(u.devices)),
      h("span", { class: "state" }, customerState(u))))
    : [h("p", { class: "list-empty" }, t("Aucun compte ne correspond."))]));
  $("cust-count").textContent = tn(c.total, "{shown} sur {n} compte", "{shown} sur {n} comptes", { shown: c.items.length });
  $("cust-more").classList.toggle("hidden", c.items.length >= c.total);
}

$("cust-q").addEventListener("input", () => {
  clearTimeout(admState.cust.timer);
  admState.cust.timer = setTimeout(() => { admState.cust.q = $("cust-q").value.trim(); loadCustomers(); }, 250);
});
$("cust-more").addEventListener("click", () => loadCustomers(true));

async function openCustomer(id, focus = true) {
  admState.cust.selected = id;
  for (const b of $("cust-rows").querySelectorAll(".cust-row")) b.setAttribute("aria-current", "false");
  const i = admState.cust.items.findIndex((u) => u.id === id);
  if (i >= 0) $("cust-rows").children[i].setAttribute("aria-current", "true");
  let d;
  try { d = await getJSON(`/api/admin/customers/${encodeURIComponent(id)}`); }
  catch (e) { return $("cust-detail").replaceChildren(h("p", { class: "list-empty state-failed" }, e.message)); }
  renderCustomer(d);
  // Fiche empilée sous la liste (fenêtre étroite) : on l'amène à l'écran.
  const side = $("cust-detail"), list = $("cust-rows");
  if (focus && side.getBoundingClientRect().top >= list.getBoundingClientRect().bottom) {
    side.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  }
}

function renderCustomer(d) {
  let since = t("{email} · compte créé le {date}", { email: d.email, date: fmtDay(d.created_at) }), devices = fmtNum(d.devices);
  const st = customerState(d);
  const parts = [
    h("h3", { class: "side-title" }, d.name),
    h("p", { class: "side-sub" }, since),
    st ? h("p", { class: "side-state" }, st) : null,
    h("div", { class: "list" },
      row(t("Ordinateurs"), devices),
      row(t("Aidants invités"), fmtNum(d.helpers)),
      row(t("Demandes d'aide sur 30 jours"), fmtNum(d.help_requests_30d)),
    ),
  ];
  if (d.relay) parts.push(...relayForUser(d));
  $("cust-detail").replaceChildren(...parts.filter(Boolean));
}

/** Relais d'un aidant : son mois en cours, et de quoi le suspendre ou lever son plafond. */
function relayForUser(d) {
  const r = d.relay, msg = h("p", { class: "admin-status", role: "status", "aria-live": "polite" });
  const NOTES = {
    auto: r.monthly_hours ? tn(r.monthly_hours, "Au-delà de {n} heure par mois, seules les connexions directes restent possibles.",
      "Au-delà de {n} heures par mois, seules les connexions directes restent possibles.") : t("Aucune limite de temps par mois."),
    always: t("Pas de limite de temps par mois pour cet aidant."),
    blocked: t("Plus de relais pour cet aidant : seules les connexions directes restent possibles."),
  };
  const save = async (access) => {
    try {
      renderCustomer(await getJSON(`/api/admin/customers/${encodeURIComponent(d.id)}/relay`, { method: "PUT", body: JSON.stringify({ access }) }));
      $("cust-detail").querySelector(".relay-access [aria-checked=true]")?.focus();
    } catch (e) {
      msg.textContent = e.message;
      msg.className = "admin-status error";
    }
  };
  return [h("h4", { class: "t-section" }, t("Relais de connexion")),
    h("div", { class: "list" },
      row(t("Temps relayé ce mois-ci"), r.access === "auto" && r.monthly_hours
        ? t("{time} sur {limit}", { time: fmtDuration(r.seconds), limit: fmtDuration(r.monthly_hours * 3600) }) : fmtDuration(r.seconds)),
      row(t("Volume"), fmtSize(r.bytes)),
      row(t("Prises en main relayées"), fmtNum(r.sessions)),
      h("div", { class: "list-row relay-access" }, radios(t("Accès au relais"),
        [["auto", t("Normal")], ["always", t("Sans limite")], ["blocked", t("Suspendu")]], r.access, save))),
    h("p", { class: "list-footnote" }, r.state === "month" ? t("Limite du mois atteinte : seules les connexions directes restent possibles.") : NOTES[r.access]),
    msg];
}
