//! Module administrateur (facultatif) : voir et utiliser les fenêtres administrateur pendant une aide.
//!
//! Sans lui, l'aidant ne voit qu'un écran figé quand Windows demande « Voulez-vous autoriser cette
//! application… » (bureau sécurisé UAC), et ne peut pas cliquer dans un programme lancé en administrateur.
//!
//! Trois rôles, tous dans le même exécutable :
//! - **service** (`--service`, compte SYSTEM, installé une fois avec l'accord de la personne aidée) :
//!   attend les demandes de l'agent sur un canal nommé. Il ne fait rien tant que **le serveur ne confirme
//!   pas** qu'une prise de contrôle acceptée est en cours sur cet appareil, puis revérifie toutes les
//!   15 secondes. Un programme malveillant local ne peut donc pas s'en servir pour obtenir des droits.
//! - **assistant** (`--desktop-helper`, lancé par le service dans la session de l'utilisateur) : suit le
//!   bureau actif (normal ou sécurisé), y injecte souris/clavier et, sur le bureau sécurisé, envoie des
//!   images de l'écran (l'agent normal ne peut pas le capturer).
//! - **client** (dans l'agent) : pendant une session acceptée, se connecte au service puis à l'assistant.
#![cfg(windows)]

use std::io::Write as _;
use std::sync::Mutex;
use std::time::{Duration, Instant};

use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader as TokioBufReader};
use tokio::net::windows::named_pipe::{ClientOptions, NamedPipeServer, ServerOptions};
use tokio::sync::{mpsc, oneshot};
use windows::core::{HSTRING, PCWSTR, PWSTR};
use windows::Win32::Foundation::{CloseHandle, HANDLE, HLOCAL, LocalFree};
use windows::Win32::Security::Authorization::{ConvertStringSecurityDescriptorToSecurityDescriptorW, SDDL_REVISION_1};
use windows::Win32::Security::{
    DuplicateTokenEx, SetTokenInformation, PSECURITY_DESCRIPTOR, SECURITY_ATTRIBUTES, SecurityImpersonation,
    TokenPrimary, TokenSessionId, TOKEN_ALL_ACCESS,
};
use windows::Win32::System::RemoteDesktop::WTSGetActiveConsoleSessionId;
use windows::Win32::System::Threading::{
    CreateProcessAsUserW, GetCurrentProcess, GetExitCodeProcess, OpenProcessToken, TerminateProcess,
    WaitForSingleObject, CREATE_NO_WINDOW, PROCESS_INFORMATION, STARTUPINFOW,
};

use crate::input::{self, InputEvent};
use crate::resilience::{Finally, LockExt};

pub const SERVICE_NAME: &str = "HelpMeElevation";
const SERVICE_DISPLAY: &str = "Help Me – module administrateur";
const SERVICE_PIPE: &str = r"\\.\pipe\helpme-elevation";
/// SYSTEM : tout ; utilisateurs connectés localement (IU) : lire/écrire. Aucun accès réseau.
const PIPE_SDDL: &str = "D:P(A;;GA;;;SY)(A;;GRGW;;;IU)";
const RECHECK: Duration = Duration::from_secs(15);

fn server_url() -> String {
    // Jamais de variable d'environnement ici : le service ne fait confiance qu'au serveur gravé à la compilation.
    option_env!("HELPME_SERVER_URL").unwrap_or("http://127.0.0.1:8077").trim_end_matches('/').to_owned()
}

fn program_dir() -> std::path::PathBuf {
    let base = std::env::var_os("ProgramFiles").unwrap_or_else(|| "C:\\Program Files".into());
    std::path::Path::new(&base).join("Help Me")
}

fn data_dir() -> std::path::PathBuf {
    let base = std::env::var_os("ProgramData").unwrap_or_else(|| "C:\\ProgramData".into());
    std::path::Path::new(&base).join("Help Me")
}

/// Petit journal du service (C:\ProgramData\Help Me\service.log, 1 Mo max).
fn slog(msg: impl AsRef<str>) {
    let dir = data_dir();
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.join("service.log");
    if std::fs::metadata(&path).map(|m| m.len() > 1_000_000).unwrap_or(false) {
        let _ = std::fs::rename(&path, dir.join("service.old.log"));
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{} {}", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"), msg.as_ref());
    }
}

/// Canal nommé réservé à SYSTEM et aux utilisateurs connectés localement.
fn secure_pipe(name: &str, first: bool, max: usize) -> std::io::Result<NamedPipeServer> {
    unsafe {
        let mut sd = PSECURITY_DESCRIPTOR::default();
        ConvertStringSecurityDescriptorToSecurityDescriptorW(&HSTRING::from(PIPE_SDDL), SDDL_REVISION_1, &mut sd, None)
            .map_err(std::io::Error::other)?;
        let mut sa = SECURITY_ATTRIBUTES {
            nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: sd.0,
            bInheritHandle: false.into(),
        };
        let res = ServerOptions::new()
            .first_pipe_instance(first)
            .reject_remote_clients(true)
            .max_instances(max)
            .create_with_security_attributes_raw(name, &mut sa as *mut _ as *mut _);
        let _ = LocalFree(Some(HLOCAL(sd.0)));
        res
    }
}

// =====================================================================================================
// Service Windows
// =====================================================================================================

windows_service::define_windows_service!(ffi_service_main, service_main);

pub fn run_service() {
    if let Err(e) = windows_service::service_dispatcher::start(SERVICE_NAME, ffi_service_main) {
        eprintln!("à lancer par Windows (service) : {e}");
    }
}

fn service_main(_args: Vec<std::ffi::OsString>) {
    use windows_service::service::*;
    use windows_service::service_control_handler::{self, ServiceControlHandlerResult};

    let (stop_tx, stop_rx) = std::sync::mpsc::channel::<()>();
    let handler = move |ev| match ev {
        ServiceControl::Stop | ServiceControl::Shutdown => {
            let _ = stop_tx.send(());
            ServiceControlHandlerResult::NoError
        }
        ServiceControl::Interrogate => ServiceControlHandlerResult::NoError,
        _ => ServiceControlHandlerResult::NotImplemented,
    };
    let Ok(status) = service_control_handler::register(SERVICE_NAME, handler) else { return };
    let set = |state, accept| {
        let _ = status.set_service_status(ServiceStatus {
            service_type: ServiceType::OWN_PROCESS,
            current_state: state,
            controls_accepted: accept,
            exit_code: ServiceExitCode::Win32(0),
            checkpoint: 0,
            wait_hint: Duration::from_secs(5),
            process_id: None,
        });
    };
    set(ServiceState::Running, ServiceControlAccept::STOP | ServiceControlAccept::SHUTDOWN);
    slog(format!("service {} démarré", env!("CARGO_PKG_VERSION")));

    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("runtime");
    rt.spawn(service_update_loop());
    rt.spawn(async {
        loop {
            if let Err(e) = accept_loop().await {
                slog(format!("canal : {e}"));
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
        }
    });
    // attend l'arrêt demandé par Windows
    rt.block_on(async {
        let _ = tokio::task::spawn_blocking(move || stop_rx.recv()).await;
    });
    slog("service arrêté");
    set(ServiceState::Stopped, ServiceControlAccept::empty());
}

async fn accept_loop() -> std::io::Result<()> {
    // Première instance : refuse de démarrer si un autre programme occupe déjà ce nom. Les suivantes sont créées avant
    // de traiter la demande, pour que le canal existe toujours (une réparation reste possible pendant une aide).
    let mut pipe = secure_pipe(SERVICE_PIPE, true, 8)?;
    loop {
        let connected = pipe.connect().await;
        let next = loop {
            match secure_pipe(SERVICE_PIPE, false, 8) {
                Ok(p) => break p,
                Err(_) => tokio::time::sleep(Duration::from_secs(1)).await, // 8 demandes en cours : on attend une place
            }
        };
        let pipe = std::mem::replace(&mut pipe, next);
        if connected.is_err() {
            continue; // le client est déjà reparti : la nouvelle instance prend la suite
        }
        tokio::spawn(async move {
            if let Err(e) = handle_client(pipe).await {
                slog(format!("demande refusée : {e:#}"));
            }
        });
    }
}

/// Une seule aide à la fois.
static HELPER_RUNNING: Mutex<bool> = Mutex::new(false);

fn helper_running() -> bool {
    *HELPER_RUNNING.locked()
}

#[derive(Deserialize)]
struct StartRequest {
    session: String,
    token: String,
}

async fn session_active(session: &str, token: &str) -> bool {
    let url = format!("{}/api/agent/control/{}", server_url(), session);
    match crate::net::client().get(url).bearer_auth(token).send().await {
        Ok(r) => r.status().is_success(),
        Err(_) => false,
    }
}

async fn handle_client(pipe: NamedPipeServer) -> anyhow::Result<()> {
    let (read, mut write) = tokio::io::split(pipe);
    let mut lines = TokioBufReader::new(read).lines();
    let line = tokio::time::timeout(Duration::from_secs(10), lines.next_line()).await??.unwrap_or_default();
    let raw: Value = serde_json::from_str(&line)?;
    if raw.get("action").is_some() {
        let reply = handle_admin_action(&raw).await;
        write.write_all(format!("{reply}\n").as_bytes()).await?;
        return Ok(());
    }
    let req: StartRequest = serde_json::from_value(raw)?;
    if req.session.len() > 64 || !req.session.chars().all(|c| c.is_ascii_alphanumeric()) {
        anyhow::bail!("identifiant de session invalide");
    }

    let reply = |v: Value| format!("{v}\n");
    if !session_active(&req.session, &req.token).await {
        write.write_all(reply(json!({"error": "no_session"})).as_bytes()).await?;
        anyhow::bail!("aucune prise de contrôle acceptée pour la session {}", req.session);
    }
    let already = {
        let mut running = HELPER_RUNNING.locked();
        std::mem::replace(&mut *running, true)
    };
    if already {
        write.write_all(reply(json!({"error": "busy"})).as_bytes()).await?;
        anyhow::bail!("assistant déjà lancé");
    }
    let _done = Finally(|| *HELPER_RUNNING.locked() = false);
    run_helper_for(&req, &mut write, &mut lines).await
}

/// Réparation qui demande des droits administrateur. Le service n'exécute que ce qu'il connaît, et seulement si le
/// serveur confirme qu'une réparation de ce type est en cours pour cet appareil (demandée par son aidant).
async fn handle_admin_action(raw: &Value) -> Value {
    let id = raw["action"].as_str().unwrap_or_default();
    let token = raw["token"].as_str().unwrap_or_default();
    if id.is_empty() || id.len() > 64 || !id.chars().all(|c| c.is_ascii_alphanumeric()) {
        return json!({"ok": false, "message": "Demande invalide"});
    }
    let url = format!("{}/api/agent/actions/{}", server_url(), id);
    let confirmed = match crate::net::client().get(url).bearer_auth(token).send().await {
        Ok(r) if r.status().is_success() => r.json::<Value>().await.unwrap_or_default(),
        _ => Value::Null,
    };
    match confirmed["kind"].as_str() {
        Some("restart_spooler") => {
            slog(format!("réparation {id} : redémarrage du spouleur d'impression"));
            match tokio::task::spawn_blocking(restart_spooler).await {
                Ok(Ok(())) => json!({"ok": true, "message": "Impression débloquée"}),
                Ok(Err(e)) => json!({"ok": false, "message": format!("Spouleur : {e}")}),
                Err(e) => json!({"ok": false, "message": e.to_string()}),
            }
        }
        Some("flush_dns") => {
            slog(format!("réparation {id} : vidage du cache DNS"));
            let ok = std::process::Command::new("ipconfig")
                .arg("/flushdns")
                .output()
                .map(|o| o.status.success())
                .unwrap_or(false);
            if ok { json!({"ok": true, "message": "Cache DNS vidé"}) } else { json!({"ok": false, "message": "ipconfig a échoué"}) }
        }
        _ => {
            slog(format!("réparation {id} refusée : non confirmée par le serveur"));
            json!({"ok": false, "message": "Réparation non confirmée par le serveur"})
        }
    }
}

/// Arrête le spouleur, vide la file d'attente coincée, puis le relance.
fn restart_spooler() -> anyhow::Result<()> {
    use windows_service::service::{ServiceAccess, ServiceState};
    use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};
    let manager = ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT)?;
    let svc = manager.open_service("Spooler", ServiceAccess::QUERY_STATUS | ServiceAccess::STOP | ServiceAccess::START)?;
    if svc.query_status()?.current_state != ServiceState::Stopped {
        let _ = svc.stop();
        for _ in 0..40 {
            if svc.query_status()?.current_state == ServiceState::Stopped {
                break;
            }
            std::thread::sleep(Duration::from_millis(250));
        }
    }
    let queue = std::path::Path::new(&std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into()))
        .join(r"System32\spool\PRINTERS");
    if let Ok(entries) = std::fs::read_dir(&queue) {
        for e in entries.flatten() {
            let _ = std::fs::remove_file(e.path());
        }
    }
    svc.start(&[] as &[&std::ffi::OsStr])?;
    Ok(())
}

/// Côté agent : demande au service une réparation administrateur.
pub async fn admin_action(id: &str, token: &str) -> Result<String, String> {
    let pipe = ClientOptions::new().open(SERVICE_PIPE).map_err(|_| "Le module administrateur ne répond pas".to_string())?;
    let (read, mut write) = tokio::io::split(pipe);
    write
        .write_all(format!("{}\n", json!({"action": id, "token": token})).as_bytes())
        .await
        .map_err(|e| e.to_string())?;
    let mut lines = TokioBufReader::new(read).lines();
    let line = tokio::time::timeout(Duration::from_secs(60), lines.next_line())
        .await
        .map_err(|_| "Délai dépassé".to_string())?
        .map_err(|e| e.to_string())?
        .unwrap_or_default();
    let v: Value = serde_json::from_str(&line).map_err(|_| "Réponse illisible du module administrateur".to_string())?;
    let msg = v["message"].as_str().unwrap_or_default().to_owned();
    if v["ok"] == true { Ok(msg) } else { Err(msg) }
}

async fn run_helper_for(
    req: &StartRequest,
    write: &mut (impl tokio::io::AsyncWrite + Unpin),
    lines: &mut tokio::io::Lines<TokioBufReader<tokio::io::ReadHalf<NamedPipeServer>>>,
) -> anyhow::Result<()> {
    let pipe_name = format!(r"\\.\pipe\helpme-desktop-{}", random_hex());
    let exe = std::env::current_exe()?;
    let cmd = format!("\"{}\" --desktop-helper {}", exe.display(), pipe_name);
    let process = spawn_in_console_session(&cmd)?;
    slog(format!("assistant lancé pour la session {}", req.session));
    write.write_all(format!("{}\n", json!({"pipe": pipe_name})).as_bytes()).await?;

    // Tant que : le client reste connecté, l'assistant tourne et le serveur confirme la session.
    let mut tick = tokio::time::interval(RECHECK);
    tick.tick().await;
    let reason = loop {
        tokio::select! {
            l = lines.next_line() => if !matches!(l, Ok(Some(_))) { break "agent déconnecté" },
            _ = tick.tick() => {
                if !session_active(&req.session, &req.token).await { break "session terminée" }
                if unsafe { WaitForSingleObject(process.0, 0) }.0 == 0 { break "assistant arrêté" }
            }
        }
    };
    unsafe {
        let _ = TerminateProcess(process.0, 0);
    }
    slog(format!("assistant arrêté ({reason})"));
    Ok(())
}

/// Poignée de processus fermée automatiquement.
struct Process(HANDLE);
unsafe impl Send for Process {}
unsafe impl Sync for Process {}
impl Drop for Process {
    fn drop(&mut self) {
        unsafe {
            let _ = CloseHandle(self.0);
        }
    }
}

fn random_hex() -> String {
    use std::hash::{BuildHasher, Hasher};
    let mut out = String::new();
    for i in 0..2 {
        let mut h = std::collections::hash_map::RandomState::new().build_hasher();
        h.write_u128(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos());
        h.write_u32(std::process::id() + i);
        out.push_str(&format!("{:016x}", h.finish()));
    }
    out
}

/// Lance l'assistant dans la session de la personne connectée, avec les droits SYSTEM du service.
fn spawn_in_console_session(cmdline: &str) -> anyhow::Result<Process> {
    unsafe {
        let session = WTSGetActiveConsoleSessionId();
        if session == u32::MAX {
            anyhow::bail!("personne n'est connecté");
        }
        let mut token = HANDLE::default();
        OpenProcessToken(GetCurrentProcess(), TOKEN_ALL_ACCESS, &mut token)?;
        let token = Process(token);
        let mut primary = HANDLE::default();
        DuplicateTokenEx(token.0, TOKEN_ALL_ACCESS, None, SecurityImpersonation, TokenPrimary, &mut primary)?;
        let primary = Process(primary);
        SetTokenInformation(primary.0, TokenSessionId, &session as *const u32 as *const _, 4)?;

        let mut desktop: Vec<u16> = "winsta0\\default\0".encode_utf16().collect();
        let si = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            lpDesktop: PWSTR(desktop.as_mut_ptr()),
            ..Default::default()
        };
        let mut cmd: Vec<u16> = cmdline.encode_utf16().chain(std::iter::once(0)).collect();
        let mut pi = PROCESS_INFORMATION::default();
        CreateProcessAsUserW(
            Some(primary.0),
            PCWSTR::null(),
            Some(PWSTR(cmd.as_mut_ptr())),
            None,
            None,
            false,
            CREATE_NO_WINDOW,
            None,
            PCWSTR::null(),
            &si,
            &mut pi,
        )?;
        let _ = CloseHandle(pi.hThread);
        Ok(Process(pi.hProcess))
    }
}

/// Mise à jour du service lui-même : même signature que les installeurs, vérifiée avant de remplacer quoi
/// que ce soit. Le nouveau programme prend le relais au redémarrage du service (relance automatique).
async fn service_update_loop() {
    tokio::time::sleep(Duration::from_secs(300)).await;
    loop {
        match service_update_once().await {
            Ok(true) => {
                slog("mise à jour installée, redémarrage du service");
                std::process::exit(1); // Windows relance le service (actions de récupération)
            }
            Ok(false) => {}
            Err(e) => slog(format!("mise à jour : {e:#}")),
        }
        tokio::time::sleep(Duration::from_secs(6 * 3600)).await;
    }
}

async fn service_update_once() -> anyhow::Result<bool> {
    #[derive(Deserialize)]
    struct Offer {
        version: String,
        signature: String,
        size: u64,
    }
    let current = env!("CARGO_PKG_VERSION");
    let client = crate::net::public_client(); // suit un changement d'adresse : la signature fait foi, pas le serveur
    let base = server_url();
    let r = client.get(format!("{base}/api/agent/update/service?version={current}")).send().await?;
    if r.status() == reqwest::StatusCode::NO_CONTENT {
        return Ok(false);
    }
    let offer: Offer = r.error_for_status()?.json().await?;
    if !crate::update::is_newer(&offer.version, current) || offer.size > 100 * 1024 * 1024 {
        return Ok(false);
    }
    while helper_running() {
        tokio::time::sleep(Duration::from_secs(60)).await;
    }
    let data = client
        .get(format!("{base}/api/agent/update/service/download"))
        .timeout(Duration::from_secs(600))
        .send()
        .await?
        .error_for_status()?
        .bytes()
        .await?;
    crate::update::verify(&data, &offer.signature, &offer.version)?;
    let exe = std::env::current_exe()?;
    let old = exe.with_extension("old.exe");
    let _ = std::fs::remove_file(&old);
    std::fs::rename(&exe, &old)?; // un programme en cours d'exécution peut être renommé
    if let Err(e) = std::fs::write(&exe, &data) {
        let _ = std::fs::rename(&old, &exe);
        return Err(e.into());
    }
    Ok(true)
}

// =====================================================================================================
// Installation (lancée avec l'accord UAC de la personne aidée)
// =====================================================================================================

/// `--install-service` : copie le programme dans Program Files et enregistre le service.
pub fn install() -> i32 {
    match install_inner() {
        Ok(()) => 0,
        Err(e) => {
            slog(format!("installation impossible : {e:#}"));
            1
        }
    }
}

fn install_inner() -> anyhow::Result<()> {
    use windows_service::service::*;
    use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};

    let manager = ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT | ServiceManagerAccess::CREATE_SERVICE)?;
    let dir = program_dir();
    std::fs::create_dir_all(&dir)?;
    let dest = dir.join("helpme-elevation.exe");

    // service déjà là : on l'arrête avant de remplacer le programme
    if let Ok(svc) = manager.open_service(SERVICE_NAME, ServiceAccess::STOP | ServiceAccess::QUERY_STATUS | ServiceAccess::DELETE) {
        let _ = svc.stop();
        for _ in 0..50 {
            if svc.query_status().map(|s| s.current_state == ServiceState::Stopped).unwrap_or(true) {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        svc.delete()?;
        drop(svc);
        std::thread::sleep(Duration::from_millis(500));
    }
    let _ = std::fs::remove_file(dest.with_extension("old.exe"));
    std::fs::copy(std::env::current_exe()?, &dest)?;

    let info = ServiceInfo {
        name: SERVICE_NAME.into(),
        display_name: SERVICE_DISPLAY.into(),
        service_type: ServiceType::OWN_PROCESS,
        start_type: ServiceStartType::AutoStart,
        error_control: ServiceErrorControl::Normal,
        executable_path: dest,
        launch_arguments: vec!["--service".into()],
        dependencies: vec![],
        account_name: None, // LocalSystem
        account_password: None,
    };
    let svc = manager.create_service(&info, ServiceAccess::START | ServiceAccess::CHANGE_CONFIG)?;
    let _ = svc.set_description("Permet à votre proche de vous aider avec les fenêtres administrateur, \
        uniquement pendant une aide que vous avez acceptée.");
    let restart = ServiceAction { action_type: ServiceActionType::Restart, delay: Duration::from_secs(5) };
    let _ = svc.update_failure_actions(ServiceFailureActions {
        reset_period: ServiceFailureResetPeriod::After(Duration::from_secs(3600)),
        reboot_msg: None,
        command: None,
        actions: Some(vec![restart.clone(), restart.clone(), restart]),
    });
    let _ = svc.set_failure_actions_on_non_crash_failures(true);
    svc.start::<&str>(&[])?;
    slog("module administrateur installé");
    Ok(())
}

/// `--uninstall-service` (désinstallation de Help Me).
pub fn uninstall() -> i32 {
    use windows_service::service::*;
    use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};
    let Ok(manager) = ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT) else { return 1 };
    if let Ok(svc) = manager.open_service(SERVICE_NAME, ServiceAccess::STOP | ServiceAccess::QUERY_STATUS | ServiceAccess::DELETE) {
        let _ = svc.stop();
        for _ in 0..50 {
            if svc.query_status().map(|s| s.current_state == ServiceState::Stopped).unwrap_or(true) {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let _ = svc.delete();
    }
    std::thread::sleep(Duration::from_millis(500));
    let _ = std::fs::remove_dir_all(program_dir());
    0
}

pub fn installed() -> bool {
    use windows_service::service::ServiceAccess;
    use windows_service::service_manager::{ServiceManager, ServiceManagerAccess};
    ServiceManager::local_computer(None::<&str>, ServiceManagerAccess::CONNECT)
        .and_then(|m| m.open_service(SERVICE_NAME, ServiceAccess::QUERY_STATUS))
        .is_ok()
}

/// Demande l'installation : Windows affiche sa fenêtre « Voulez-vous autoriser… » à la personne aidée.
pub fn request_install() -> bool {
    use windows::Win32::UI::Shell::{ShellExecuteExW, SEE_MASK_NOCLOSEPROCESS, SHELLEXECUTEINFOW};
    use windows::Win32::UI::WindowsAndMessaging::SW_HIDE;
    let Ok(exe) = std::env::current_exe() else { return false };
    let file = HSTRING::from(exe.as_os_str());
    let verb = HSTRING::from("runas");
    let params = HSTRING::from("--install-service");
    unsafe {
        let mut info = SHELLEXECUTEINFOW {
            cbSize: std::mem::size_of::<SHELLEXECUTEINFOW>() as u32,
            fMask: SEE_MASK_NOCLOSEPROCESS,
            lpVerb: PCWSTR(verb.as_ptr()),
            lpFile: PCWSTR(file.as_ptr()),
            lpParameters: PCWSTR(params.as_ptr()),
            nShow: SW_HIDE.0,
            ..Default::default()
        };
        if ShellExecuteExW(&mut info).is_err() || info.hProcess.is_invalid() {
            return false; // refusé ou annulé
        }
        let process = Process(info.hProcess);
        WaitForSingleObject(process.0, 120_000);
        let mut code = 1u32;
        let _ = GetExitCodeProcess(process.0, &mut code);
        code == 0
    }
}

// =====================================================================================================
// Assistant (SYSTEM, dans la session de l'utilisateur)
// =====================================================================================================

mod desktop {
    use std::cell::Cell;

    use windows::Win32::Foundation::HANDLE;
    use windows::Win32::Graphics::Gdi::*;
    use windows::Win32::System::StationsAndDesktops::*;
    use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN};

    thread_local! {
        static CURRENT: Cell<Option<HDESK>> = const { Cell::new(None) };
    }

    /// Attache le fil d'exécution au bureau qui reçoit les entrées (« Default » ou « Winlogon » pendant l'UAC).
    /// Renvoie le nom de ce bureau.
    pub fn follow_input_desktop() -> Option<String> {
        unsafe {
            let desk = OpenInputDesktop(DESKTOP_CONTROL_FLAGS(0), false, DESKTOP_ACCESS_FLAGS(0x1FF)).ok()?;
            let mut name = [0u16; 128];
            let mut needed = 0u32;
            let ok = GetUserObjectInformationW(
                HANDLE(desk.0),
                UOI_NAME,
                Some(name.as_mut_ptr() as *mut _),
                (name.len() * 2) as u32,
                Some(&mut needed),
            )
            .is_ok();
            if SetThreadDesktop(desk).is_ok() {
                if let Some(prev) = CURRENT.with(|c| c.replace(Some(desk))) {
                    let _ = CloseDesktop(prev);
                }
            } else {
                let _ = CloseDesktop(desk);
            }
            ok.then(|| {
                let len = name.iter().position(|&c| c == 0).unwrap_or(name.len());
                String::from_utf16_lossy(&name[..len])
            })
        }
    }

    /// Capture de l'écran principal par GDI (fonctionne aussi sur le bureau sécurisé). BGRA → RGB.
    pub fn capture() -> Option<(u32, u32, Vec<u8>)> {
        unsafe {
            let (w, h) = (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN));
            if w <= 0 || h <= 0 {
                return None;
            }
            let screen = GetDC(None);
            let mem = CreateCompatibleDC(Some(screen));
            let bmp = CreateCompatibleBitmap(screen, w, h);
            let old = SelectObject(mem, bmp.into());
            let blit = BitBlt(mem, 0, 0, w, h, Some(screen), 0, 0, SRCCOPY | CAPTUREBLT).is_ok();
            let mut info = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w,
                    biHeight: -h,
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            let mut bgra = vec![0u8; (w * h * 4) as usize];
            let lines = GetDIBits(mem, bmp, 0, h as u32, Some(bgra.as_mut_ptr() as *mut _), &mut info, DIB_RGB_COLORS);
            SelectObject(mem, old);
            let _ = DeleteObject(bmp.into());
            let _ = DeleteDC(mem);
            ReleaseDC(None, screen);
            if !blit || lines == 0 {
                return None;
            }
            let rgb: Vec<u8> = bgra.chunks_exact(4).flat_map(|p| [p[2], p[1], p[0]]).collect();
            Some((w as u32, h as u32, rgb))
        }
    }
}

fn encode_jpeg(w: u32, h: u32, rgb: Vec<u8>) -> Option<Vec<u8>> {
    use image::{codecs::jpeg::JpegEncoder, imageops, ImageBuffer, Rgb};
    let img: ImageBuffer<Rgb<u8>, _> = ImageBuffer::from_raw(w, h, rgb)?;
    let img = if w > 1600 {
        imageops::resize(&img, 1600, (h as f64 * 1600.0 / w as f64) as u32, imageops::FilterType::Triangle)
    } else {
        img
    };
    let mut out = Vec::new();
    JpegEncoder::new_with_quality(&mut out, 62).encode_image(&img).ok()?;
    Some(out)
}

/// `--desktop-helper <canal>` : lancé par le service, s'arrête dès que l'agent se déconnecte.
pub fn run_helper(pipe_name: &str) {
    unsafe {
        use windows::Win32::UI::HiDpi::{SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2};
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    }
    if !pipe_name.starts_with(r"\\.\pipe\helpme-desktop-") {
        return;
    }
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("runtime");
    rt.block_on(async {
        let Ok(pipe) = secure_pipe(pipe_name, true, 1) else { return };
        if tokio::time::timeout(Duration::from_secs(15), pipe.connect()).await.is_err() {
            return;
        }
        let (read, mut write) = tokio::io::split(pipe);

        // souris/clavier : un fil dédié, attaché au bureau actif
        let (input_tx, input_rx) = std::sync::mpsc::channel::<InputEvent>();
        std::thread::spawn(move || {
            while let Ok(ev) = input_rx.recv() {
                desktop::follow_input_desktop();
                input::apply(ev);
            }
            desktop::follow_input_desktop();
            input::release_all();
        });

        // surveillance du bureau sécurisé + images
        let (out_tx, mut out_rx) = mpsc::channel::<String>(4);
        // ce module se met à jour après l'agent : il annonce ce qu'il sait faire (voir Link::typing)
        let _ = out_tx.try_send(format!("{}\n", json!({"t": "caps", "typing": true})));
        let (stop_tx, stop_rx) = std::sync::mpsc::channel::<()>();
        std::thread::spawn(move || watch_desktop(out_tx, stop_rx));

        let mut lines = TokioBufReader::new(read).lines();
        loop {
            tokio::select! {
                l = lines.next_line() => match l {
                    Ok(Some(l)) => {
                        if let Ok(ev) = serde_json::from_str::<InputEvent>(&l) {
                            let _ = input_tx.send(ev);
                        }
                    }
                    _ => break,
                },
                Some(msg) = out_rx.recv() => {
                    if write.write_all(msg.as_bytes()).await.is_err() { break }
                }
            }
        }
        let _ = stop_tx.send(());
        drop(input_tx);
        tokio::time::sleep(Duration::from_millis(200)).await;
    });
}

fn watch_desktop(out: mpsc::Sender<String>, stop: std::sync::mpsc::Receiver<()>) {
    let b64 = base64::engine::general_purpose::STANDARD;
    let mut secure = false;
    let mut last_hash = 0u64;
    let mut last_sent = Instant::now();
    loop {
        if stop.try_recv().is_ok() {
            return;
        }
        let name = desktop::follow_input_desktop().unwrap_or_default();
        let now_secure = !name.eq_ignore_ascii_case("default") && !name.is_empty();
        if now_secure != secure {
            secure = now_secure;
            last_hash = 0;
            if out.blocking_send(format!("{}\n", json!({"t": "secure", "on": secure, "desktop": name}))).is_err() {
                return;
            }
        }
        if !secure {
            std::thread::sleep(Duration::from_millis(300));
            continue;
        }
        if let Some((w, h, rgb)) = desktop::capture() {
            let hash = {
                use std::hash::{Hash, Hasher};
                let mut hs = std::collections::hash_map::DefaultHasher::new();
                rgb.iter().step_by(97).collect::<Vec<_>>().hash(&mut hs);
                hs.finish()
            };
            if hash != last_hash || last_sent.elapsed() > Duration::from_secs(2) {
                if let Some(jpeg) = encode_jpeg(w, h, rgb) {
                    last_hash = hash;
                    last_sent = Instant::now();
                    let msg = json!({"t": "frame", "w": w, "h": h, "jpeg": b64.encode(jpeg)});
                    if out.blocking_send(format!("{msg}\n")).is_err() {
                        return;
                    }
                }
            }
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

// =====================================================================================================
// Client (dans l'agent, pendant une session acceptée)
// =====================================================================================================

struct Link {
    input: mpsc::UnboundedSender<String>,
    /// Le module comprend la saisie de texte et les raccourcis (0.3.0) ; sinon l'agent les tape lui-même.
    typing: bool,
    _stop: oneshot::Sender<()>,
}

static LINK: Mutex<Option<Link>> = Mutex::new(None);

/// Souris/clavier : à l'assistant s'il est connecté (il atteint aussi les fenêtres administrateur).
/// Renvoie false si l'agent doit les appliquer lui-même.
pub fn forward_input(ev: &InputEvent) -> bool {
    let link = LINK.locked();
    if matches!(ev, InputEvent::Text { .. } | InputEvent::Shortcut { .. }) && !link.as_ref().is_some_and(|l| l.typing) {
        return false;
    }
    match (link.as_ref(), serde_json::to_string(ev)) {
        (Some(l), Ok(s)) => l.input.send(s).is_ok(),
        _ => false,
    }
}

pub fn detach() {
    *LINK.locked() = None;
}

/// Après l'accord : se connecte au module administrateur s'il est installé, et prévient la fenêtre de
/// session (« remote-elevation ») pour que l'aidant sache s'il peut l'activer.
pub fn attach(app: AppHandle, session: String, token: String) {
    tauri::async_runtime::spawn(async move {
        let ok = match connect(&app, &session, &token).await {
            Ok(()) => true,
            Err(e) => {
                log::info!("module administrateur indisponible : {e:#}");
                false
            }
        };
        let _ = app.emit_to("session", "remote-elevation", json!({"available": ok, "installed": installed()}));
    });
}

async fn connect(app: &AppHandle, session: &str, token: &str) -> anyhow::Result<()> {
    let service = ClientOptions::new().open(SERVICE_PIPE)?;
    let (sread, mut swrite) = tokio::io::split(service);
    swrite.write_all(format!("{}\n", json!({"session": session, "token": token})).as_bytes()).await?;
    let mut slines = TokioBufReader::new(sread).lines();
    let reply: Value = serde_json::from_str(
        &tokio::time::timeout(Duration::from_secs(20), slines.next_line()).await??.unwrap_or_default(),
    )?;
    let pipe_name = reply["pipe"].as_str().ok_or_else(|| anyhow::anyhow!("refus : {}", reply["error"]))?.to_owned();
    if !pipe_name.starts_with(r"\\.\pipe\helpme-desktop-") {
        anyhow::bail!("canal inattendu");
    }

    let mut helper = None;
    for _ in 0..50 {
        match ClientOptions::new().open(&pipe_name) {
            Ok(p) => {
                helper = Some(p);
                break;
            }
            Err(_) => tokio::time::sleep(Duration::from_millis(100)).await,
        }
    }
    let helper = helper.ok_or_else(|| anyhow::anyhow!("assistant injoignable"))?;
    let (hread, mut hwrite) = tokio::io::split(helper);

    let (input_tx, mut input_rx) = mpsc::unbounded_channel::<String>();
    let (stop_tx, mut stop_rx) = oneshot::channel::<()>();
    *LINK.locked() = Some(Link { input: input_tx, typing: false, _stop: stop_tx });

    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let mut hlines = TokioBufReader::new(hread).lines();
        loop {
            tokio::select! {
                _ = &mut stop_rx => break,
                Some(ev) = input_rx.recv() => {
                    if hwrite.write_all(format!("{ev}\n").as_bytes()).await.is_err() { break }
                }
                l = hlines.next_line() => match l {
                    Ok(Some(l)) => {
                        match serde_json::from_str::<Value>(&l) {
                            Ok(v) if v["t"] == "caps" => {
                                if let Some(link) = LINK.locked().as_mut() {
                                    link.typing = v["typing"] == true;
                                }
                            }
                            Ok(v) => {
                                let _ = app.emit_to("session", "remote-desktop", v);
                            }
                            Err(_) => {}
                        }
                    }
                    _ => break,
                },
            }
        }
        // garder le canal du service ouvert jusqu'ici : le fermer arrête l'assistant
        drop(swrite);
        drop(slines);
        detach();
        let _ = app.emit_to("session", "remote-desktop", json!({"t": "secure", "on": false}));
    });
    Ok(())
}
