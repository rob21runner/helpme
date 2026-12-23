"use strict";
// Traductions du dashboard. Le texte français sert de clé : chaque langue est un fichier JSON
// /assets/i18n/<langue>.json { "texte français": "traduction" }. Une clé absente reste en français.
// Les textes fixes de la page sont traduits au chargement ; le code passe ses textes par t().

const I18N = {
  langs: { fr: "Français", en: "English", es: "Español", de: "Deutsch", it: "Italiano", pt: "Português" },
  lang: "fr",
  locale: "fr-FR",
  cat: {},
};
const LOCALES = { fr: "fr-FR", en: "en-GB", es: "es-ES", de: "de-DE", it: "it-IT", pt: "pt-PT" };

function pickLang(preferred) {
  const tries = [preferred, localStorage.getItem("hm_lang"), ...(navigator.languages || [navigator.language])];
  for (const l of tries) {
    const base = String(l || "").toLowerCase().split(/[-_]/)[0];
    if (base in I18N.langs) return base;
  }
  return "fr";
}

/** Traduit `s` ; {nom} est remplacé par vars.nom. */
function t(s, vars) {
  let out = (I18N.cat && I18N.cat[s]) || s;
  if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
  return out;
}
/** Pluriel simple : `one` pour 1 (et 0 en français), `many` sinon ; {n} est le nombre. */
function tn(n, one, many, vars = {}) {
  const single = I18N.lang === "fr" ? n <= 1 : n === 1;
  return t(single ? one : many, { n, ...vars });
}

const TRANSLATED_ATTRS = ["aria-label", "placeholder", "title", "alt"];
function translateDom(root = document) {
  if (I18N.lang === "fr") return;
  const walker = document.createTreeWalker(root.body || root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement && !n.parentElement.closest("script,style,[data-no-i18n]") ? 1 : 2),
  });
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const raw = n.nodeValue, key = raw.replace(/\s+/g, " ").trim();
    if (key && I18N.cat[key]) n.nodeValue = raw.replace(raw.trim(), I18N.cat[key]);
  }
  for (const attr of TRANSLATED_ATTRS) {
    for (const el of (root.body || root).querySelectorAll(`[${attr}]`)) {
      const v = el.getAttribute(attr).trim();
      if (I18N.cat[v]) el.setAttribute(attr, I18N.cat[v]);
    }
  }
  const title = document.title;
  if (I18N.cat[title]) document.title = I18N.cat[title];
}

async function setupI18n(preferred) {
  const lang = pickLang(preferred);
  I18N.lang = lang;
  I18N.locale = LOCALES[lang];
  document.documentElement.lang = lang;
  if (lang !== "fr") {
    try {
      const r = await fetch(`/assets/i18n/${lang}.json`, { cache: "no-cache" });
      I18N.cat = r.ok ? await r.json() : {};
    } catch { I18N.cat = {}; }
  }
  translateDom();
  return lang;
}

/** Menu de choix de langue, comme sur le site : un bouton (globe + langue actuelle) qui ouvre une liste.
 *  `host` reçoit le bouton ; `onChange` reçoit la nouvelle langue. Le menu s'ouvre depuis le bouton,
 *  vers le haut ou vers le bas selon la place, et se pilote au clavier (flèches, Origine, Fin, Échap). */
function fillLangMenu(host, onChange) {
  const svg = (inner, cls = "") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${inner}</svg>`;
  const GLOBE = svg('<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>');
  const CHEVRON = svg('<path d="M7 10l5 5 5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>', "lang-btn__chevron");
  const TICK = svg('<path d="M6 12.5l4 4 8-9" fill="none" stroke="currentColor" stroke-width="2.4018" stroke-linecap="round" stroke-linejoin="round"/>');

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "lang-btn";
  btn.setAttribute("aria-haspopup", "menu");
  btn.setAttribute("aria-expanded", "false");
  btn.setAttribute("aria-controls", "lang-menu");
  btn.setAttribute("aria-label", `${t("Langue")}${I18N.lang === "fr" ? " : " : ": "}${I18N.langs[I18N.lang]}`);
  btn.innerHTML = `${GLOBE}<span></span>${CHEVRON}`;
  btn.querySelector("span").textContent = I18N.langs[I18N.lang];
  host.replaceChildren(btn);

  const menu = document.createElement("div");
  menu.className = "menu";
  menu.id = "lang-menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", t("Langue"));
  for (const [code, name] of Object.entries(I18N.langs)) {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "menu__item";
    item.setAttribute("role", "menuitemradio");
    item.setAttribute("aria-checked", String(code === I18N.lang));
    item.lang = code;
    item.innerHTML = TICK;
    item.append(name);
    item.addEventListener("click", () => {
      close(false);
      if (code === I18N.lang) return;
      localStorage.setItem("hm_lang", code);
      onChange(code);
    });
    menu.append(item);
  }
  document.getElementById("lang-menu")?.remove();
  document.body.append(menu);
  const items = () => [...menu.querySelectorAll(".menu__item")];

  function place() {
    const b = btn.getBoundingClientRect();
    const w = menu.offsetWidth, h = menu.offsetHeight;
    const vw = document.documentElement.clientWidth, vh = innerHeight, gap = 8, edge = 12;
    const below = vh - b.bottom >= h + gap + edge || b.top < h + gap + edge;
    let left = b.left + b.width / 2 > vw / 2 ? b.right - w : b.left;
    left = Math.min(Math.max(edge, left), vw - w - edge);
    menu.style.left = `${left}px`;
    menu.style.top = `${Math.max(edge, below ? b.bottom + gap : b.top - gap - h)}px`;
    menu.style.setProperty("--origin-x", `${Math.min(Math.max(b.left + b.width / 2 - left, 16), w - 16)}px`);
    menu.style.setProperty("--origin-y", below ? "0%" : "100%");
  }
  function open(viaKeyboard) {
    place();
    menu.classList.add("is-open");
    btn.setAttribute("aria-expanded", "true");
    const current = items().find((i) => i.getAttribute("aria-checked") === "true") || items()[0];
    if (viaKeyboard) current.focus();
  }
  function close(focus = true) {
    if (!menu.classList.contains("is-open")) return;
    menu.classList.remove("is-open");
    btn.setAttribute("aria-expanded", "false");
    if (focus) btn.focus();
  }
  btn.addEventListener("click", (e) => (menu.classList.contains("is-open") ? close() : open(e.detail === 0)));
  btn.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); open(true); }
  });
  menu.addEventListener("keydown", (e) => {
    const list = items(), i = list.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); list[(i + 1) % list.length].focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); list[(i - 1 + list.length) % list.length].focus(); }
    else if (e.key === "Home") { e.preventDefault(); list[0].focus(); }
    else if (e.key === "End") { e.preventDefault(); list[list.length - 1].focus(); }
    else if (e.key === "Escape") { e.preventDefault(); close(); }
    else if (e.key === "Tab") close(false);
  });
  document.addEventListener("pointerdown", (e) => {
    if (!menu.contains(e.target) && !btn.contains(e.target)) close(false);
  });
  addEventListener("resize", () => close(false));
  addEventListener("scroll", () => { if (menu.classList.contains("is-open")) place(); }, { passive: true, capture: true });
}

/** Remplit les éléments [data-tpl] de `root` : phrase traduite, {nom} remplacé par vars.nom
 *  (en gras pour les noms listés dans data-bold). */
function fillTemplates(root, vars) {
  for (const el of root.querySelectorAll("[data-tpl]")) {
    const bold = (el.dataset.bold || "").split(/\s+/).filter(Boolean);
    const parts = t(el.dataset.tpl).split(/(\{\w+\})/);
    el.replaceChildren(...parts.map((part) => {
      const m = part.match(/^\{(\w+)\}$/);
      if (!m || !(m[1] in vars)) return document.createTextNode(part);
      if (!bold.includes(m[1])) return document.createTextNode(String(vars[m[1]]));
      const b = document.createElement("strong");
      b.textContent = String(vars[m[1]]);
      return b;
    }));
  }
}
