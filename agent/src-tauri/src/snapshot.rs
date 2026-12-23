//! Collecte d'un « instantané » de la machine : capture d'écran + état du système.
use std::io::Cursor;
use std::time::Duration;

use image::{codecs::jpeg::JpegEncoder, imageops::FilterType, DynamicImage};
use serde_json::{json, Value};
use sysinfo::{Disks, Pid, ProcessesToUpdate, System, MINIMUM_CPU_UPDATE_INTERVAL};

use crate::foreground::ActiveWindow;
use crate::resilience::within;

pub struct Capture {
    pub meta: Value,
    pub jpeg: Option<Vec<u8>>,
}

const MAX_WIDTH: u32 = 1920;
const JPEG_QUALITY: u8 = 72;

pub fn collect(active: &ActiveWindow, trigger: &str) -> Capture {
    // La demande d'aide part toujours, même si la capture ou l'état de la machine échouent ou ne répondent pas.
    let jpeg = screenshot_within().map_err(|e| log::warn!("capture d'écran impossible : {e:#}")).ok();
    let (a, t) = (active.clone(), trigger.to_owned());
    let meta = within(Duration::from_secs(15), move || system_info(&a, &t)).unwrap_or_else(|| {
        log::warn!("état de la machine indisponible");
        json!({ "trigger": trigger, "agent_version": env!("CARGO_PKG_VERSION"), "active_window": active.title })
    });
    Capture { meta, jpeg }
}

/// Capture d'écran, abandonnée au bout de 12 s (pilote graphique bloqué…).
pub(crate) fn screenshot_within() -> anyhow::Result<Vec<u8>> {
    within(Duration::from_secs(12), screenshot).unwrap_or_else(|| Err(anyhow::anyhow!("pas de réponse")))
}

fn screenshot() -> anyhow::Result<Vec<u8>> {
    let monitors = xcap::Monitor::all()?;
    let monitor = monitors
        .iter()
        .find(|m| m.is_primary().unwrap_or(false))
        .or(monitors.first())
        .ok_or_else(|| anyhow::anyhow!("aucun écran"))?;
    let mut img = DynamicImage::ImageRgba8(monitor.capture_image()?);
    if img.width() > MAX_WIDTH {
        let h = img.height() * MAX_WIDTH / img.width();
        img = img.resize(MAX_WIDTH, h, FilterType::Triangle);
    }
    let rgb = img.to_rgb8();
    let mut out = Cursor::new(Vec::with_capacity(400_000));
    JpegEncoder::new_with_quality(&mut out, JPEG_QUALITY).encode_image(&rgb)?;
    Ok(out.into_inner())
}

fn system_info(active: &ActiveWindow, trigger: &str) -> Value {
    let mut sys = match System::new() {
        Ok(s) => s,
        Err(e) => {
            log::warn!("sysinfo indisponible : {e}");
            return json!({ "trigger": trigger, "agent_version": env!("CARGO_PKG_VERSION"), "active_window": active.title });
        }
    };
    sys.refresh_memory();
    sys.refresh_cpu_usage();
    sys.refresh_processes(ProcessesToUpdate::All, true);
    std::thread::sleep(MINIMUM_CPU_UPDATE_INTERVAL.max(Duration::from_millis(400)));
    sys.refresh_cpu_usage();
    sys.refresh_processes(ProcessesToUpdate::All, true);

    let cores = sys.cpus().len().max(1) as f32;
    let mut procs: Vec<_> = sys
        .processes()
        .values()
        .map(|p| (p.name().to_string_lossy().into_owned(), p.pid().as_u32(), p.cpu_usage() / cores, p.memory()))
        .filter(|(name, ..)| !name.is_empty())
        .collect();
    procs.sort_by(|a, b| b.2.total_cmp(&a.2).then(b.3.cmp(&a.3)));
    let processes: Vec<Value> = procs
        .iter()
        .take(15)
        .map(|(name, pid, cpu, mem)| json!({"name": name, "pid": pid, "cpu_pct": cpu, "memory": mem}))
        .collect();

    let active_app = sys
        .process(Pid::from_u32(active.pid))
        .map(|p| p.name().to_string_lossy().into_owned())
        .unwrap_or_default();

    let disks: Vec<Value> = Disks::new_with_refreshed_list()
        .map(|d| {
            d.iter()
                .map(|d| json!({
                    "mount": d.mount_point().to_string_lossy(),
                    "total": d.total_space(),
                    "available": d.available_space(),
                    "fs": d.file_system().to_string_lossy(),
                }))
                .collect()
        })
        .unwrap_or_default();

    json!({
        "trigger": trigger,
        "agent_version": env!("CARGO_PKG_VERSION"),
        "captured_at": chrono::Utc::now().to_rfc3339(),
        "active_window": active.title,
        "active_app": active_app,
        "system": {
            "hostname": System::host_name().unwrap_or_default(),
            "os": System::long_os_version().unwrap_or_default(),
            "uptime_s": System::uptime().unwrap_or(0),
        },
        "cpu": {
            "model": sys.cpus().first().map(|c| c.brand().trim().to_owned()).unwrap_or_default(),
            "cores": sys.cpus().len(),
            "usage_pct": sys.global_cpu_usage(),
        },
        "memory": {
            "total": sys.total_memory(), "used": sys.used_memory(),
            "swap_total": sys.total_swap(), "swap_used": sys.used_swap(),
        },
        "disks": disks,
        "processes": processes,
    })
}
