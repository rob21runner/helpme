//! Robustesse : Help Me doit toujours tourner, même après une panne.
//!
//! - **Surveillant** : le programme lancé par Windows ne fait qu'une chose, lancer l'agent (`--agent`) et le relancer
//!   s'il s'arrête autrement que par une sortie voulue (menu « Quitter », mise à jour, fin de session Windows).
//! - **Blocage** : si le fil principal ou la page de la bouée ne répond plus, l'agent s'arrête pour être relancé.
//! - **Isolement** : une erreur dans une tâche de fond n'arrête que cette tâche, qui est reprise.
//! - **Journal** : %LOCALAPPDATA%\fr.helpme.agent\logs\agent.log, événements techniques seulement, 1 Mo au plus.
use std::io::Write as _;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Argument du processus qui fait vraiment tourner l'agent.
pub const CHILD_FLAG: &str = "--agent";
/// Code de sortie d'un agent bloqué, arrêté exprès pour être relancé.
const EXIT_HUNG: u32 = 70;
/// Code que Windows donne aux programmes qu'il ferme en fin de session.
const EXIT_LOGOFF: i32 = 0x4001_0004;

// ------------------------------------------------------------------ verrous
/// Verrou toujours utilisable : si une tâche a échoué en le tenant, les autres continuent quand même.
pub trait LockExt<T> {
    fn locked(&self) -> MutexGuard<'_, T>;
}

impl<T> LockExt<T> for Mutex<T> {
    fn locked(&self) -> MutexGuard<'_, T> {
        self.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// Exécute `f` à la fin du bloc, quelle qu'en soit la sortie (retour, erreur, panique).
pub struct Finally<F: FnMut()>(pub F);
impl<F: FnMut()> Drop for Finally<F> {
    fn drop(&mut self) {
        (self.0)()
    }
}

// ------------------------------------------------------------------ journal
struct FileLog(PathBuf);

impl log::Log for FileLog {
    fn enabled(&self, m: &log::Metadata) -> bool {
        // nos messages à partir de « info » ; ceux des bibliothèques seulement si quelque chose ne va pas
        m.level() <= if m.target().starts_with("helpme") { log::Level::Info } else { log::Level::Error }
    }

    fn log(&self, r: &log::Record) {
        if !self.enabled(r.metadata()) {
            return;
        }
        if std::fs::metadata(&self.0).map(|m| m.len() > 1_000_000).unwrap_or(false) {
            let _ = std::fs::rename(&self.0, self.0.with_extension("old.log"));
        }
        let line = format!("{} {} [{}] {}\n", chrono::Local::now().format("%Y-%m-%d %H:%M:%S"), r.level(), std::process::id(), r.args());
        if cfg!(debug_assertions) {
            eprint!("{line}");
        }
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&self.0) {
            let _ = f.write_all(line.as_bytes());
        }
    }

    fn flush(&self) {}
}

/// Ouvre le journal et y inscrit toute erreur imprévue (panique) avec l'endroit du code.
pub fn init_log() {
    let Some(base) = std::env::var_os("LOCALAPPDATA") else { return };
    let dir = PathBuf::from(base).join("fr.helpme.agent").join("logs");
    let _ = std::fs::create_dir_all(&dir);
    if log::set_boxed_logger(Box::new(FileLog(dir.join("agent.log")))).is_ok() {
        log::set_max_level(log::LevelFilter::Info);
    }
    std::panic::set_hook(Box::new(|info| {
        let what = info
            .payload()
            .downcast_ref::<&str>()
            .map(|s| s.to_string())
            .or_else(|| info.payload().downcast_ref::<String>().cloned())
            .unwrap_or_default();
        let place = info.location().map(|l| format!("{}:{}", l.file(), l.line())).unwrap_or_default();
        log::error!("erreur imprévue ({}) à {place} : {what}", std::thread::current().name().unwrap_or("?"));
    }));
}

// ------------------------------------------------------------------ surveillant
/// Attente avant de relancer : presque tout de suite la première fois, puis de plus en plus espacée si l'agent
/// retombe aussitôt (sans jamais abandonner).
fn restart_delay(failures: u32) -> Duration {
    Duration::from_secs(match failures {
        0 | 1 => 2,
        2 => 5,
        3 => 15,
        4 => 60,
        _ => 300,
    })
}

fn wanted_exit(code: Option<i32>) -> bool {
    matches!(code, Some(0) | Some(EXIT_LOGOFF))
}

/// Processus lancé par Windows : fait tourner l'agent et le relance s'il tombe.
pub fn supervise(args: &[String]) {
    use windows::Win32::System::Diagnostics::Debug::{SetErrorMode, SEM_FAILCRITICALERRORS, SEM_NOGPFAULTERRORBOX};
    use windows::Win32::UI::WindowsAndMessaging::AllowSetForegroundWindow;
    // Réglage hérité par l'agent : pas de fenêtre « a cessé de fonctionner », qui retarderait la relance.
    unsafe { SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX) };
    init_log();
    let Ok(exe) = std::env::current_exe() else { return crate::run() };
    let mut failures = 0u32;
    loop {
        let started = Instant::now();
        match Command::new(&exe).arg(CHILD_FLAG).args(args).spawn() {
            Ok(mut child) => {
                // la fenêtre d'installation doit pouvoir passer au premier plan
                let _ = unsafe { AllowSetForegroundWindow(child.id()) };
                match child.wait() {
                    Ok(s) if wanted_exit(s.code()) => return,
                    Ok(s) => log::error!("l'agent s'est arrêté tout seul ({s}), relance"),
                    Err(e) => log::error!("surveillance de l'agent : {e}"),
                }
            }
            Err(e) => {
                if !exe.exists() {
                    return; // désinstallé
                }
                log::error!("lancement de l'agent impossible : {e}");
            }
        }
        failures = if started.elapsed() > Duration::from_secs(600) { 1 } else { failures + 1 };
        std::thread::sleep(restart_delay(failures));
    }
}

/// Arrête net l'agent bloqué ; le surveillant le relance. (Pas de sortie « propre » : elle attendrait le fil bloqué.)
pub fn restart_hung(why: &str) -> ! {
    use windows::Win32::System::Threading::{GetCurrentProcess, TerminateProcess};
    log::error!("{why} : l'agent est relancé");
    unsafe {
        let _ = TerminateProcess(GetCurrentProcess(), EXIT_HUNG);
    }
    std::process::abort()
}

// ------------------------------------------------------------------ tâches de fond
/// Tâche de fond reprise si elle échoue (panique). Elle s'arrête seulement quand elle se termine d'elle-même.
pub fn spawn_task<F, Fut>(name: &'static str, make: F)
where
    F: Fn() -> Fut + Send + 'static,
    Fut: std::future::Future<Output = ()> + Send + 'static,
{
    tauri::async_runtime::spawn(async move {
        while let Err(e) = tauri::async_runtime::spawn(make()).await {
            log::error!("tâche « {name} » reprise après une erreur : {e}");
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
    });
}

/// Fil qui répète `tick` toutes les `every`, même si un passage échoue.
pub fn spawn_ticker(name: &'static str, every: Duration, mut tick: impl FnMut() + Send + 'static) {
    let r = std::thread::Builder::new().name(name.into()).spawn(move || loop {
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(&mut tick)); // déjà noté dans le journal
        std::thread::sleep(every);
    });
    if let Err(e) = r {
        log::error!("fil « {name} » impossible : {e}");
    }
}

/// Résultat de `f`, ou None si elle échoue ou dépasse le délai (elle finit alors toute seule de son côté).
pub fn within<T: Send + 'static>(limit: Duration, f: impl FnOnce() -> T + Send + 'static) -> Option<T> {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::Builder::new().spawn(move || { let _ = tx.send(f()); }).ok()?;
    rx.recv_timeout(limit).ok()
}

// ------------------------------------------------------------------ détection des blocages
/// Compteur de passages sans signe de vie. On compte des passages et non des secondes : pendant la veille de
/// l'ordinateur, rien ne passe, et l'agent n'est donc pas cru bloqué au réveil.
pub struct Pulse {
    missed: AtomicU32,
    limit: u32,
}

impl Pulse {
    pub const fn new(limit: u32) -> Self {
        Self { missed: AtomicU32::new(0), limit }
    }
    pub fn alive(&self) {
        self.missed.store(0, Ordering::SeqCst);
    }
    /// Un passage de plus sans nouvelles ; vrai si la limite est atteinte.
    pub fn miss(&self) -> bool {
        self.missed.fetch_add(1, Ordering::SeqCst) + 1 >= self.limit
    }
}

// ------------------------------------------------------------------ démarrage avec Windows
/// La personne (ou un réglage de Windows) a-t-elle désactivé Help Me dans « Applications de démarrage » ?
fn startup_disabled_by_user(name: &str) -> bool {
    use windows::core::HSTRING;
    use windows::Win32::System::Registry::{RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_BINARY};
    let mut data = [0u8; 12];
    let mut len = data.len() as u32;
    let r = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            &HSTRING::from(r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"),
            &HSTRING::from(name),
            RRF_RT_REG_BINARY,
            None,
            Some(data.as_mut_ptr() as *mut _),
            Some(&mut len),
        )
    };
    r.is_ok() && len > 0 && disabled_flag(data[0])
}

/// Premier octet impair = désactivé (03, 07…), pair = activé (02, 06…).
fn disabled_flag(b: u8) -> bool {
    b & 1 == 1
}

/// Vérifié à chaque démarrage : l'entrée peut avoir été effacée (logiciel de « nettoyage ») ou pointer vers un ancien
/// emplacement. Un choix explicite de la personne dans les réglages de Windows est respecté.
pub fn ensure_autostart(app: &tauri::AppHandle) {
    use tauri_plugin_autostart::ManagerExt;
    if cfg!(debug_assertions) {
        return;
    }
    if startup_disabled_by_user(&app.package_info().name) {
        log::warn!("démarrage automatique désactivé dans les réglages de Windows : on n'y touche pas");
        return;
    }
    if let Err(e) = app.autolaunch().enable() {
        log::error!("démarrage automatique impossible à activer : {e}");
    }
}

// ------------------------------------------------------------------ mise à jour
/// Lancé depuis une copie temporaire du programme : installe la mise à jour, puis s'assure que l'agent tourne.
/// Sans lui, une installation bloquée (antivirus, disque plein) laisserait l'ordinateur sans Help Me jusqu'au
/// prochain démarrage.
pub fn install_update(installer: &str, agent_exe: &str) {
    init_log();
    std::thread::sleep(Duration::from_secs(1)); // l'agent finit de se fermer
    match Command::new(installer).args(["/S", "/UPDATE", "/R"]).status() {
        Ok(s) if s.success() => log::info!("mise à jour installée"),
        Ok(s) => log::error!("installation de la mise à jour : {s}"),
        Err(e) => log::error!("installation de la mise à jour impossible : {e}"),
    }
    std::thread::sleep(Duration::from_secs(10));
    if !running("helpme-agent.exe") {
        log::warn!("l'agent n'a pas été relancé par l'installation : on le relance");
        if let Err(e) = Command::new(agent_exe).spawn() {
            log::error!("relance impossible : {e}");
        }
    }
}

fn running(name: &str) -> bool {
    let Ok(mut sys) = sysinfo::System::new() else { return false };
    sys.refresh_processes(sysinfo::ProcessesToUpdate::All, true);
    let found = sys.processes().values().any(|p| p.name().eq_ignore_ascii_case(name));
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_wanted_exits_stop_the_supervisor() {
        assert!(wanted_exit(Some(0)));
        assert!(wanted_exit(Some(EXIT_LOGOFF)));
        for code in [Some(1), Some(101), Some(EXIT_HUNG as i32), Some(0xC000_0005u32 as i32), None] {
            assert!(!wanted_exit(code), "{code:?}");
        }
        assert!(restart_delay(1) < restart_delay(3));
        assert_eq!(restart_delay(5), restart_delay(5000));
    }

    #[test]
    fn a_failed_task_does_not_block_the_others() {
        let m = std::sync::Arc::new(Mutex::new(1));
        let m2 = m.clone();
        let _ = std::thread::spawn(move || { let _g = m2.lock().unwrap(); panic!("test") }).join();
        assert!(m.lock().is_err(), "verrou empoisonné");
        assert_eq!(*m.locked(), 1);
    }

    #[test]
    fn slow_or_failing_work_is_abandoned() {
        assert_eq!(within(Duration::from_secs(5), || 7), Some(7));
        assert_eq!(within(Duration::from_millis(50), || std::thread::sleep(Duration::from_secs(2))), None);
        assert_eq!(within(Duration::from_secs(5), || -> u8 { panic!("test") }), None);
    }

    #[test]
    fn pulse_and_startup_flag() {
        let p = Pulse::new(3);
        assert!(!p.miss() && !p.miss());
        p.alive();
        assert!(!p.miss() && !p.miss() && p.miss());
        assert!(!disabled_flag(0x02) && !disabled_flag(0x06) && disabled_flag(0x03) && disabled_flag(0x07));
    }
}
