//! Échanges avec le serveur : appairage, envoi des instantanés, présence temps réel.
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use reqwest::{multipart, StatusCode};
use serde::Deserialize;
use tauri::{AppHandle, Emitter};
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::{
    client::IntoClientRequest,
    http::HeaderValue,
    protocol::Message,
};

use crate::resilience::LockExt;
use crate::snapshot::Capture;

/// Erreurs présentées simplement à l'utilisateur.
#[derive(Debug)]
pub enum NetError {
    Offline,
    Revoked,
    TooSoon,
    InvalidCode,
    Server(String),
}

impl std::fmt::Display for NetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            NetError::Offline => write!(f, "offline"),
            NetError::Revoked => write!(f, "revoked"),
            NetError::TooSoon => write!(f, "too_soon"),
            NetError::InvalidCode => write!(f, "invalid_code"),
            NetError::Server(m) => write!(f, "server: {m}"),
        }
    }
}

fn build(redirect: reqwest::redirect::Policy) -> reqwest::Client {
    reqwest::Client::builder()
        .user_agent(concat!("HelpMe-Agent/", env!("CARGO_PKG_VERSION")))
        .timeout(Duration::from_secs(45))
        .connect_timeout(Duration::from_secs(10))
        .pool_max_idle_per_host(0)
        .redirect(redirect)
        .build()
        .expect("client HTTP")
}

/// Client partagé, créé une seule fois. Aucune connexion gardée en réserve : après une veille elles sont mortes et
/// le premier envoi échouerait. Il ne suit pas les redirections : vers un autre domaine, le jeton serait retiré en
/// route, le nouveau serveur répondrait « inconnu » et l'ordinateur se croirait retiré. Voir `sync`.
pub(crate) fn client() -> reqwest::Client {
    static CLIENT: OnceLock<reqwest::Client> = OnceLock::new();
    CLIENT.get_or_init(|| build(reqwest::redirect::Policy::none())).clone()
}

/// Pour ce qui est public et signé (mise à jour du module administrateur) : suit les redirections.
pub(crate) fn public_client() -> reqwest::Client {
    static CLIENT: OnceLock<reqwest::Client> = OnceLock::new();
    CLIENT.get_or_init(|| build(reqwest::redirect::Policy::limited(3))).clone()
}

fn map_err(e: reqwest::Error) -> NetError {
    if e.is_connect() || e.is_timeout() {
        NetError::Offline
    } else {
        NetError::Server(e.to_string())
    }
}

async fn check(resp: reqwest::Response) -> Result<reqwest::Response, NetError> {
    match resp.status() {
        s if s.is_success() => Ok(resp),
        // Seul le serveur Help Me peut dire « appareil retiré » (réponse JSON avec « detail ») : le 401 d'un proxy ou
        // d'un portail Wi-Fi ne doit pas faire oublier l'appairage.
        StatusCode::UNAUTHORIZED => {
            let ours = resp.json::<serde_json::Value>().await.is_ok_and(|v| v["detail"].is_string());
            Err(if ours { NetError::Revoked } else { NetError::Server("HTTP 401".into()) })
        }
        StatusCode::TOO_MANY_REQUESTS => Err(NetError::TooSoon),
        s => Err(NetError::Server(format!("HTTP {s}: {}", resp.text().await.unwrap_or_default()))),
    }
}

#[derive(Debug, Deserialize)]
pub struct EnrollResponse {
    pub device_id: String,
    pub token: String,
    pub label: String,
    pub helper_name: String,
}

pub async fn enroll(server: &str, code: &str, hostname: &str, os: &str, informed: bool) -> Result<EnrollResponse, NetError> {
    let resp = client()
        .post(format!("{server}/api/agent/enroll"))
        .json(&serde_json::json!({
            "code": code, "hostname": hostname, "os": os, "agent_version": env!("CARGO_PKG_VERSION"),
            "informed": informed,
        }))
        .send()
        .await
        .map_err(map_err)?;
    if resp.status() == StatusCode::BAD_REQUEST {
        return Err(NetError::InvalidCode);
    }
    check(resp).await?.json().await.map_err(map_err)
}

#[derive(Debug, Deserialize)]
pub struct AgentConfig {
    pub device_id: String,
    pub label: String,
    pub helper_name: String,
    /// Adresse actuelle du site, selon le serveur.
    #[serde(default)]
    pub server_url: String,
}

const ME: &str = "/api/agent/me";

/// Fiche de cet ordinateur, ou `Err(Ok(adresse))` si le serveur redirige vers une autre adresse.
async fn ask_me(server: &str, token: &str) -> Result<AgentConfig, Result<String, NetError>> {
    let url = format!("{}{ME}", server.trim_end_matches('/'));
    let resp = client().get(url).bearer_auth(token).send().await.map_err(|e| Err(map_err(e)))?;
    if resp.status().is_redirection() {
        let to = resp.headers().get("location").and_then(|l| l.to_str().ok()).and_then(moved_base);
        return Err(to.ok_or_else(|| NetError::Server("redirection".into())));
    }
    check(resp).await.map_err(Err)?.json().await.map_err(|e| Err(map_err(e)))
}

/// Adresse du nouveau serveur d'après la redirection reçue pour `ME`.
fn moved_base(location: &str) -> Option<String> {
    let url = reqwest::Url::parse(location).ok()?; // une adresse relative reste sur le même serveur : pas un déménagement
    let origin = url.origin().ascii_serialization();
    let path = url.path().strip_suffix(ME).unwrap_or("");
    url.host_str().map(|_| format!("{origin}{path}"))
}

pub async fn me(server: &str, token: &str) -> Result<AgentConfig, NetError> {
    ask_me(server, token).await.map_err(|e| e.err().unwrap_or_else(|| NetError::Server("redirection".into())))
}

/// Prend des nouvelles du serveur : prénom de l'aidant, nom de l'ordinateur et adresse du site. Le site a déménagé
/// (redirection, ou autre adresse annoncée) : on le suit, mais seulement si le nouveau serveur reconnaît cet ordinateur.
/// Sinon on reste où l'on est : une erreur de réglage côté serveur ne coupe personne.
pub async fn sync(app: &AppHandle, device_id: &str, token: &str) {
    let server = crate::server(app);
    let (known, target) = match ask_me(&server, token).await {
        Ok(me) => { let to = me.server_url.clone(); (Some(me), to) }
        Err(Ok(to)) => (None, to),
        Err(Err(_)) => return,
    };
    let mut moved = None;
    if crate::config::is_move(&server, &target) {
        match me(&target, token).await {
            Ok(m) if m.device_id == device_id => {
                log::info!("le site a changé d'adresse : {server} -> {target}");
                moved = Some((target, m));
            }
            _ => log::warn!("adresse {target} annoncée par le serveur, mais cet ordinateur n'y est pas reconnu"),
        }
    }
    match (moved, known) {
        (Some((to, me)), _) => crate::apply_server_info(app, me, Some(to.trim_end_matches('/').to_owned())),
        (None, Some(me)) => crate::apply_server_info(app, me, None),
        (None, None) => {}
    }
}

#[derive(Debug, Deserialize, serde::Serialize)]
pub struct TransferPreview {
    pub current: String,
    pub new: String,
    pub same: bool,
}

async fn post_code(server: &str, token: &str, path: &str, code: &str) -> Result<reqwest::Response, NetError> {
    let resp = client()
        .post(format!("{server}/api/agent/{path}"))
        .bearer_auth(token)
        .json(&serde_json::json!({ "code": code }))
        .send()
        .await
        .map_err(map_err)?;
    if resp.status() == StatusCode::BAD_REQUEST {
        return Err(NetError::InvalidCode);
    }
    check(resp).await
}

/// À qui appartient ce code ? (changement d'aidant, avant confirmation)
pub async fn transfer_preview(server: &str, token: &str, code: &str) -> Result<TransferPreview, NetError> {
    post_code(server, token, "transfer/preview", code).await?.json().await.map_err(map_err)
}

pub async fn transfer(server: &str, token: &str, code: &str) -> Result<AgentConfig, NetError> {
    post_code(server, token, "transfer", code).await?.json().await.map_err(map_err)
}

pub async fn upload(server: &str, token: &str, cap: Capture) -> Result<(), NetError> {
    let mut form = multipart::Form::new().text("meta", cap.meta.to_string());
    if let Some(jpeg) = cap.jpeg {
        let part = multipart::Part::bytes(jpeg).file_name("screen.jpg").mime_str("image/jpeg").expect("mime");
        form = form.part("screenshot", part);
    }
    let resp = client()
        .post(format!("{server}/api/agent/snapshots"))
        .bearer_auth(token)
        .multipart(form)
        .send()
        .await
        .map_err(map_err)?;
    check(resp).await.map(|_| ())
}

/// L'appareil a-t-il vraiment été retiré ? Le serveur doit le confirmer trois fois de suite ; un incident passager
/// n'efface donc jamais l'appairage (la personne ne saurait pas le refaire seule).
pub async fn check_revoked(app: &AppHandle, server: &str, token: &str) -> bool {
    for wait in [0, 4, 8] {
        tokio::time::sleep(Duration::from_secs(wait)).await;
        if !matches!(me(server, token).await, Err(NetError::Revoked)) {
            return false;
        }
    }
    let _ = app.emit("device-revoked", token);
    true
}

/// Garde une connexion WebSocket ouverte pour que l'aidant voie l'appareil « en ligne ».
/// Se reconnecte tout seul ; s'arrête si l'appareil a été révoqué.
pub async fn presence_loop(app: AppHandle, device_id: String, token: String) {
    let mut backoff = 2u64;
    loop {
        // l'adresse du site peut changer d'une connexion à l'autre
        sync(&app, &device_id, &token).await;
        let server = crate::server(&app);
        let ws_url = format!("{}/ws/agent", server.replacen("http", "ws", 1));
        let started = Instant::now();
        let ask_server = match presence_once(&app, &ws_url, &token).await {
            Ok(Some(code)) => code == 4401 || code == 4003,
            Ok(None) => false,
            Err(e) => {
                log::info!("présence : {e}");
                true // poignée de main refusée ? on vérifie si l'appareil a été retiré
            }
        };
        if ask_server && check_revoked(&app, &server, &token).await {
            return;
        }
        if started.elapsed() > Duration::from_secs(60) {
            backoff = 2; // la connexion avait tenu : on revient vite
        }
        // un peu de hasard : tous les ordinateurs ne se reconnectent pas à la même seconde après une panne du serveur
        let jitter = std::time::UNIX_EPOCH.elapsed().map(|d| d.subsec_millis() as u64).unwrap_or(0);
        tokio::time::sleep(Duration::from_millis(backoff * 1000 + jitter * backoff / 4)).await;
        backoff = (backoff * 2).min(60);
    }
}

/// File d'envoi vers le serveur, valable tant que la connexion temps réel est ouverte.
static OUTBOX: Mutex<Option<mpsc::UnboundedSender<String>>> = Mutex::new(None);

/// Envoie un message au serveur par la connexion temps réel. Faux si elle est coupée.
pub fn send_ws(msg: &serde_json::Value) -> bool {
    OUTBOX.locked().as_ref().is_some_and(|tx| tx.send(msg.to_string()).is_ok())
}

const PING_EVERY: Duration = Duration::from_secs(25);

/// Envoi limité dans le temps : sur une connexion morte, il attendrait sans fin.
async fn send_soon<S>(tx: &mut S, text: String) -> anyhow::Result<()>
where
    S: futures_util::Sink<Message, Error = tokio_tungstenite::tungstenite::Error> + Unpin,
{
    Ok(tokio::time::timeout(Duration::from_secs(15), tx.send(Message::text(text))).await??)
}

/// Renvoie le code de fermeture envoyé par le serveur, le cas échéant.
async fn presence_once(app: &AppHandle, url: &str, token: &str) -> anyhow::Result<Option<u16>> {
    let mut req = url.into_client_request()?;
    req.headers_mut().insert("Authorization", HeaderValue::from_str(&format!("Bearer {token}"))?);
    let (ws, _) = tokio::time::timeout(Duration::from_secs(20), tokio_tungstenite::connect_async(req)).await??;
    log::info!("présence : connecté");
    let (mut tx, mut rx) = ws.split();
    let (out_tx, mut out_rx) = mpsc::unbounded_channel::<String>();
    *OUTBOX.locked() = Some(out_tx);
    let result = async {
        let mut tick = tokio::time::interval(PING_EVERY);
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        let mut unanswered = 0;
        loop {
            tokio::select! {
                _ = tick.tick() => {
                    // Après une veille ou un changement de réseau, une connexion morte ne signale rien : sans réponse à
                    // deux « ping », on se reconnecte (sinon l'aidant ne pourrait plus joindre cet ordinateur).
                    if unanswered >= 2 {
                        anyhow::bail!("connexion muette");
                    }
                    unanswered += 1;
                    send_soon(&mut tx, r#"{"type":"ping"}"#.into()).await?;
                }
                Some(out) = out_rx.recv() => send_soon(&mut tx, out).await?,
                msg = rx.next() => { unanswered = 0; match msg {
                    None => return Ok(None),
                    Some(Err(e)) => return Err(e.into()),
                    Some(Ok(Message::Close(frame))) => {
                        return Ok(frame.map(|f| u16::from(f.code)));
                    }
                    Some(Ok(Message::Text(text))) => {
                        if let Ok(v) = serde_json::from_str::<serde_json::Value>(text.as_str()) {
                            let kind = v["type"].as_str().unwrap_or_default().to_owned();
                            if kind.starts_with("control.") {
                                crate::remote::on_server_message(app, v);
                            } else if kind.starts_with("chat.") {
                                crate::chat::on_server_message(app, v);
                            } else if kind.starts_with("action.") {
                                crate::repair::on_server_message(app, v);
                            }
                        }
                    }
                    Some(Ok(_)) => {}
                } }
            }
        }
    }
    .await;
    *OUTBOX.locked() = None;
    crate::remote::connection_lost(app);
    result
}

#[cfg(test)]
mod tests {
    use super::moved_base;

    #[test]
    fn redirect_gives_the_new_address() {
        assert_eq!(moved_base("https://nouveau.fr/api/agent/me").as_deref(), Some("https://nouveau.fr"));
        assert_eq!(moved_base("https://nouveau.fr:8443/aide/api/agent/me").as_deref(), Some("https://nouveau.fr:8443/aide"));
        assert_eq!(moved_base("https://nouveau.fr/").as_deref(), Some("https://nouveau.fr"));
        assert_eq!(moved_base("/login"), None);
    }
}
