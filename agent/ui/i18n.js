"use strict";
// Traductions de l'agent. Le texte français sert de clé : ui/i18n/<langue>.json { "texte français": "traduction" }.
// La langue suit celle de Windows (navigator.language dans WebView2). Une clé absente reste en français.
// Les textes fixes de la page sont traduits au chargement ; le code passe ses textes par t().
// Les pages attendent I18N_READY avant d'afficher leurs textes.

const I18N = { lang: "fr", locale: "fr-FR", cat: {} };
const I18N_LOCALES = { fr: "fr-FR", en: "en-GB", es: "es-ES", de: "de-DE", it: "it-IT", pt: "pt-PT" };

/** Traduit `s` ; {nom} est remplacé par vars.nom. */
function t(s, vars) {
  let out = I18N.cat[s] || s;
  if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
  return out;
}
/** Pluriel simple : `one` pour 1 (et 0 en français), `many` sinon ; {n} est le nombre. */
function tn(n, one, many, vars = {}) {
  const single = I18N.lang === "fr" ? n <= 1 : n === 1;
  return t(single ? one : many, { n, ...vars });
}

function translateDom(root = document.body) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => (n.parentElement && !n.parentElement.closest("script,style,[data-no-i18n]") ? 1 : 2),
  });
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const raw = n.nodeValue, key = raw.replace(/\s+/g, " ").trim();
    if (key && I18N.cat[key]) n.nodeValue = raw.replace(raw.trim(), I18N.cat[key]);
  }
  for (const attr of ["aria-label", "placeholder", "title", "alt"]) {
    for (const el of root.querySelectorAll(`[${attr}]`)) {
      const v = el.getAttribute(attr).trim();
      if (I18N.cat[v]) el.setAttribute(attr, I18N.cat[v]);
    }
  }
  if (I18N.cat[document.title]) document.title = I18N.cat[document.title];
}

/** Remplit les éléments [data-tpl] : phrase traduite, {nom} remplacé par vars.nom. */
function fillTemplates(vars, root = document) {
  for (const el of root.querySelectorAll("[data-tpl]")) el.textContent = t(el.dataset.tpl, vars);
}

const I18N_READY = (async () => {
  const base = String(navigator.language || "fr").toLowerCase().split(/[-_]/)[0];
  if (!(base in I18N_LOCALES) || base === "fr") return;
  try {
    const r = await fetch(`i18n/${base}.json`);
    if (!r.ok) return;
    I18N.cat = await r.json();
    I18N.lang = base;
    I18N.locale = I18N_LOCALES[base];
    document.documentElement.lang = base;
    translateDom();
  } catch { /* reste en français */ }
})();
