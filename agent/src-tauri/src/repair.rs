//! Réparations en un clic demandées par l'aidant.
//!
//! Catalogue fermé, vérifié ici aussi (le serveur le vérifie déjà) : aucune commande libre n'est jamais exécutée.
//! Chaque réparation est annoncée à l'écran de la personne (« Robin ferme le programme Word… ») ; le redémarrage
//! laisse 2 minutes et un bouton pour l'annuler.
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::Command;
use std::time::{Duration, SystemTime};

use serde_json::{json, Value};
use tauri::AppHandle;

use crate::alert::{self, NOTICE};
use crate::guard;
use crate::resilience::LockExt;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const PROTECTED: &[&str] = &[
    "system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "dwm.exe", "explorer.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe", "msmpeng.exe", "securityhealthservice.exe",
    "helpme-agent.exe", "helpme-elevation.exe", "msedgewebview2.exe", "taskhostw.exe", "runtimebroker.exe",
];

pub fn valid_app(name: &str) -> bool {
    let n = name.to_lowercase();
    (5..=80).contains(&n.len())
        && n.ends_with(".exe")
        && n.chars().all(|c| c.is_alphanumeric() || " ._()+-".contains(c))
        && !PROTECTED.contains(&n.as_str())
}

pub fn on_server_message(app: &AppHandle, msg: Value) {
    if msg["type"] == "action.run" {
        let app = app.clone();
        tauri::async_runtime::spawn(async move { run(app, msg["action"].clone()).await });
    }
}

async fn run(app: AppHandle, action: Value) {
    let id = action["id"].as_str().unwrap_or_default().to_owned();
    let kind = action["kind"].as_str().unwrap_or_default().to_owned();
    if id.is_empty() || id.len() > 64 || !id.chars().all(|c| c.is_ascii_alphanumeric()) {
        return;
    }
    *NOTICE.locked() = Some(json!({"kind": kind, "notice": action["notice"], "notice_template": action["notice_template"],
                                          "params": action["params"], "state": "running"}));
    let a = app.clone();
    let _ = app.run_on_main_thread(move || alert::open(&a, "notice"));

    let result: Result<Msg, Msg> = if kind == "restart_spooler" {
        admin_action(&app, &id).await.map(plain).map_err(plain)
    } else if kind == "flush_dns" {
        // sans droits d'abord ; selon la version de Windows il faut le module administrateur
        match tauri::async_runtime::spawn_blocking(|| execute("flush_dns", &Value::Null)).await {
            Ok(Ok(m)) => Ok(m),
            _ => admin_action(&app, &id).await.map(plain).map_err(plain),
        }
    } else {
        let params = action["params"].clone();
        let k = kind.clone();
        tauri::async_runtime::spawn_blocking(move || execute(&k, &params)).await.unwrap_or_else(|e| Err(plain(e.to_string())))
    };
    let (ok, (template, vars)) = match result {
        Ok(m) => (true, m),
        Err(m) => (false, m),
    };
    let message = fill(&template, &vars);
    log::info!("réparation {kind} : {ok} ({message})");
    if kind != "restart_pc" {
        *NOTICE.locked() = Some(json!({"kind": kind, "notice": action["notice"], "notice_template": action["notice_template"],
                                              "params": action["params"], "state": if ok { "done" } else { "failed" },
                                              "message": template, "vars": vars}));
        let a = app.clone();
        let _ = app.run_on_main_thread(move || alert::open(&a, "notice"));
        let a = app.clone();
        tauri::async_runtime::spawn(async move {
            tokio::time::sleep(Duration::from_secs(8)).await;
            let b = a.clone();
            let _ = a.run_on_main_thread(move || alert::close(&b, "notice"));
        });
    }
    if let Ok((server, token)) = crate::chat::auth(&app) {
        let _ = crate::net::client()
            .post(format!("{server}/api/agent/actions/{id}/result"))
            .bearer_auth(token)
            .json(&json!({"ok": ok, "message": message, "template": template, "vars": vars}))
            .send()
            .await;
    }
}

/// Résultat d'une réparation : phrase-modèle française ({app}, {n}…) et ses valeurs ; chaque écran la traduit.
type Msg = (String, Value);

fn plain(s: impl Into<String>) -> Msg {
    (s.into(), json!({}))
}

fn fill(template: &str, vars: &Value) -> String {
    let mut out = template.to_owned();
    if let Some(map) = vars.as_object() {
        for (k, v) in map {
            let v = v.as_str().map(str::to_owned).unwrap_or_else(|| v.to_string());
            out = out.replace(&format!("{{{k}}}"), &v);
        }
    }
    out
}

fn execute(kind: &str, params: &Value) -> Result<Msg, Msg> {
    match kind {
        "close_app" => {
            let app = params["app"].as_str().unwrap_or_default();
            if !valid_app(app) {
                return Err(plain("Programme refusé"));
            }
            match guard::kill_by_names(&[app.to_lowercase().as_str()]) {
                0 => Err(("{app} n'était pas ouvert".into(), json!({"app": app}))),
                n => Ok(("{app} fermé ({n} processus)".into(), json!({"app": app, "n": n}))),
            }
        }
        "close_browser" => Ok(("Navigateur fermé ({n} processus)".into(), json!({"n": guard::kill_by_names(guard::BROWSERS)}))),
        "restart_explorer" => {
            guard::kill_by_names(&["explorer.exe"]);
            std::thread::sleep(Duration::from_millis(1500));
            // Windows relance souvent l'Explorateur tout seul ; sinon on le relance.
            if !explorer_running() {
                Command::new("explorer.exe").creation_flags(CREATE_NO_WINDOW).spawn().map_err(|e| plain(e.to_string()))?;
            }
            Ok(plain("Barre des tâches relancée"))
        }
        "clean_temp" => {
            let freed = clean_temp(&std::env::temp_dir());
            Ok(("{n} Mo libérés".into(), json!({"n": freed / 1_048_576})))
        }
        "flush_dns" => {
            let out = Command::new("ipconfig").arg("/flushdns").creation_flags(CREATE_NO_WINDOW).output().map_err(|e| plain(e.to_string()))?;
            if out.status.success() { Ok(plain("Cache DNS vidé")) } else { Err(plain("ipconfig a échoué")) }
        }
        "restart_pc" => {
            let out = Command::new("shutdown")
                .args(["/r", "/t", "120", "/c", &crate::i18n::tr("Votre aidant redémarre l'ordinateur pour le réparer. Pensez à enregistrer votre travail.")])
                .creation_flags(CREATE_NO_WINDOW)
                .output()
                .map_err(|e| plain(e.to_string()))?;
            if out.status.success() { Ok(plain("Redémarrage dans 2 minutes")) } else { Err(plain("Redémarrage refusé par Windows")) }
        }
        _ => Err(plain("Réparation inconnue")),
    }
}

pub fn cancel_restart() {
    let _ = Command::new("shutdown").arg("/a").creation_flags(CREATE_NO_WINDOW).status();
}

fn explorer_running() -> bool {
    let Ok(mut sys) = sysinfo::System::new() else { return true };
    sys.refresh_processes(sysinfo::ProcessesToUpdate::All, true);
    sys.processes().values().any(|p| p.name().eq_ignore_ascii_case("explorer.exe"))
}

/// Supprime les fichiers temporaires de plus de 2 jours (rien d'autre). Renvoie les octets libérés.
fn clean_temp(dir: &Path) -> u64 {
    let limit = SystemTime::now() - Duration::from_secs(2 * 86400);
    let mut freed = 0;
    let Ok(entries) = std::fs::read_dir(dir) else { return 0 };
    for e in entries.flatten() {
        let Ok(meta) = e.metadata() else { continue };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            freed += clean_temp(&e.path());
            let _ = std::fs::remove_dir(e.path()); // seulement si vide
        } else if meta.modified().map(|m| m < limit).unwrap_or(false) && std::fs::remove_file(e.path()).is_ok() {
            freed += meta.len();
        }
    }
    freed
}

/// Réparation qui demande des droits administrateur : passe par le service Help Me, qui vérifie auprès du serveur.
async fn admin_action(app: &AppHandle, id: &str) -> Result<String, String> {
    #[cfg(windows)]
    {
        if !crate::elevated::installed() {
            return Err("Le module administrateur n'est pas installé sur cet ordinateur".into());
        }
        let (_, token) = crate::chat::auth(app)?;
        crate::elevated::admin_action(id, &token).await
    }
    #[cfg(not(windows))]
    {
        let _ = (app, id);
        Err("Indisponible".into())
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn app_names() {
        assert!(super::valid_app("WINWORD.EXE"));
        assert!(super::valid_app("Code (2).exe"));
        assert!(!super::valid_app("svchost.exe"));
        assert!(!super::valid_app("..\\evil.exe"));
        assert!(!super::valid_app("notepad"));
    }
}
