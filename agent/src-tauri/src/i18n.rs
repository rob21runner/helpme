//! Traductions des textes affichés par Rust (menu de la barre des tâches, titres de fenêtres, message
//! d'arrêt). Mêmes fichiers que l'interface (ui/i18n/<langue>.json, le français sert de clé), intégrés
//! au programme. La langue est celle de l'affichage de Windows, comme pour les pages de l'agent.
use std::collections::HashMap;
use std::sync::OnceLock;

const CATALOGS: &[(&str, &str)] = &[
    ("en", include_str!("../../ui/i18n/en.json")),
    ("es", include_str!("../../ui/i18n/es.json")),
    ("de", include_str!("../../ui/i18n/de.json")),
    ("it", include_str!("../../ui/i18n/it.json")),
    ("pt", include_str!("../../ui/i18n/pt.json")),
];

/// Code de langue (fr, en…) d'après la langue d'affichage de Windows.
pub fn lang() -> &'static str {
    // identifiants de langue primaires Windows (LANGID & 0x3ff)
    let primary = unsafe { windows::Win32::Globalization::GetUserDefaultUILanguage() } & 0x3ff;
    lang_for(primary)
}

fn lang_for(primary: u16) -> &'static str {
    match primary {
        0x09 => "en",
        0x0a => "es",
        0x07 => "de",
        0x10 => "it",
        0x16 => "pt",
        _ => "fr",
    }
}

fn catalog() -> &'static HashMap<String, String> {
    static CAT: OnceLock<HashMap<String, String>> = OnceLock::new();
    CAT.get_or_init(|| {
        let l = lang();
        CATALOGS
            .iter()
            .find(|(k, _)| *k == l)
            .and_then(|(_, json)| serde_json::from_str(json).ok())
            .unwrap_or_default()
    })
}

/// Traduit `s` (texte français) dans la langue de Windows ; le texte reste en français s'il manque.
pub fn tr(s: &str) -> String {
    catalog().get(s).filter(|v| !v.is_empty()).cloned().unwrap_or_else(|| s.to_owned())
}

/// Traduit puis remplace les {nom} par leurs valeurs.
pub fn tr_vars(s: &str, vars: &[(&str, &str)]) -> String {
    let mut out = tr(s);
    for (k, v) in vars {
        out = out.replace(&format!("{{{k}}}"), v);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_catalog_parses_and_languages_map() {
        for (l, json) in CATALOGS {
            let m: HashMap<String, String> = serde_json::from_str(json).unwrap_or_else(|e| panic!("{l}: {e}"));
            assert!(m.contains_key("Quitter Help Me"), "{l}");
        }
        assert_eq!(lang_for(0x0c), "fr");
        assert_eq!(lang_for(0x09), "en");
        assert_eq!(lang_for(0x99), "fr");
    }
}
