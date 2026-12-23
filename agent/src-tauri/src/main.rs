// Pas de console en version distribuée.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use helpme_agent_lib::{elevated, resilience};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let arg = |i: usize| args.get(i).map(String::as_str).unwrap_or("");
    match arg(1) {
        // Module administrateur (voir elevated.rs)
        "--service" => elevated::run_service(),
        "--desktop-helper" => elevated::run_helper(arg(2)),
        "--install-service" => std::process::exit(elevated::install()),
        "--uninstall-service" => std::process::exit(elevated::uninstall()),
        // Relais de mise à jour et agent proprement dit (voir resilience.rs)
        "--install-update" => resilience::install_update(arg(2), arg(3)),
        resilience::CHILD_FLAG => helpme_agent_lib::run(),
        _ if cfg!(debug_assertions) => helpme_agent_lib::run(),
        _ => resilience::supervise(&args[1..]),
    }
}
