use std::{env, fs, path::Path};

/// La clé publique des mises à jour (updater.pub) est propre à chaque serveur : scripts/build-agent.ps1 la crée. Sans
/// elle, l'agent se compile quand même, mais refuse toute mise à jour.
fn main() {
    println!("cargo:rerun-if-changed=updater.pub");
    let key = fs::read("updater.pub").unwrap_or_default();
    fs::write(Path::new(&env::var_os("OUT_DIR").expect("OUT_DIR")).join("updater.pub"), key).expect("updater.pub");
    tauri_build::build()
}
