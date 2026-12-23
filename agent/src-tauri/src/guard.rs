//! Bouclier anti-arnaque.
//!
//! Surveille, toutes les 2 secondes et sans rien envoyer d'autre au serveur que les alertes :
//! - le lancement d'un logiciel de prise en main à distance (AnyDesk, TeamViewer…) : la méthode des faux
//!   « supports techniques » qui appellent les personnes âgées ;
//! - une page de navigateur qui ressemble à une fausse alerte de sécurité (souvent en plein écran, avec un numéro),
//!   repérée à son titre puis au texte affiché, lu en local par la reconnaissance de texte de Windows ;
//! - une page de banque ouverte pendant qu'un logiciel de prise en main tourne.
//!
//! L'aidant est prévenu tout de suite ; la personne voit un grand avertissement, sauf pour un outil que l'aidant a
//! déclaré utiliser lui-même (le serveur répond alors `suppress`).
use std::collections::{HashMap, HashSet};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use sysinfo::{Pid, ProcessRefreshKind, ProcessesToUpdate, System, UpdateKind};
use tauri::{AppHandle, Manager};

use crate::resilience::{self, LockExt};
use crate::AppState;

/// Logiciels de prise en main à distance (noms d'exécutables, en minuscules).
pub const REMOTE_TOOLS: &[(&str, &str)] = &[
    ("anydesk.exe", "AnyDesk"),
    ("teamviewer.exe", "TeamViewer"),
    ("teamviewerqs.exe", "TeamViewer QuickSupport"),
    ("tv_w32.exe", "TeamViewer"),
    ("ultraviewer_desktop.exe", "UltraViewer"),
    ("rustdesk.exe", "RustDesk"),
    ("supremo.exe", "Supremo"),
    ("aa_v3.exe", "Ammyy Admin"),
    ("ammyy_admin.exe", "Ammyy Admin"),
    ("screenconnect.windowsclient.exe", "ScreenConnect"),
    ("screenconnect.clientservice.exe", "ScreenConnect"),
    ("connectwisecontrol.client.exe", "ConnectWise"),
    ("lmi_rescue.exe", "LogMeIn Rescue"),
    ("logmein.exe", "LogMeIn"),
    ("quickassist.exe", "Assistance rapide"),
    ("rutserv.exe", "Remote Utilities"),
    ("rfusclient.exe", "Remote Utilities"),
    ("client32.exe", "NetSupport"),
    ("sunloginclient.exe", "Sunlogin"),
    ("awesun.exe", "AweSun"),
    ("todesk.exe", "ToDesk"),
    ("dwagent.exe", "DWService"),
    ("getscreen.exe", "Getscreen"),
    ("iperiusremote.exe", "Iperius Remote"),
    ("hoptodesk.exe", "HopToDesk"),
    ("aeroadmin.exe", "AeroAdmin"),
    ("zaservice.exe", "Zoho Assist"),
    ("strwinclt.exe", "Splashtop"),
];

pub const BROWSERS: &[&str] =
    &["msedge.exe", "chrome.exe", "firefox.exe", "opera.exe", "brave.exe", "iexplore.exe", "vivaldi.exe", "opera_gx.exe"];

// Textes des fausses alertes, dans les six langues de Help Me. (fr, en, es, de, it, pt), écrits comme les renvoie `plain` :
// minuscules, sans accents (ß → ss), tirets remplacés par des espaces.
// Jamais « support Microsoft » seul, dans aucune langue : c'est le titre du vrai site d'aide de Microsoft.

/// Titres typiques des fausses alertes.
const SCAM_STRONG: &[&str] = &[
    "support technique microsoft", "assistance microsoft", "windows defender security",
    "alerte de securite windows", "alerte de securite microsoft", "virus detecte", "virus detected",
    "your computer has been blocked", "erreur de securite", "security error",
    "pornographic spyware", "logiciel espion detecte", "spyware detected",
    // espagnol
    "alerta de seguridad de windows", "alerta de seguridad de microsoft", "alerta de windows defender", "virus detectado",
    "spyware detectado", "programa espia detectado", "spyware pornografico",
    // allemand
    "windows sicherheitswarnung", "microsoft sicherheitswarnung", "windows defender sicherheit", "virus erkannt",
    "virenwarnung", "spyware erkannt", "pornografische spyware",
    // italien
    "avviso di sicurezza di windows", "avviso di sicurezza windows", "avviso di sicurezza di microsoft",
    "avviso di sicurezza microsoft", "allarme di sicurezza windows", "virus rilevato", "spyware rilevato",
    // portugais
    "alerta de seguranca do windows", "alerta de seguranca da microsoft", "virus detetado", "spyware detetado",
];
/// Phrases typiques du texte des fausses alertes (lu à l'écran) : plus longues, pour ne pas confondre avec un article
/// qui parlerait de virus.
const SCAM_TEXT: &[&str] = &[
    "appelez le support", "appelez le service technique",
    "appelez un technicien", "contactez le support microsoft", "call microsoft support",
    "call support immediately", "votre ordinateur est bloque", "votre ordinateur a ete bloque", "votre pc est bloque",
    "votre pc a ete bloque", "acces a cet ordinateur a ete bloque", "acces a ce pc a ete bloque",
    "access to this pc has been blocked", "your computer has been locked", "votre ordinateur est infecte",
    "votre pc est infecte", "your pc is infected", "your computer is infected",
    "cheval de troie detecte", "trojan detected",
    "vos donnees personnelles sont en danger", "votre licence windows a expire",
    "your windows license has expired", "support technique windows",
    // espagnol (« su » et « tu » : les deux se rencontrent)
    "no apague ni reinicie", "no reinicie su", "llame al soporte", "llame al servicio tecnico", "llame a microsoft",
    "contacte con el soporte de microsoft", "contacte al soporte de microsoft",
    "su equipo ha sido bloqueado", "tu equipo ha sido bloqueado", "su ordenador ha sido bloqueado",
    "tu ordenador ha sido bloqueado", "su computadora ha sido bloqueada", "tu computadora ha sido bloqueada",
    "su pc ha sido bloqueado", "tu pc ha sido bloqueado", "su equipo esta bloqueado", "su ordenador esta bloqueado",
    "su pc esta bloqueado", "su equipo esta infectado", "tu equipo esta infectado", "su ordenador esta infectado",
    "tu ordenador esta infectado", "su computadora esta infectada", "tu computadora esta infectada",
    "su pc esta infectado", "tu pc esta infectado", "acceso a este equipo ha sido bloqueado",
    "acceso a este ordenador ha sido bloqueado", "acceso a este pc ha sido bloqueado", "acceso a esta pc ha sido bloqueado",
    "troyano detectado", "sus datos personales estan en peligro", "sus datos personales estan en riesgo",
    "su licencia de windows ha caducado", "soporte tecnico de windows",
    // allemand
    "schalten sie ihren computer nicht aus",
    "schalten sie ihren pc nicht aus", "starten sie ihren computer nicht neu", "starten sie ihren pc nicht neu",
    "rufen sie den support", "rufen sie den technischen support", "rufen sie den microsoft support",
    "rufen sie den windows support", "rufen sie microsoft", "kontaktieren sie den microsoft support",
    "ihr computer wurde gesperrt", "ihr computer wurde blockiert", "ihr computer ist gesperrt",
    "ihr computer ist blockiert", "ihr pc wurde gesperrt", "ihr pc wurde blockiert", "ihr pc ist gesperrt",
    "ihr pc ist blockiert", "ihr computer ist infiziert", "ihr computer wurde infiziert", "ihr pc ist infiziert",
    "ihr pc wurde infiziert", "ihr computer ist mit viren", "ihr pc ist mit viren", "zugriff auf diesen pc wurde",
    "zugriff auf diesen computer wurde", "trojaner erkannt", "trojaner gefunden", "trojaner entdeckt",
    "ihre personlichen daten sind in gefahr", "ihre windows lizenz ist abgelaufen", "technischer support von windows",
    "windows technischer support",
    // italien
    "non spegnere ne riavviare", "non spegnere o riavviare", "chiama il supporto",
    "chiami il supporto", "chiamare il supporto", "chiama l'assistenza microsoft", "chiamare l'assistenza microsoft",
    "contatta il supporto microsoft", "contattare il supporto microsoft", "computer e stato bloccato",
    "pc e stato bloccato", "computer e bloccato", "pc e bloccato", "computer e infetto", "pc e infetto",
    "computer e stato infettato", "pc e stato infettato", "trojan rilevato",
    "dati personali sono in pericolo", "dati personali sono a rischio", "licenza di windows e scaduta",
    "supporto tecnico windows", "supporto tecnico di windows",
    // portugais (Portugal et Brésil)
    "nao desligue nem reinicie", "nao reinicie o computador",
    "ligue para o suporte", "contacte o suporte da microsoft", "seu computador foi bloqueado", "seu pc foi bloqueado",
    "seu computador esta bloqueado", "seu pc esta bloqueado", "seu computador esta infetado",
    "seu computador esta infectado", "seu pc esta infetado", "seu pc esta infectado",
    "acesso a este computador foi bloqueado", "acesso a este pc foi bloqueado", "trojan detetado", "trojan detectado",
    "dados pessoais estao em perigo", "dados pessoais estao em risco", "licenca do windows expirou",
    "suporte tecnico do windows",
];
/// Phrases pressantes d'une fausse alerte, mais qu'une page honnête dit aussi : « appelez immédiatement le 15 » (santé),
/// « ne fermez pas cette page » (paiement en cours). Ne comptent que si l'ordinateur, un virus ou Microsoft est nommé
/// juste à côté.
const PRESSING: &[&str] = &[
    "appelez immediatement", "contactez immediatement", "call immediately", "llame inmediatamente",
    "llame de inmediato", "contacte inmediatamente", "rufen sie sofort", "rufen sie umgehend",
    "kontaktieren sie sofort", "chiama immediatamente", "chiami immediatamente", "chiamare immediatamente",
    "contatta immediatamente", "ligue imediatamente", "contacte imediatamente", "ne fermez pas cette page",
    "ne fermez pas cette fenetre", "ne pas fermer cette page", "do not close this page", "do not close this window",
    "no cierre esta pagina", "no cierres esta pagina", "no cierre esta ventana", "no cierres esta ventana",
    "schliessen sie diese seite nicht", "schliessen sie dieses fenster nicht", "non chiudere questa pagina",
    "non chiuda questa pagina", "non chiudere questa finestra", "non chiuda questa finestra", "nao feche esta pagina",
    "nao feche esta janela", "ne pas redemarrer", "do not restart", "toll free", "numero d'assistance gratuit",
    "vos informations bancaires",
];
/// Mots d'alerte regroupés par idée : « alerte » contient « alert » et ne doit compter qu'une fois.
const SCAM_IDEAS: &[&[&str]] = &[
    MACHINE_BRAND, MACHINE_ILL,
    &["securite", "security", "seguridad", "sicherheit", "sicurezza", "seguranca"],
    &["alert", "warning", "warnung", "avviso", "aviso", "advertencia", "allarme"],
    &["bloque", "blocked", "gesperrt", "blockiert", "bloccat"],
];
const MACHINE_BRAND: &[&str] = &["microsoft", "windows", "defender"];
const MACHINE_ILL: &[&str] = &["virus", "trojan", "cheval de troie", "troyano", "spyware", "malware", "infect", "infizier", "infett", "infetad"];
const MACHINE_NAMES: &[&str] = &["ordinateur", "computer", "ordenador", "computadora", "computador", "equipo"];
/// Juste avant une phrase suspecte, ces mots annoncent un conseil (« Comment savoir si votre PC est infecté »).
const CONDITIONAL: &[&str] = &["si", "if", "whether", "when", "quand", "lorsque", "cuando", "ob", "wenn", "falls", "se", "quando", "que", "that", "dass"];
/// Lignes lues autour d'un numéro de téléphone pour y chercher les mots d'alerte.
const PHONE_CONTEXT_LINES: usize = 2;
const BANKS: &[&str] = &[
    "banque", "bank", "credit agricole", "credit mutuel", "caisse d'epargne", "bnp", "societe generale", "lcl",
    "la banque postale", "labanquepostale", "boursorama", "boursobank", "cic", "hello bank", "fortuneo", "ing direct",
    "monabanq", "shine", "revolut", "paypal", "ameli", "impots.gouv", "mon espace client", "virement",
    "banco", "banca", "santander", "bbva", "sparkasse", "raiffeisen", "n26", "uberweisung", "unicredit", "intesa sanpaolo",
    "poste italiane", "postepay", "bonifico", "caixa", "millennium bcp", "transferencia",
];

static PENDING: Mutex<Option<Value>> = Mutex::new(None);

/// Alerte affichée dans la fenêtre d'avertissement (lue par la page).
pub fn pending() -> Option<Value> {
    PENDING.locked().clone()
}

fn fold(s: &str) -> String {
    s.to_lowercase()
        .replace('ß', "ss")
        .chars()
        .map(|c| match c {
            'à' | 'â' | 'ä' | 'á' | 'ã' => 'a',
            'é' | 'è' | 'ê' | 'ë' => 'e',
            'î' | 'ï' | 'í' | 'ì' => 'i',
            'ô' | 'ö' | 'ó' | 'ò' | 'õ' => 'o',
            'ù' | 'û' | 'ü' | 'ú' => 'u',
            'ç' => 'c',
            'ñ' => 'n',
            '’' => '\'',
            _ => c,
        })
        .collect()
}

/// Texte prêt à être comparé aux listes : `fold`, puis tirets et espaces répétés ramenés à une espace, ligne par ligne
/// (« Windows-Sicherheitswarnung », « Windows Defender – Security »).
fn plain(s: &str) -> String {
    fold(s)
        .lines()
        .map(|l| l.split(|c: char| c.is_whitespace() || "-–—_".contains(c)).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" "))
        .collect::<Vec<_>>()
        .join("\n")
}

fn has_any(text: &str, words: &[&str]) -> bool {
    words.iter().any(|k| text.contains(k))
}

/// La phrase est-elle affirmée dans cette ligne (et pas dans un conseil : « … si votre ordinateur est infecté ») ?
fn states(line: &str, phrases: &[&str]) -> bool {
    phrases.iter().any(|k| {
        line.match_indices(k).any(|(i, _)| {
            let mut before = line[..i].split_whitespace().rev();
            // un seul mot peut s'intercaler : « se il computer è infetto », « if your PC… »
            !before.by_ref().take(2).any(|w| CONDITIONAL.contains(&w))
        })
    })
}

fn ideas(text: &str) -> usize {
    SCAM_IDEAS.iter().filter(|g| has_any(text, g)).count()
}

/// Une phrase pressante, à propos de l'ordinateur (et pas d'une urgence médicale ni d'un paiement).
fn pressing(line: &str, around: &str) -> bool {
    has_any(line, PRESSING) && [MACHINE_BRAND, MACHINE_ILL, MACHINE_NAMES].iter().any(|g| has_any(around, g))
}

/// Un numéro de téléphone dans un titre de page : signe classique des faux supports.
fn has_phone_number(title: &str) -> bool {
    let digits: Vec<char> = title.chars().filter(|c| c.is_ascii_digit() || *c == '+').collect();
    let count = digits.iter().filter(|c| c.is_ascii_digit()).count();
    find_phone(title)
        || (count >= 9 && (title.contains('+') || title.contains("0 8") || title.contains("08") || title.contains("01") || count >= 10))
}

/// En plein écran, un seul mot ne suffit pas (« Sécurité routière » en vidéo) : le texte de la page est lu de toute façon.
pub fn looks_like_scam(title: &str, fullscreen: bool) -> bool {
    let t = plain(title);
    states(&t, SCAM_STRONG)
        || states(&t, SCAM_TEXT)
        || pressing(&t, &t)
        || (has_phone_number(&fold(title)) && ideas(&t) > 0)
        || (fullscreen && ideas(&t) >= 2)
}

/// Numéro de téléphone mis en avant dans un texte (0X XX XX XX XX, 0800…, +33…, 900 XXX XXX, 1-8XX…), pas une date ni un prix.
fn find_phone(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '+' || chars[i].is_ascii_digit() {
            let start = chars[i];
            let mut digits = 0;
            let mut j = i;
            while j < chars.len() && (chars[j].is_ascii_digit() || (j > i && " .-()".contains(chars[j])) || (j == i && chars[j] == '+')) {
                if chars[j].is_ascii_digit() {
                    digits += 1;
                }
                j += 1;
            }
            let first_digit = chars[i..j].iter().find(|c| c.is_ascii_digit()).copied();
            let phone = match (start, first_digit) {
                ('+', _) => (10..=13).contains(&digits),
                (_, Some('0')) => (10..=12).contains(&digits),   // France et Italie 10 ; Allemagne et Royaume-Uni jusqu'à 12
                (_, Some('1')) => digits == 11,
                (_, Some('8' | '9')) => digits == 9,             // Espagne, Portugal, numéros verts italiens
                _ => false,
            };
            if phone {
                return true;
            }
            i = j.max(i + 1);
        } else {
            i += 1;
        }
    }
    false
}

/// Le texte affiché ressemble-t-il à une fausse alerte ? Renvoie la phrase repérée (pour l'aidant).
pub fn scam_in_text(text: &str) -> Option<String> {
    let folded = fold(text);
    let raw: Vec<&str> = folded.lines().collect();
    let lines: Vec<String> = raw.iter().map(|l| plain(l)).collect();
    let around = |i: usize| lines[i.saturating_sub(PHONE_CONTEXT_LINES)..(i + PHONE_CONTEXT_LINES + 1).min(lines.len())].join("\n");
    let found = lines.iter().position(|l| states(l, SCAM_TEXT) || states(l, SCAM_STRONG))
        .or_else(|| (0..lines.len()).find(|&i| pressing(&lines[i], &around(i))))
        // Un numéro de téléphone entouré d'au moins deux idées d'alerte différentes, dont l'ordinateur lui-même, dans les
        // lignes voisines. Pas dans toute la page : une boîte mail ou un site d'actualité contient souvent un numéro d'un
        // côté et le mot « Microsoft » ou « alerte » de l'autre, sans aucun rapport ; et une banque affiche « Alerte
        // sécurité » à côté de son numéro.
        .or_else(|| (0..lines.len()).find(|&i| {
            if !find_phone(raw[i]) {
                return false;
            }
            let near = around(i);
            ideas(&near) >= 2 && (has_any(&near, MACHINE_BRAND) || has_any(&near, MACHINE_ILL))
        }));
    found.map(|i| raw[i].trim().chars().take(160).collect())
}

pub fn looks_like_bank(title: &str) -> bool {
    let t = fold(title);
    BANKS.iter().any(|k| t.contains(k))
}

/// La fenêtre au premier plan occupe-t-elle tout l'écran (plein écran forcé par une page piégée) ?
#[cfg(windows)]
fn foreground_fullscreen() -> bool {
    use windows::Win32::Foundation::RECT;
    use windows::Win32::Graphics::Gdi::{GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTONEAREST};
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowRect};
    unsafe {
        let hwnd = GetForegroundWindow();
        if hwnd.is_invalid() {
            return false;
        }
        let mut r = RECT::default();
        if GetWindowRect(hwnd, &mut r).is_err() {
            return false;
        }
        let mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
        let mut info = MONITORINFO { cbSize: std::mem::size_of::<MONITORINFO>() as u32, ..Default::default() };
        if !GetMonitorInfoW(mon, &mut info).as_bool() {
            return false;
        }
        let m = info.rcMonitor;
        r.left <= m.left && r.top <= m.top && r.right >= m.right && r.bottom >= m.bottom
    }
}
#[cfg(not(windows))]
fn foreground_fullscreen() -> bool {
    false
}

struct Watch {
    sys: System,
    known_pids: HashSet<u32>,
    last_alert: HashMap<String, Instant>,
    allowed: HashSet<String>,
    /// dernière lecture du texte à l'écran : (fenêtre, titre, moment)
    last_ocr: Option<(u32, String, Instant)>,
}

impl Watch {
    fn cooled(&mut self, key: &str, every: Duration) -> bool {
        match self.last_alert.get(key) {
            Some(t) if t.elapsed() < every => false,
            _ => {
                self.last_alert.insert(key.to_owned(), Instant::now());
                true
            }
        }
    }
}

pub fn spawn(app: AppHandle) {
    let mut watch: Option<Watch> = None;
    resilience::spawn_ticker("anti-arnaque", Duration::from_secs(2), move || {
        if app.state::<AppState>().creds.locked().is_none() {
            return;
        }
        if watch.is_none() {
            let Ok(sys) = System::new() else { return }; // réessayé au prochain passage
            watch = Some(Watch { sys, known_pids: HashSet::new(), last_alert: HashMap::new(), allowed: HashSet::new(), last_ocr: None });
        }
        if let Some(w) = watch.as_mut() {
            tick(&app, w);
        }
    });
}

fn tick(app: &AppHandle, w: &mut Watch) {
    w.sys.refresh_processes_specifics(ProcessesToUpdate::All, true, ProcessRefreshKind::nothing().with_exe(UpdateKind::Never));
    let mut running_tools: Vec<(&str, &str)> = Vec::new();
    let mut alive = HashSet::new();
    let found: Vec<(u32, &str, &str)> = w
        .sys
        .processes()
        .iter()
        .filter_map(|(pid, p)| {
            let name = p.name().to_string_lossy().to_lowercase();
            REMOTE_TOOLS.iter().find(|(e, _)| *e == name).map(|&(e, l)| (pid.as_u32(), e, l))
        })
        .collect();
    for (pid, exe, label) in found {
        {
            alive.insert(pid);
            running_tools.push((exe, label));
            if w.known_pids.insert(pid) && !w.allowed.contains(exe) && w.cooled(exe, Duration::from_secs(1800)) {
                raise(app, json!({
                    "kind": "remote_tool", "severity": "warning", "tool": exe, "label": label,
                    "title": format!("{label} vient de s'ouvrir"),
                    "detail": format!("Logiciel de prise en main à distance ({exe}). Si un inconnu a demandé de l'installer, c'est une arnaque."),
                }), w);
            }
        }
    }
    w.known_pids.retain(|p| alive.contains(p));

    let active = app.state::<AppState>().active.locked().clone();
    if active.title.is_empty() {
        return;
    }
    let exe = w
        .sys
        .process(Pid::from_u32(active.pid))
        .map(|p| p.name().to_string_lossy().to_lowercase())
        .unwrap_or_default();
    if !BROWSERS.contains(&exe.as_str()) {
        return;
    }
    let fullscreen = foreground_fullscreen();
    let scam_key = format!("scam:{}", active.pid);
    if looks_like_scam(&active.title, fullscreen) && w.cooled(&scam_key, Duration::from_secs(600)) {
        raise(app, json!({
            "kind": "scam_page", "severity": "critical", "browser": exe,
            "title": "Fausse alerte de sécurité à l'écran",
            "detail": format!("Page : « {} »", active.title.chars().take(160).collect::<String>()),
            "evidence": active.title.chars().take(160).collect::<String>(), "evidence_source": "title",
        }), w);
    } else if ocr_due(w, active.pid, &active.title, fullscreen) {
        // Lecture du texte de la page : nouvelle page, ou page en plein écran (relue toutes les 6 s).
        w.last_ocr = Some((active.pid, active.title.clone(), Instant::now()));
        if let Some(phrase) = read_screen().as_deref().and_then(scam_in_text) {
            if w.cooled(&scam_key, Duration::from_secs(600)) {
                raise(app, json!({
                    "kind": "scam_page", "severity": "critical", "browser": exe,
                    "title": "Fausse alerte de sécurité à l'écran",
                    "detail": format!("Texte affiché : « {phrase} »"),
                    "evidence": phrase.chars().take(160).collect::<String>(), "evidence_source": "screen",
                }), w);
            }
        }
    }
    let foreign: Vec<_> = running_tools.iter().filter(|(e, _)| !w.allowed.contains(*e)).cloned().collect();
    if let Some(&(tool, label)) = foreign.first() {
        if looks_like_bank(&active.title) && w.cooled("bank", Duration::from_secs(900)) {
            raise(app, json!({
                "kind": "remote_banking", "severity": "critical", "tool": tool, "label": label, "browser": exe,
                "title": format!("Banque ouverte pendant que {label} tourne"),
                "detail": format!("Page : « {} »", active.title.chars().take(160).collect::<String>()),
                "evidence": active.title.chars().take(160).collect::<String>(), "evidence_source": "title",
            }), w);
        }
    }
}

/// Faut-il relire le texte à l'écran ? Jamais plus d'une fois toutes les 6 s ; une page normale n'est lue
/// qu'une fois (2 s après son ouverture, le temps qu'elle s'affiche), une page en plein écran est relue.
fn ocr_due(w: &Watch, pid: u32, title: &str, fullscreen: bool) -> bool {
    match &w.last_ocr {
        None => true,
        Some((p, t, at)) => {
            let elapsed = at.elapsed();
            if elapsed < Duration::from_secs(6) {
                return false;
            }
            *p != pid || t != title || fullscreen || elapsed > Duration::from_secs(120)
        }
    }
}

#[cfg(windows)]
fn read_screen() -> Option<String> {
    crate::ocr::foreground_text()
}
#[cfg(not(windows))]
fn read_screen() -> Option<String> {
    None
}

/// Prévient l'aidant puis, sauf outil autorisé, affiche l'avertissement à la personne.
fn raise(app: &AppHandle, alert: Value, w: &mut Watch) {
    log::warn!("alerte anti-arnaque : {}", alert["title"]);
    let app = app.clone();
    let tool = alert["tool"].as_str().unwrap_or_default().to_owned();
    let suppressed = tauri::async_runtime::block_on(async { report(&app, &alert).await });
    if suppressed {
        w.allowed.insert(tool);
        return;
    }
    *PENDING.locked() = Some(alert);
    let a = app.clone();
    let _ = app.run_on_main_thread(move || crate::alert::open(&a, "alert"));
}

/// Envoie l'alerte au serveur ; renvoie true si l'aidant a autorisé cet outil.
async fn report(app: &AppHandle, alert: &Value) -> bool {
    let Ok((server, token)) = crate::chat::auth(app) else { return false };
    let body = json!({
        "kind": alert["kind"], "severity": alert["severity"], "title": alert["title"],
        "detail": alert["detail"], "tool": alert["tool"].as_str().unwrap_or_default(),
    });
    let resp = crate::net::client()
        .post(format!("{server}/api/agent/alerts"))
        .bearer_auth(token)
        .json(&body)
        .timeout(Duration::from_secs(8))
        .send()
        .await;
    match resp {
        Ok(r) if r.status().is_success() => r.json::<Value>().await.ok().and_then(|v| v["suppress"].as_bool()).unwrap_or(false),
        _ => false, // hors ligne : on protège quand même la personne
    }
}

/// Ferme les processus portant l'un de ces noms (sessions de l'utilisateur ; renvoie le nombre fermé).
pub fn kill_by_names(names: &[&str]) -> usize {
    let Ok(mut sys) = System::new() else { return 0 };
    sys.refresh_processes(ProcessesToUpdate::All, true);
    let own = std::process::id();
    sys.processes()
        .values()
        .filter(|p| p.pid().as_u32() != own && names.contains(&p.name().to_string_lossy().to_lowercase().as_str()))
        .filter(|p| p.kill())
        .count()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn scam_titles() {
        assert!(looks_like_scam("Alerte de sécurité Windows - Appelez le 09 70 01 23 45", false));
        assert!(looks_like_scam("Microsoft Support - Your PC is infected", false));
        assert!(looks_like_scam("Windows Security", true));
        assert!(!looks_like_scam("Sécurité routière : les bons gestes - YouTube", true));
        assert!(!looks_like_scam("Microsoft Support", false));                     // le vrai site d'aide de Microsoft
        assert!(!looks_like_scam("Comment savoir si votre ordinateur est infecté ?", false));
        assert!(!looks_like_scam("Windows Security", false));
        assert!(!looks_like_scam("Recette de la tarte aux pommes - Marmiton", true));
        assert!(!looks_like_scam("Météo Marseille 13000", false));
        assert!(looks_like_bank("Crédit Agricole - Mes comptes"));
        assert!(looks_like_bank("Startseite - Sparkasse"));
        assert!(!looks_like_bank("YouTube"));
    }

    #[test]
    fn scam_page_text() {
        let fake = "Windows Defender - Alerte de sécurité\nAccès à cet ordinateur a été bloqué pour des raisons de sécurité.\nNe fermez pas cette page.";
        assert!(scam_in_text(fake).is_some());
        let phone = "Alerte : virus Trojan\nAppelez le 09 70 01 23 45 (appel gratuit)\nMicrosoft";
        assert!(scam_in_text(phone).is_some());
        let news = "Un nouveau virus informatique touche les entreprises\nPublié le 12/03/2026 à 14:30\nPrix : 1 299,00 €";
        assert!(scam_in_text(news).is_none());
        let recipe = "Tarte aux pommes\nPréparation : 30 min\nAppelez-nous au 04 91 00 00 00 pour réserver";
        assert!(scam_in_text(recipe).is_none());
        // boîte mail : un numéro dans un message, « Alertes » et « Microsoft » ailleurs dans la page
        let inbox = "Alertes\nMicrosoft Outlook\nBoîte de réception\nCourtier\nProgramme de la semaine\nNewsletter\n\
                     Points de swap pour cette semaine - +33 1 53 89 63 30\nCher(e) client(e), nous avons préparé les tableaux";
        assert!(scam_in_text(inbox).is_none());
        // « alerte » ne compte pas deux fois (il contient « alert »)
        assert!(scam_in_text("Alerte\nAppelez le 01 53 89 63 30").is_none());
        // santé : « appelez immédiatement » ne parle pas de l'ordinateur
        assert!(scam_in_text("Signes d'un AVC\nAppelez immédiatement le 15 ou le 112").is_none());
        assert!(scam_in_text("Votre PC est ralenti par un virus\nAppelez immédiatement").is_some());
        // paiement en cours
        assert!(scam_in_text("Paiement sécurisé\nNe fermez pas cette page, votre banque vérifie le paiement.").is_none());
        // une banque qui prévient ses clients
        assert!(scam_in_text("Alerte sécurité : attention aux faux conseillers\nOpposition carte : 09 69 39 92 91").is_none());
        assert!(find_phone("appelez le +33 9 70 01 23 45"));
        assert!(!find_phone("le 12/03/2026 à 14:30"));
    }

    /// Les mêmes pièges, en espagnol, allemand, italien et portugais.
    #[test]
    fn scam_other_languages() {
        for page in [
            "Alerta de seguridad de Windows\nEl acceso a este PC ha sido bloqueado por razones de seguridad.\nLlame al soporte técnico: 900 123 456",
            "Su ordenador está infectado con un troyano",
            "No cierre esta ventana ni apague su equipo",
            "Microsoft\nSe ha encontrado un virus\n+34 900 123 456",
            "Der Zugriff auf diesen PC wurde aus Sicherheitsgründen gesperrt",
            "Ihr Computer wurde gesperrt. Schließen Sie diese Seite nicht!",
            "Windows-Sicherheitswarnung",
            "Warnung: Virus auf Ihrem PC\nRufen Sie sofort an: 0800 123 4567",
            "Il tuo computer è stato bloccato",
            "Avviso di sicurezza di Windows\nNon chiudere questa pagina",
            "Attenzione, virus nel computer\nChiami immediatamente 800 123 456",
            "O seu computador foi bloqueado por motivos de segurança",
            "Alerta de segurança do Windows: não feche esta janela",
            "Microsoft: vírus encontrado\nLigue 800 123 456",
        ] {
            assert!(scam_in_text(page).is_some(), "non repéré : {page}");
        }
        for title in ["Windows-Sicherheitswarnung", "Alerta de seguridad de Windows", "Avviso di sicurezza di Windows", "Vírus detetado"] {
            assert!(looks_like_scam(title, false), "titre non repéré : {title}");
        }
        for page in [
            // les vrais sites d'aide de Microsoft
            "Soporte técnico de Microsoft", "Microsoft-Support", "Supporto tecnico Microsoft", "Suporte da Microsoft",
            // conseils et actualité
            "Cómo saber si su ordenador está infectado", "Woran Sie erkennen, ob Ihr Computer infiziert ist",
            "Come capire se il computer è infetto", "Como saber se o seu computador está infetado",
            "Un nuevo virus afecta a las empresas\nPublicado el 12/03/2026 a las 14:30\nPrecio: 1.299,00 €",
            // santé et urgences
            "Síntomas de un ictus\nLlame inmediatamente al 112", "Schlaganfall erkennen\nRufen Sie sofort den Notruf 112",
            "Sintomi di un infarto\nChiama immediatamente il 112", "Sinais de AVC\nLigue imediatamente para o 112",
            // une banque, un restaurant
            "Aviso de seguridad: cuidado con los falsos asesores\nBloqueo de tarjeta: 900 123 456",
            "Tischreservierung\nRufen Sie uns an: 030 1234567", "Prenotazioni\nTelefono 06 1234 5678",
        ] {
            assert!(scam_in_text(page).is_none(), "fausse alerte : {page}");
        }
        for title in ["Sicherheit im Straßenverkehr - YouTube", "Seguridad Social - Mis trámites", "Microsoft-Support"] {
            assert!(!looks_like_scam(title, true), "fausse alerte : {title}");
        }
    }
}
