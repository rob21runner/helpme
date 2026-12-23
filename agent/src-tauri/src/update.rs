//! Mises à jour automatiques et signées.
//!
//! Toutes les 6 heures, l'agent demande au serveur s'il existe une version plus récente. Le programme
//! d'installation téléchargé n'est lancé que si sa signature minisign correspond à la clé publique intégrée
//! ici (la clé privée ne quitte jamais le poste de l'éditeur) : un serveur compromis ne peut ni faire installer
//! un programme qu'il aurait fabriqué, ni faire revenir à une ancienne version (la version est dans la partie
//! signée). Jamais pendant une prise de contrôle ; l'installation est silencieuse et relance l'agent.
use std::time::Duration;

use anyhow::{bail, Context};
use base64::Engine;
use minisign_verify::{PublicKey, Signature};
use serde::Deserialize;
use tauri::{AppHandle, Manager};

use crate::resilience::LockExt;

const PUBLIC_KEY: &str = include_str!(concat!(env!("OUT_DIR"), "/updater.pub"));
const EVERY: Duration = Duration::from_secs(6 * 3600);
const MAX_SIZE: u64 = 200 * 1024 * 1024;

#[derive(Deserialize)]
struct Offer {
    version: String,
    signature: String,
    size: u64,
}

pub async fn update_loop(app: AppHandle, token: String) {
    // En développement, seulement si on le demande (HELPME_UPDATES=1).
    if cfg!(debug_assertions) && std::env::var_os("HELPME_UPDATES").is_none() {
        return;
    }
    let first = std::env::var("HELPME_UPDATE_DELAY_S").ok().and_then(|s| s.parse().ok()).unwrap_or(120);
    tokio::time::sleep(Duration::from_secs(first)).await;
    loop {
        // réappairé depuis avec un autre jeton : une nouvelle boucle a pris le relais
        if app.state::<crate::AppState>().creds.locked().as_ref().is_none_or(|c| c.token != token) {
            return;
        }
        match check_and_install(&app, &crate::server(&app), &token).await {
            Ok(true) => return, // l'installeur prend le relais et relancera l'agent
            Ok(false) => {}
            Err(e) => log::warn!("mise à jour impossible : {e:#}"),
        }
        tokio::time::sleep(EVERY).await;
    }
}

async fn check_and_install(app: &AppHandle, server: &str, token: &str) -> anyhow::Result<bool> {
    let current = env!("CARGO_PKG_VERSION");
    let client = crate::net::client();
    let resp = client.get(format!("{server}/api/agent/update?version={current}")).bearer_auth(token).send().await?;
    if resp.status() == reqwest::StatusCode::NO_CONTENT {
        return Ok(false);
    }
    let offer: Offer = resp.error_for_status()?.json().await?;
    if !is_newer(&offer.version, current) {
        return Ok(false);
    }
    let tried = crate::config::dir(app)?.join("update-attempt.txt");
    if recently_tried(&std::fs::read_to_string(&tried).unwrap_or_default(), &offer.version, unix_now()) {
        log::info!("version {} déjà essayée il y a moins d'un jour, on attend", offer.version);
        return Ok(false);
    }
    if offer.size > MAX_SIZE {
        bail!("fichier trop gros ({} octets)", offer.size);
    }
    let data = client
        .get(format!("{server}/api/agent/update/download"))
        .bearer_auth(token)
        .timeout(Duration::from_secs(600))
        .send()
        .await?
        .error_for_status()?
        .bytes()
        .await?;
    if data.len() as u64 > MAX_SIZE {
        bail!("fichier trop gros");
    }
    verify(&data, &offer.signature, &offer.version).context("signature refusée")?;

    let dir = std::env::temp_dir().join("helpme-update");
    let _ = std::fs::remove_dir_all(&dir); // installeurs des mises à jour précédentes
    std::fs::create_dir_all(&dir)?;
    let path = dir.join(format!("HelpMe-{}-setup.exe", offer.version));
    std::fs::write(&path, &data)?;

    // On n'interrompt jamais une aide en cours : on attend qu'elle se termine.
    while crate::remote::busy() {
        tokio::time::sleep(Duration::from_secs(30)).await;
    }
    log::info!("installation de la version {}", offer.version);
    // Si l'installation échoue, on ne recommence pas en boucle (l'agent s'arrêterait toutes les deux minutes).
    let _ = std::fs::write(&tried, format!("{} {}", offer.version, unix_now()));
    let agent = std::env::current_exe()?;
    let relay = dir.join("helpme-relay.exe");
    std::fs::copy(&agent, &relay)?;
    std::process::Command::new(&relay).arg("--install-update").arg(&path).arg(&agent).current_dir(std::env::temp_dir()).spawn()?;
    app.exit(0);
    Ok(true)
}

fn unix_now() -> u64 {
    std::time::UNIX_EPOCH.elapsed().map(|d| d.as_secs()).unwrap_or(0)
}

/// Contenu du fichier d'essai : « version heure ». Vrai si cette version a été essayée il y a moins d'un jour.
fn recently_tried(record: &str, version: &str, now: u64) -> bool {
    let Some((v, at)) = record.trim().split_once(' ') else { return false };
    v == version && at.parse::<u64>().is_ok_and(|at| now.saturating_sub(at) < 86_400)
}

/// Vérifie la signature (format de `tauri signer sign`) et que la version signée est bien celle annoncée.
pub fn verify(data: &[u8], signature_b64: &str, version: &str) -> anyhow::Result<()> {
    verify_with(PUBLIC_KEY, data, signature_b64, version)
}

fn verify_with(public_key: &str, data: &[u8], signature_b64: &str, version: &str) -> anyhow::Result<()> {
    let b64 = base64::engine::general_purpose::STANDARD;
    let key = PublicKey::decode(&String::from_utf8(b64.decode(public_key.trim())?)?)?;
    let sig = Signature::decode(&String::from_utf8(b64.decode(signature_b64.trim())?)?)?;
    key.verify(data, &sig, true)?;
    // Commentaire signé : « timestamp:…\tfile:Help Me_0.1.1_x64-setup.exe »
    let file = sig.trusted_comment().split("file:").nth(1).unwrap_or_default();
    if !file.contains(&format!("_{version}_")) {
        bail!("la version signée ({file}) n'est pas {version}");
    }
    Ok(())
}

pub fn is_newer(candidate: &str, current: &str) -> bool {
    fn parse(v: &str) -> Vec<u64> {
        v.split('-').next().unwrap_or("").split('.').map(|x| x.parse().unwrap_or(0)).collect()
    }
    parse(candidate) > parse(current)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Fichier « Help Me_9.9.9_x64-setup.exe », signé avec une clé qui ne sert qu'à ce test.
    const PAYLOAD: &[u8] = b"help me signed test payload";
    const KEY: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IEJERkZBNThFMDg0MTZFMTAKUldRUWJrRUlqcVgvdlpqeHFHekJxWml1Ly8rKzlpM2R0VEVuenlhQVJmQkVKWk9WWG8wWmhjajYK";
    const SIG: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVRUWJrRUlqcVgvdldkaE02NXZGRWVCY2o1Q2EyWlQxMnZyTDBCVGJWcWYwczJRVkVxNEVkUm9JVWhMczJXc3NUSDlxaFRXTCtHZmJBajFTdG8zSFdzUk9MbzBwLzZvTHc0PQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxNzk4MDU5OTUwCWZpbGU6SGVscCBNZV85LjkuOV94NjQtc2V0dXAuZXhlCm5CUUJlWGVaK1hVUm41bEhaWG1QaWk2YzBlWlF0WjF0YUhaU2tIQnZIYnN4ZGNwR1lZelFudXJINEpmNS9Ub09BZGU3VGZNZSt6N29yRzcySFExVUJ3PT0K";

    #[test]
    fn signature_checks_content_and_version() {
        verify_with(KEY, PAYLOAD, SIG, "9.9.9").expect("signature valide");
        assert!(verify_with(KEY, b"help me signed test payloaD", SIG, "9.9.9").is_err(), "contenu modifié");
        assert!(verify_with(KEY, PAYLOAD, SIG, "10.0.0").is_err(), "version annoncée différente de la version signée");
        assert!(verify_with(KEY, PAYLOAD, "bm9wZQ==", "9.9.9").is_err(), "signature invalide");
        assert!(verify(PAYLOAD, SIG, "9.9.9").is_err(), "signé avec une autre clé que celle de l'agent");
    }

    #[test]
    fn a_failing_update_is_not_retried_in_a_loop() {
        assert!(recently_tried("0.2.0 1000", "0.2.0", 2000));
        assert!(!recently_tried("0.2.0 1000", "0.2.1", 2000), "autre version");
        assert!(!recently_tried("0.2.0 1000", "0.2.0", 1000 + 86_400));
        assert!(!recently_tried("", "0.2.0", 2000) && !recently_tried("0.2.0 abc", "0.2.0", 2000));
    }

    #[test]
    fn version_order() {
        assert!(is_newer("0.1.10", "0.1.9"));
        assert!(is_newer("1.0.0", "0.9.9"));
        assert!(!is_newer("0.1.0", "0.1.0"));
        assert!(!is_newer("0.0.9", "0.1.0"));
    }
}
