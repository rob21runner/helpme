mod alert;
mod chat;
#[cfg(windows)]
mod clipboard;
mod config;
mod guard;
mod i18n;
#[cfg(windows)]
mod repair;
#[cfg(windows)]
mod ocr;
#[cfg(windows)]
pub mod elevated;
mod foreground;
mod input;
mod net;
mod remote;
pub mod resilience;
mod update;
mod snapshot;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sysinfo::System;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{
    AppHandle, Emitter, Listener, Manager, PhysicalPosition, PhysicalSize, RunEvent, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder, WindowEvent,
};

use config::{Config, Credentials};
use net::NetError;
use resilience::{LockExt, Pulse};

const BUBBLE: f64 = 76.0; // taille repliée (pixels logiques)
const BUBBLE_EXPANDED_W: f64 = 490.0;
const COOLDOWN: Duration = Duration::from_secs(60);
/// Durée maximale d'une demande d'aide (capture, lecture de l'écran et envoi), après quoi la bouée affiche l'échec.
const SEND_TIMEOUT: Duration = Duration::from_secs(75);
/// Options Chromium communes à toutes les fenêtres (WebView2 exige les mêmes pour toutes).
/// Doit rester identique à `additionalBrowserArgs` dans tauri.conf.json.
pub const BROWSER_ARGS: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --lang=en-US --auto-select-desktop-capture-source=creen --use-fake-ui-for-media-stream --autoplay-policy=no-user-gesture-required";

struct AppState {
    cfg: Mutex<Config>,
    creds: Mutex<Option<Credentials>>,
    active: foreground::Shared,
    last_sent: Mutex<Option<Instant>>,
    sending: AtomicBool,
    dragging: AtomicBool,
    expanded: AtomicBool,
}

fn bubble(app: &AppHandle) -> Option<WebviewWindow> {
    app.get_webview_window("bubble")
}

// ------------------------------------------------------------------ position de la bulle
/// Écran de la bulle : celui mémorisé s'il est toujours branché, sinon l'écran principal.
fn bubble_monitor(win: &WebviewWindow, cfg: &Config) -> Option<tauri::Monitor> {
    if let Some(name) = &cfg.monitor {
        if let Some(m) = win.available_monitors().ok()?.into_iter().find(|m| m.name() == Some(name)) {
            return Some(m);
        }
    }
    win.primary_monitor().ok().flatten()
}

/// La bulle est toujours collée au bord gauche ou droit de son écran ; seule sa hauteur varie.
fn place_bubble_on(win: &WebviewWindow, monitor: &tauri::Monitor, cfg: &Config, expanded: bool) {
    let (x, y, w, h) = bubble_rect(monitor, cfg, expanded);
    let _ = win.set_size(PhysicalSize::new(w as u32, h as u32));
    let _ = win.set_position(PhysicalPosition::new(x, y));
}

fn bubble_rect(monitor: &tauri::Monitor, cfg: &Config, expanded: bool) -> (i32, i32, i32, i32) {
    let wa = monitor.work_area();
    let scale = monitor.scale_factor();
    let w = ((if expanded { BUBBLE_EXPANDED_W } else { BUBBLE }) * scale).round() as i32;
    let h = (BUBBLE * scale).round() as i32;
    let (wx, wy, ww, wh) = (wa.position.x, wa.position.y, wa.size.width as i32, wa.size.height as i32);
    let x = if cfg.side == "left" { wx } else { wx + ww - w };
    (x, bubble_y(cfg.y, wy, wh, h), w, h)
}

/// Hauteur voulue, réduite si l'écran est petit : barre de titre et barre des tâches ne doivent rien cacher.
pub(crate) fn fit_height(app: &AppHandle, wanted: f64) -> f64 {
    let room = app.primary_monitor().ok().flatten().map(|m| m.work_area().size.height as f64 / m.scale_factor() - 48.0);
    room.unwrap_or(wanted).clamp(360.0, wanted)
}

/// Hauteur de la bulle, toujours dans l'écran. Un écran éteint ou en cours de changement peut annoncer une zone vide :
/// la limite basse passe alors au-dessus de la limite haute, d'où le `max` (sinon `clamp` arrête le programme).
fn bubble_y(wanted: Option<i32>, top: i32, height: i32, bubble_h: i32) -> i32 {
    let min = top + 8;
    let max = (top + height - bubble_h - 8).max(min);
    wanted.unwrap_or(top + height * 2 / 3).clamp(min, max)
}

fn place_bubble(win: &WebviewWindow, cfg: &Config, expanded: bool) {
    if let Some(m) = bubble_monitor(win, cfg) {
        place_bubble_on(win, &m, cfg, expanded);
    }
}

fn left_button_down() -> bool {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_LBUTTON, VK_RBUTTON};
        use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_SWAPBUTTON};
        // souris pour gaucher : le bouton « principal » est le droit
        let vk = if GetSystemMetrics(SM_SWAPBUTTON) != 0 { VK_RBUTTON } else { VK_LBUTTON };
        (GetAsyncKeyState(vk.0 as i32) as u16 & 0x8000) != 0
    }
    #[cfg(not(windows))]
    false
}

/// Glisser la bulle : elle suit le curseur verticalement en restant collée au bord ;
/// elle change de côté (ou d'écran) quand le curseur passe de l'autre moitié.
#[tauri::command]
fn bubble_drag_begin(app: AppHandle, state: tauri::State<AppState>, grab_y: i32) -> bool {
    // grab_y : hauteur (pixels physiques) du point saisi dans la bulle, mesurée par l'interface.
    // Faux : le bouton est déjà relâché, il n'y aura pas de glisser (ni de « bubble-drag-end »).
    if !left_button_down() || state.dragging.swap(true, Ordering::SeqCst) {
        return false;
    }
    let grab_dy = grab_y.clamp(0, (BUBBLE * 3.0) as i32);
    std::thread::spawn(move || {
        let end = app.clone();
        let _end = resilience::Finally(move || {
            end.state::<AppState>().dragging.store(false, Ordering::SeqCst);
            let _ = end.emit_to("bubble", "bubble-drag-end", ());
        });
        loop {
            std::thread::sleep(Duration::from_millis(12));
            let released = !left_button_down();
            if let Ok(c) = app.cursor_position() {
                if let Ok(Some(monitor)) = app.monitor_from_point(c.x, c.y) {
                    let wa = monitor.work_area();
                    let side = if (c.x as i32) < wa.position.x + wa.size.width as i32 / 2 { "left" } else { "right" };
                    let state = app.state::<AppState>();
                    let mut cfg = state.cfg.locked();
                    let side_changed = cfg.side != side;
                    cfg.side = side.into();
                    cfg.y = Some(c.y as i32 - grab_dy);
                    cfg.monitor = monitor.name().cloned();
                    let snapshot = cfg.clone();
                    drop(cfg);
                    let a = app.clone();
                    let _ = app.run_on_main_thread(move || {
                        if let Some(win) = bubble(&a) {
                            place_bubble_on(&win, &monitor, &snapshot, false);
                            if side_changed {
                                let _ = win.emit("bubble-side", snapshot.side.as_str());
                            }
                        }
                    });
                }
            }
            if released {
                break;
            }
        }
        let state = app.state::<AppState>();
        let cfg = state.cfg.locked().clone();
        if let Err(e) = config::save(&app, &cfg) {
            log::warn!("position de la bouée non enregistrée : {e}");
        }
    });
    true
}

fn show_bubble(app: &AppHandle) {
    if let Some(win) = bubble(app) {
        let state = app.state::<AppState>();
        // copie d'abord : interroger les écrans attend le fil principal, qui peut lui-même attendre ce verrou
        let cfg = state.cfg.locked().clone();
        place_bubble(&win, &cfg, false);
        state.expanded.store(false, Ordering::SeqCst);
        let _ = win.show();
        let _ = win.set_always_on_top(true);
    }
}

/// Adresse actuelle du serveur.
pub(crate) fn server(app: &AppHandle) -> String {
    app.state::<AppState>().cfg.locked().server_url.trim_end_matches('/').to_owned()
}

/// Nouvelles du serveur (net::sync) : prénom de l'aidant, nom de l'ordinateur, et nouvelle adresse du site.
pub(crate) fn apply_server_info(app: &AppHandle, me: net::AgentConfig, moved_to: Option<String>) {
    let cfg = {
        let state = app.state::<AppState>();
        let mut cfg = state.cfg.locked();
        let same = moved_to.is_none() && cfg.helper_name == me.helper_name && cfg.label == me.label;
        cfg.helper_name = me.helper_name;
        cfg.label = me.label;
        if let Some(to) = moved_to {
            cfg.server_url = to;
        }
        (!same).then(|| cfg.clone())
    };
    if let Some(cfg) = cfg {
        if let Err(e) = config::save(app, &cfg) {
            log::warn!("réglages non enregistrés : {e}");
        }
        let _ = app.emit_to("bubble", "config-changed", ());
    }
    // Installeur téléchargé par quelqu'un d'autre et lancé sur cet ordinateur déjà installé : on propose le changement.
    if config::installer_code().is_some() && !OFFERED.swap(true, Ordering::SeqCst) {
        let a = app.clone();
        let _ = app.run_on_main_thread(move || open_page(&a, "transfer"));
    }
}

/// Le changement d'aidant a déjà été proposé depuis le démarrage (code laissé par l'installeur).
static OFFERED: AtomicBool = AtomicBool::new(false);

// ------------------------------------------------------------------ fenêtres d'installation et de changement d'aidant
fn open_setup(app: &AppHandle) {
    open_page(app, "setup");
}

fn open_page(app: &AppHandle, page: &str) {
    if let Some(w) = app.get_webview_window(page) {
        let _ = w.show();
        let _ = w.set_focus();
        return;
    }
    // petits écrans (1024 × 768, 1366 × 768 agrandi…) : la fenêtre ne dépasse jamais la zone visible ; la page l'agrandit
    // si son texte prend plus de place (ui/fit.js)
    let built = WebviewWindowBuilder::new(app, page, WebviewUrl::App(format!("{page}.html").into()))
        .title("Help Me")
        .inner_size(640.0, fit_height(app, 660.0))
        .additional_browser_args(BROWSER_ARGS)
        .resizable(false)
        .maximizable(false)
        .center()
        .build();
    if let Err(e) = built {
        log::error!("fenêtre {page} : {e}");
    }
}

// ------------------------------------------------------------------ commandes appelées par l'interface
#[tauri::command]
fn get_state(state: tauri::State<AppState>) -> Value {
    let cfg = state.cfg.locked();
    json!({
        "enrolled": state.creds.locked().is_some(),
        "helper_name": cfg.helper_name,
        "label": cfg.label,
        "side": cfg.side,
    })
}

#[tauri::command]
async fn enroll(app: AppHandle, state: tauri::State<'_, AppState>, code: String, informed: Option<bool>) -> Result<Value, String> {
    let server = state.cfg.locked().server_url.clone();
    config::validate_server(&server).map_err(|e| e.to_string())?;
    let hostname = System::host_name().unwrap_or_default();
    let os = System::long_os_version().unwrap_or_default();
    let resp = match net::enroll(&server, code.trim(), &hostname, &os, informed.unwrap_or(false)).await {
        Ok(r) => r,
        Err(e) => {
            if matches!(e, NetError::InvalidCode) {
                config::forget_installer_code(); // code de l'installeur expiré ou déjà utilisé : on ne réessaie pas
            }
            return Err(e.to_string());
        }
    };

    let creds = Credentials { device_id: resp.device_id, token: resp.token };
    config::save_credentials(&creds).map_err(|e| {
        log::error!("identifiants non enregistrés : {e}");
        format!("stockage sécurisé : {e}")
    })?;
    {
        let mut cfg = state.cfg.locked();
        cfg.label = resp.label.clone();
        cfg.helper_name = resp.helper_name.clone();
        let _ = config::save(&app, &cfg);
    }
    config::forget_installer_code(); // code utilisé
    start_paired(&app, creds);
    if let Some(b) = bubble(&app) {
        let _ = b.emit("config-changed", ());
    }
    Ok(json!({ "helper_name": resp.helper_name, "label": resp.label }))
}

/// Changement d'aidant : à qui appartient ce code ? Rien n'est encore changé.
#[tauri::command]
async fn transfer_preview(app: AppHandle, state: tauri::State<'_, AppState>, code: String) -> Result<net::TransferPreview, String> {
    let token = state.creds.locked().as_ref().map(|c| c.token.clone()).ok_or("not_enrolled")?;
    net::transfer_preview(&server(&app), &token, code.trim()).await.map_err(|e| {
        if matches!(e, NetError::InvalidCode) {
            config::forget_installer_code();
        }
        e.to_string()
    })
}

/// Confirmé par la personne à l'ordinateur : il passe chez le nouvel aidant.
#[tauri::command]
async fn transfer(app: AppHandle, state: tauri::State<'_, AppState>, code: String) -> Result<(), String> {
    let token = state.creds.locked().as_ref().map(|c| c.token.clone()).ok_or("not_enrolled")?;
    let me = net::transfer(&server(&app), &token, code.trim()).await.map_err(|e| e.to_string())?;
    config::forget_installer_code();
    apply_server_info(&app, me, None);
    // la conversation affichée est celle de l'ancien aidant
    if let Some(w) = app.get_webview_window("chat") {
        let _ = w.destroy();
    }
    chat::refresh_unread(app).await;
    Ok(())
}

/// Code laissé par l'installeur et finalement refusé, ou déjà à cet aidant : on ne le propose plus.
#[tauri::command]
fn forget_installer_code() {
    config::forget_installer_code();
}

/// Ouvre la politique de confidentialité du serveur dans le navigateur (écran d'information de l'installation).
#[tauri::command]
fn open_privacy(state: tauri::State<AppState>) -> Result<(), String> {
    use windows::core::HSTRING;
    use windows::Win32::UI::Shell::ShellExecuteW;
    use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
    let server = state.cfg.locked().server_url.clone();
    config::validate_server(&server).map_err(|e| e.to_string())?;   // https (ou localhost en dev) uniquement
    let url = format!("{}/legal/privacy", server.trim_end_matches('/'));
    let ok = unsafe { ShellExecuteW(None, &HSTRING::from("open"), &HSTRING::from(url), None, None, SW_SHOWNORMAL) };
    if ok.0 as isize > 32 { Ok(()) } else { Err("open_failed".into()) }
}

/// Code d'appairage déposé par l'installeur personnalisé (téléchargé depuis le dashboard), s'il y en a un.
#[tauri::command]
fn installer_code() -> Option<String> {
    config::installer_code()
}

/// Envoie l'instantané. Renvoie "sent" ou "already" ; en cas d'échec, un code d'erreur simple.
#[tauri::command]
async fn send_help(app: AppHandle, state: tauri::State<'_, AppState>, trigger: Option<String>) -> Result<String, String> {
    let last = *state.last_sent.locked();
    if last.is_some_and(|t| t.elapsed() < COOLDOWN) {
        return Ok("already".into());
    }
    if state.sending.swap(true, Ordering::SeqCst) {
        return Ok("already".into());
    }
    let _done = resilience::Finally(|| state.sending.store(false, Ordering::SeqCst));
    // Jamais d'attente sans fin : au-delà, la bouée affiche l'échec au lieu de tourner indéfiniment.
    let work = async {
        let creds = state.creds.locked().clone().ok_or_else(|| "not_enrolled".to_string())?;
        let server = state.cfg.locked().server_url.clone();
        let active = state.active.locked().clone();
        let trigger = trigger.unwrap_or_else(|| "button".into());
        let cap = tauri::async_runtime::spawn_blocking(move || snapshot::collect(&active, &trigger))
            .await
            .map_err(|e| e.to_string())?;
        match net::upload(&server, &creds.token, cap).await {
            Ok(()) => Ok("sent".to_string()),
            Err(NetError::TooSoon) => Ok("already".to_string()),
            Err(NetError::Revoked) => {
                let (app, server, token) = (app.clone(), server.clone(), creds.token.clone());
                tauri::async_runtime::spawn(async move { net::check_revoked(&app, &server, &token).await });
                Err("revoked".to_string())
            }
            Err(e) => {
                log::warn!("demande d'aide non envoyée : {e}");
                Err(e.to_string())
            }
        }
    };
    let result = match tokio::time::timeout(SEND_TIMEOUT, work).await {
        Ok(r) => r,
        Err(_) => {
            log::warn!("demande d'aide : pas de réponse en {} s", SEND_TIMEOUT.as_secs());
            Err("offline".to_string())
        }
    };
    if result.is_ok() {
        *state.last_sent.locked() = Some(Instant::now());
    }
    result
}

/// Le curseur est-il au-dessus de la bulle ? (WebView2 ne signale pas toujours la sortie de la souris
/// d'une fenêtre non focusable : l'interface vérifie donc la position réelle tant que la bulle est dépliée.)
#[tauri::command]
fn cursor_over_bubble(app: AppHandle) -> bool {
    let (Some(win), Ok(cursor)) = (bubble(&app), app.cursor_position()) else { return false };
    let (Ok(pos), Ok(size)) = (win.outer_position(), win.outer_size()) else { return false };
    let (x, y) = (cursor.x as i32, cursor.y as i32);
    x >= pos.x && x < pos.x + size.width as i32 && y >= pos.y && y < pos.y + size.height as i32
}

#[tauri::command]
fn bubble_expand(app: AppHandle, state: tauri::State<AppState>, expanded: bool) {
    if let Some(win) = bubble(&app) {
        let cfg = state.cfg.locked().clone();
        state.expanded.store(expanded, Ordering::SeqCst);
        place_bubble(&win, &cfg, expanded);
    }
}

/// Signe de vie de la page de la bouée (toutes les 20 s) : voir `watch_health`.
#[tauri::command]
fn bubble_alive() {
    PAGE.alive();
}

// ------------------------------------------------------------------ démarrage
/// Cet ordinateur est appairé : bouée visible, démarrage avec Windows vérifié, tâches de fond lancées.
fn start_paired(app: &AppHandle, creds: Credentials) {
    *app.state::<AppState>().creds.locked() = Some(creds.clone());
    resilience::ensure_autostart(app);
    show_bubble(app);

    // la boucle de présence met aussi à jour le prénom de l'aidant, le nom de l'ordinateur et l'adresse du site
    let (h, id, t) = (app.clone(), creds.device_id.clone(), creds.token.clone());
    resilience::spawn_task("présence", move || net::presence_loop(h.clone(), id.clone(), t.clone()));
    let (h, t) = (app.clone(), creds.token.clone());
    resilience::spawn_task("mise à jour", move || update::update_loop(h.clone(), t.clone()));
    tauri::async_runtime::spawn(chat::refresh_unread(app.clone()));
}

/// Identifiants illisibles pour l'instant (le Gestionnaire d'identifiants peut tarder à l'ouverture de session) :
/// on réessaie, au lieu de croire l'ordinateur jamais appairé et de redemander un code à la personne.
fn wait_for_credentials(app: AppHandle) {
    std::thread::spawn(move || {
        let mut wait = 2;
        loop {
            std::thread::sleep(Duration::from_secs(wait));
            if app.state::<AppState>().creds.locked().is_some() {
                return; // appairé entre-temps
            }
            match config::load_credentials() {
                Ok(found) => {
                    let a = app.clone();
                    let _ = app.run_on_main_thread(move || match found {
                        Some(c) => start_paired(&a, c),
                        None => open_setup(&a),
                    });
                    return;
                }
                Err(e) => log::warn!("identifiants toujours illisibles : {e}"),
            }
            wait = (wait * 2).min(30);
        }
    });
}

/// Fil principal et page de la bouée : passages de 5 s sans nouvelles avant de relancer l'agent.
static MAIN: Pulse = Pulse::new(24); // 2 min
static PAGE: Pulse = Pulse::new(30); // 2 min 30 (Windows ralentit les pages recouvertes à un passage par minute)

/// Toutes les 5 s : l'agent répond-il ? La bouée est-elle à l'écran, l'icône près de l'heure ?
fn watch_health(app: AppHandle) {
    resilience::spawn_ticker("santé", Duration::from_secs(5), move || {
        if MAIN.miss() && !cfg!(debug_assertions) {
            resilience::restart_hung("fil principal bloqué");
        }
        let a = app.clone();
        let _ = app.run_on_main_thread(move || {
            MAIN.alive();
            keep_visible(&a);
        });
    });
}

fn keep_visible(app: &AppHandle) {
    if app.tray_by_id("main").is_none() {
        if let Err(e) = build_tray(app) {
            log::warn!("icône de la barre des tâches : {e}"); // l'Explorateur n'est pas encore prêt : on réessaiera
        }
    }
    let state = app.state::<AppState>();
    let Some(win) = bubble(app) else { return };
    if state.creds.locked().is_none() || !win.is_visible().unwrap_or(false) || state.dragging.load(Ordering::SeqCst) {
        PAGE.alive();
        return;
    }
    // Page de la bouée plantée (moteur web arrêté par Windows…) : elle serait affichée mais sourde aux clics.
    if PAGE.miss() && !remote::busy() && !cfg!(debug_assertions) {
        resilience::restart_hung("page de la bouée sans réponse");
    }
    // Écran débranché, résolution ou barre des tâches changée : la bouée revient à sa place.
    let cfg = state.cfg.locked().clone();
    if let (Some(m), Ok(pos)) = (bubble_monitor(&win, &cfg), win.outer_position()) {
        let expanded = state.expanded.load(Ordering::SeqCst);
        let (x, y, ..) = bubble_rect(&m, &cfg, expanded);
        if (pos.x - x).abs() > 2 || (pos.y - y).abs() > 2 {
            place_bubble_on(&win, &m, &cfg, expanded);
        }
    }
}

/// L'aidant a retiré cet ordinateur (vérifié auprès du serveur, voir net::check_revoked).
fn on_revoked(app: &AppHandle, token: &str) {
    {
        let state = app.state::<AppState>();
        let mut creds = state.creds.locked();
        if creds.as_ref().is_none_or(|c| c.token != token) {
            return; // déjà traité, ou réappairé depuis
        }
        *creds = None;
    }
    log::warn!("ordinateur retiré par l'aidant");
    config::clear_credentials();
    if let Some(b) = bubble(app) {
        let _ = b.hide();
    }
    open_setup(app);
}

/// Menu de la bouée, le même près de l'heure et au clic droit sur la bouée.
fn build_menu(app: &AppHandle) -> tauri::Result<Menu<tauri::Wry>> {
    let help = MenuItem::with_id(app, "help", i18n::tr("Demander de l'aide"), true, None::<&str>)?;
    let messages = MenuItem::with_id(app, "messages", i18n::tr("Messages"), true, None::<&str>)?;
    let toggle = MenuItem::with_id(app, "toggle", i18n::tr("Afficher / masquer la bouée"), true, None::<&str>)?;
    let transfer = MenuItem::with_id(app, "transfer", i18n::tr("Changer d'aidant…"), true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", i18n::tr("Quitter Help Me"), true, None::<&str>)?;
    Menu::with_items(app, &[&help, &messages, &toggle, &PredefinedMenuItem::separator(app)?, &transfer, &quit])
}

/// Clic droit sur la bouée. Windows peut cacher l'icône près de l'heure derrière une flèche ; la bouée, elle, se voit.
#[tauri::command]
fn bubble_menu(app: AppHandle) {
    let a = app.clone();
    let _ = app.run_on_main_thread(move || {
        let Some(win) = bubble(&a) else { return };
        if let Err(e) = build_menu(&a).and_then(|m| win.popup_menu(&m)) {
            log::warn!("menu de la bouée : {e}");
        }
    });
}

fn build_tray(app: &AppHandle) -> tauri::Result<()> {
    let menu = build_menu(app)?;
    let mut tray = TrayIconBuilder::with_id("main").tooltip("Help Me").menu(&menu).on_menu_event(|app, ev| {
        match ev.id().as_ref() {
            "messages" => {
                if app.state::<AppState>().creds.locked().is_some() {
                    chat::open_window(app, true);
                }
            }
            "help" => {
                if app.state::<AppState>().creds.locked().is_none() {
                    open_setup(app);
                } else {
                    show_bubble(app);
                    let _ = app.emit_to("bubble", "tray-help", ());
                }
            }
            "toggle" => {
                if let Some(b) = bubble(app) {
                    if b.is_visible().unwrap_or(false) {
                        let _ = b.hide();
                    } else {
                        show_bubble(app);
                    }
                }
            }
            "transfer" => {
                let paired = app.state::<AppState>().creds.locked().is_some();
                open_page(app, if paired { "transfer" } else { "setup" });
            }
            "quit" => app.exit(0),
            _ => {}
        }
    });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    resilience::init_log();
    log::info!("démarrage, version {}", env!("CARGO_PKG_VERSION"));
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if app.state::<AppState>().creds.locked().is_some() {
                show_bubble(app);
                let _ = app.emit_to("bubble", "attention", ());
            } else {
                open_setup(app);
            }
        }))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec!["--autostart"]),
        ))
        .invoke_handler(tauri::generate_handler![get_state, enroll, transfer_preview, transfer, installer_code, forget_installer_code, open_privacy, remote::remote_info, remote::remote_answer, remote::remote_signal, remote::remote_end, remote::remote_input, remote::remote_paste, remote::remote_compact,
            remote::remote_elevation_install,
            chat::chat_open, chat::chat_list, chat::chat_send_text, chat::chat_send_voice, chat::chat_send_screen,
            chat::chat_file, chat::chat_mark_read, chat::chat_unread, alert::alert_get, alert::alert_choice, send_help, bubble_expand, bubble_alive, bubble_menu, cursor_over_bubble, bubble_drag_begin])
        .setup(|app| {
            let handle = app.handle().clone();
            let cfg = config::load(&handle);
            app.manage(AppState {
                cfg: Mutex::new(cfg),
                creds: Mutex::new(None),
                active: foreground::spawn_tracker(),
                last_sent: Mutex::new(None),
                sending: AtomicBool::new(false),
                dragging: AtomicBool::new(false),
                expanded: AtomicBool::new(false),
            });
            guard::spawn(handle.clone());

            let h = handle.clone();
            app.listen("device-revoked", move |ev| {
                let token: String = serde_json::from_str(ev.payload()).unwrap_or_default();
                let h2 = h.clone();
                let _ = h.run_on_main_thread(move || on_revoked(&h2, &token));
            });

            if let Some(win) = bubble(&handle) {
                win.on_window_event(|ev| {
                    if let WindowEvent::CloseRequested { api, .. } = ev {
                        api.prevent_close();
                    }
                });
            }

            match config::load_credentials() {
                Ok(Some(c)) => start_paired(&handle, c),
                Ok(None) => open_setup(&handle),
                Err(e) => {
                    log::warn!("identifiants illisibles pour l'instant : {e}");
                    wait_for_credentials(handle.clone());
                }
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("erreur au démarrage de Help Me")
        .run(|app, event| {
            if let RunEvent::Ready = &event {
                keep_visible(app); // icône près de l'heure tout de suite
                watch_health(app.clone());
            }
            if let RunEvent::WindowEvent { label, event: WindowEvent::Destroyed, .. } = &event {
                // Fermer l'installation sans s'être appairé : on quitte proprement.
                if label == "setup" && app.state::<AppState>().creds.locked().is_none() {
                    app.exit(0);
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::bubble_y;

    #[test]
    fn bubble_stays_on_screen_even_when_the_screen_is_gone() {
        assert_eq!(bubble_y(Some(300), 0, 1040, 76), 300);
        assert_eq!(bubble_y(Some(5000), 0, 1040, 76), 1040 - 76 - 8);
        assert_eq!(bubble_y(Some(-5000), 0, 1040, 76), 8);
        assert_eq!(bubble_y(None, 0, 900, 76), 600);
        assert_eq!(bubble_y(Some(300), 0, 0, 76), 8);      // écran éteint : zone vide
        assert_eq!(bubble_y(None, -1080, 40, 76), -1072);
    }
}
