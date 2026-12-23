//! Configuration locale (non secrète) et identifiants de l'appareil (dans le Gestionnaire d'identifiants Windows).
use std::path::PathBuf;

use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager};

use crate::resilience::LockExt;

const KEYRING_SERVICE: &str = "HelpMe";
const KEYRING_USER: &str = "device";

/// Serveur utilisé par défaut ; surchargé par la variable d'environnement HELPME_SERVER
/// (ou fixé à la compilation avec HELPME_SERVER_URL pour une version distribuée).
pub fn default_server() -> String {
    std::env::var("HELPME_SERVER")
        .ok()
        .or_else(|| option_env!("HELPME_SERVER_URL").map(str::to_owned))
        .unwrap_or_else(|| "http://127.0.0.1:8000".into())
}

/// Adresse gravée à la compilation (vide pour une version de développement).
fn built_server() -> &'static str {
    option_env!("HELPME_SERVER_URL").unwrap_or("")
}

/// Le site a changé d'adresse et ce programme (mise à jour ou réinstallation) est fait pour la nouvelle : on la prend,
/// en gardant l'appairage. Une fois seulement par adresse : l'agent peut ensuite suivre un déménagement annoncé par le
/// serveur (net::sync) sans que ce programme, plus ancien, le ramène en arrière.
fn adopt_built_address(cfg: &mut Config, built: &str) -> bool {
    if built.is_empty() || cfg.built_for == built {
        return false;
    }
    cfg.built_for = built.into();
    cfg.server_url = built.into();
    true
}

/// Le serveur annonce une autre adresse : la suivre ? HTTPS uniquement, et seulement si elle est différente.
pub fn is_move(from: &str, to: &str) -> bool {
    let norm = |u: &str| u.trim_end_matches('/').to_ascii_lowercase();
    to.to_ascii_lowercase().starts_with("https://") && norm(from) != norm(to)
}

/// HTTPS obligatoire, sauf vers la machine locale (développement).
pub fn validate_server(url: &str) -> Result<()> {
    let lower = url.to_ascii_lowercase();
    if lower.starts_with("https://") {
        return Ok(());
    }
    if let Some(rest) = lower.strip_prefix("http://") {
        let host = rest.split(['/', ':']).next().unwrap_or("");
        if matches!(host, "127.0.0.1" | "localhost" | "[::1]") {
            return Ok(());
        }
    }
    bail!("le serveur doit utiliser HTTPS")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Config {
    pub server_url: String,
    /// Adresse gravée dans le programme qui a écrit ce fichier : voir `adopt_built_address`.
    #[serde(default)]
    pub built_for: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub helper_name: String,
    /// Bord de l'écran où la bulle est accrochée : "left" ou "right".
    #[serde(default = "default_side")]
    pub side: String,
    /// Position verticale de la bulle (pixels physiques), si l'utilisateur l'a déplacée.
    #[serde(default)]
    pub y: Option<i32>,
    /// Écran sur lequel la bulle a été posée (nom système), s'il y en a plusieurs.
    #[serde(default)]
    pub monitor: Option<String>,
}

fn default_side() -> String {
    "right".into()
}

impl Default for Config {
    fn default() -> Self {
        Self { server_url: default_server(), built_for: built_server().into(), label: String::new(), helper_name: String::new(), side: default_side(), y: None, monitor: None }
    }
}

fn config_path(app: &AppHandle) -> Result<PathBuf> {
    let dir = app.path().app_config_dir().context("dossier de configuration introuvable")?;
    std::fs::create_dir_all(&dir)?;
    Ok(dir.join("config.json"))
}

pub fn load(app: &AppHandle) -> Config {
    let mut cfg: Config = config_path(app)
        .ok()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default();
    let before = cfg.server_url.clone();
    if adopt_built_address(&mut cfg, built_server()) {
        log::info!("adresse du serveur : {before} -> {}", cfg.server_url);
        let _ = save(app, &cfg);
    }
    if let Ok(env) = std::env::var("HELPME_SERVER") {
        cfg.server_url = env;
    }
    cfg
}

pub fn save(app: &AppHandle, cfg: &Config) -> Result<()> {
    static ONE_AT_A_TIME: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let _guard = ONE_AT_A_TIME.locked();
    write_atomic(&config_path(app)?, &serde_json::to_vec_pretty(cfg)?)
}

/// Écrit à côté puis remplace d'un coup : une coupure de courant laisse l'ancien fichier intact, jamais un fichier à
/// moitié écrit.
fn write_atomic(path: &std::path::Path, data: &[u8]) -> Result<()> {
    use std::io::Write;
    let tmp = path.with_extension("tmp");
    let mut f = std::fs::File::create(&tmp)?;
    f.write_all(data)?;
    f.sync_all()?;
    drop(f);
    std::fs::rename(&tmp, path)?;
    Ok(())
}

/// Dossier de configuration de l'agent.
pub fn dir(app: &AppHandle) -> Result<PathBuf> {
    Ok(config_path(app)?.with_file_name(""))
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Credentials {
    pub device_id: String,
    pub token: String,
}

fn entry() -> Result<keyring::Entry> {
    Ok(keyring::Entry::new(KEYRING_SERVICE, KEYRING_USER)?)
}

/// `Ok(None)` : jamais appairé. `Err` : le Gestionnaire d'identifiants ne répond pas, à réessayer.
pub fn load_credentials() -> Result<Option<Credentials>> {
    match entry()?.get_password() {
        Ok(raw) => Ok(serde_json::from_str(&raw).ok()),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(e.into()),
    }
}

pub fn save_credentials(c: &Credentials) -> Result<()> {
    // Le code d'appairage ne sert qu'une fois : on insiste un peu avant de le perdre.
    let raw = serde_json::to_string(c)?;
    let mut last = None;
    for _ in 0..4 {
        match entry().and_then(|e| Ok(e.set_password(&raw)?)) {
            Ok(()) => return Ok(()),
            Err(e) => last = Some(e),
        }
        std::thread::sleep(std::time::Duration::from_millis(500));
    }
    Err(last.unwrap_or_else(|| anyhow::anyhow!("échec")))
}

pub fn clear_credentials() {
    if let Ok(e) = entry() {
        let _ = e.delete_credential();
    }
}

// ------------------------------------------------------------------ installeur personnalisé
/// Le dashboard sert l'installeur sous le nom « HelpMe-Installer-ABCD-EFGH.exe » ; à l'installation,
/// l'installeur écrit son propre nom dans ce fichier, à côté de l'exécutable.
const INSTALLER_HINT: &str = "installer-name.txt";
const CODE_ALPHABET: &str = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

fn hint_path() -> Option<PathBuf> {
    Some(std::env::current_exe().ok()?.parent()?.join(INSTALLER_HINT))
}

/// Extrait le code d'appairage d'un nom d'installeur, ex. « HelpMe-Installer-XW9Y-MTBY (1).exe ».
pub fn code_from_installer_name(name: &str) -> Option<String> {
    let upper = name.to_uppercase();
    let rest = &upper[upper.find("HELPME-INSTALLER-")? + "HELPME-INSTALLER-".len()..];
    let raw: String = rest.chars().filter(|c| *c != '-').take(8).collect();
    (raw.len() == 8 && raw.chars().all(|c| CODE_ALPHABET.contains(c))).then(|| format!("{}-{}", &raw[..4], &raw[4..]))
}

/// Code laissé par l'installeur, s'il y en a un.
pub fn installer_code() -> Option<String> {
    let text = std::fs::read_to_string(hint_path()?).ok()?;
    code_from_installer_name(text.trim())
}

/// Le code ne sert qu'une fois : on efface l'indice après usage (ou si l'appareil est déjà appairé).
pub fn forget_installer_code() {
    if let Some(p) = hint_path() {
        let _ = std::fs::remove_file(p);
    }
}

#[cfg(test)]
mod tests {
    use super::{adopt_built_address, code_from_installer_name, is_move, validate_server, Config};

    #[test]
    fn installer_name_parsing() {
        assert_eq!(code_from_installer_name("HelpMe-Installer-XW9Y-MTBY.exe").as_deref(), Some("XW9Y-MTBY"));
        assert_eq!(code_from_installer_name("helpme-installer-xw9y-mtby (1).exe").as_deref(), Some("XW9Y-MTBY"));
        assert_eq!(code_from_installer_name("HelpMe-Installer-XW9Y.exe"), None);
        assert_eq!(code_from_installer_name("HelpMe-Installer-XW0Y-MTBY.exe"), None); // 0 hors alphabet
        assert_eq!(code_from_installer_name("helpme-setup.exe"), None);
    }

    #[test]
    fn settings_file_is_replaced_in_one_go() {
        let dir = std::env::temp_dir().join(format!("helpme-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        super::write_atomic(&path, b"{\"a\":1}").unwrap();
        super::write_atomic(&path, b"{\"a\":2}").unwrap();
        assert_eq!(std::fs::read(&path).unwrap(), b"{\"a\":2}");
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1, "pas de fichier temporaire oublié");
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn a_new_program_brings_its_address_once() {
        // fichier d'une ancienne version, sans « built_for »
        let mut c: Config = serde_json::from_str(r#"{"server_url":"https://ancien.fr","helper_name":"Julie"}"#).unwrap();
        assert!(!adopt_built_address(&mut c, ""), "version de développement : rien ne change");
        assert!(adopt_built_address(&mut c, "https://nouveau.fr"));
        assert_eq!((c.server_url.as_str(), c.helper_name.as_str()), ("https://nouveau.fr", "Julie"));
        c.server_url = "https://encore.fr".into(); // déménagement annoncé par le serveur
        assert!(!adopt_built_address(&mut c, "https://nouveau.fr"), "jamais ramené en arrière");
        assert_eq!(c.server_url, "https://encore.fr");
    }

    #[test]
    fn only_a_different_https_address_is_a_move() {
        assert!(is_move("https://a.fr", "https://b.fr"));
        assert!(is_move("http://127.0.0.1:8077", "https://b.fr"));
        assert!(!is_move("https://a.fr", "https://A.fr/"));
        assert!(!is_move("https://a.fr", "http://b.fr") && !is_move("https://a.fr", "http://127.0.0.1:1"));
        assert!(!is_move("https://a.fr", ""));
    }

    #[test]
    fn https_required_except_localhost() {
        assert!(validate_server("https://help.example.com").is_ok());
        assert!(validate_server("http://127.0.0.1:8000").is_ok());
        assert!(validate_server("http://localhost:8000/").is_ok());
        assert!(validate_server("http://help.example.com").is_err());
        assert!(validate_server("http://127.0.0.1.evil.com").is_err());
    }
}
