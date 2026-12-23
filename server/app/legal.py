"""Pages légales : mentions légales (LCEN, art. 6), politique de confidentialité (RGPD, art. 13 et 14),
conditions générales d'utilisation. Le contenu suit la configuration réelle du serveur (IA, durées de
conservation) et l'identité de l'exploitant (HELPME_LEGAL_*) ; un champ non renseigné s'affiche « à compléter ».

Ces textes sont un modèle soigné, pas un avis juridique : l'exploitant reste responsable de leur exactitude.
"""
from html import escape

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from . import relay, relay_usage
from .app_settings import diagnosis_config, relay_limits
from .compliance import LEGAL_VERSION
from .assets import versioned
from .config import get_settings
from .db import get_db

router = APIRouter(include_in_schema=False)

MISSING = "[à compléter par l'exploitant]"


def _v(value: str) -> str:
    value = (value or "").strip()
    return escape(value) if value else f'<mark>{MISSING}</mark>'


def _days(n: int) -> str:
    if n <= 0:
        return "sans limite de durée (purge désactivée par l'exploitant)"
    if n % 365 == 0:
        years = n // 365
        return "1 an" if years == 1 else f"{years} ans"
    return f"{n} jours"


DOCS = {"notice": "Mentions légales", "privacy": "Confidentialité", "terms": "Conditions"}


def _page(doc: str, title: str, body: str) -> HTMLResponse:
    home = "/"
    tabs = "".join(f'<a href="/legal/{k}"{' aria-current="page"' if k == doc else ""}>{v}</a>' for k, v in DOCS.items())
    html = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} – Help Me.</title>
<meta name="description" content="{escape(title)} de Help Me, l'assistance à distance pour aider ses proches sur leur ordinateur Windows.">
<link rel="canonical" href="{escape(get_settings().public_url.rstrip("/"))}/legal/{doc}">
<link rel="icon" href="/brand/logo/helpme-buoy.svg" type="image/svg+xml"><link rel="stylesheet" href="/assets/legal.css"></head>
<body>
<header class="top"><div class="top__bar">
<a class="brand" href="{home}" aria-label="Help Me, accueil"><img src="/brand/logo/helpme-buoy.svg" alt="" width="32" height="32"><span>Help Me<span class="brand__dot">.</span></span></a>
<nav class="tabs" aria-label="Documents légaux">{tabs}</nav>
<a class="top__app" href="/app">Tableau de bord</a>
</div></header>
<main class="legal">
<h1>{escape(title)}</h1>
<p class="legal-version">Version {LEGAL_VERSION}</p>
{body}
</main></body></html>"""
    return HTMLResponse(versioned(html), headers={"Cache-Control": "no-cache"})


def _operator() -> str:
    s = get_settings()
    return (f"{_v(s.legal_operator)}, {_v(s.legal_address)}"
            f" — contact : {_v(s.legal_email)}")


@router.get("/legal/notice")
def notice():
    s = get_settings()
    rows = [("Éditeur du service", _v(s.legal_operator)), ("Adresse", _v(s.legal_address)),
            ("Contact", _v(s.legal_email)), ("Directeur de la publication", _v(s.legal_publisher)),
            ("Hébergeur", _v(s.legal_host))]
    body = "<dl>" + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"
    body += ("<p>Le logiciel Help Me est distribué sous licence PolyForm Noncommercial 1.0.0. "
             "La police Robfont et le logo Help Me sont la propriété de leur auteur.</p>")
    body += ('<p>Code source et licence : <a href="https://github.com/rob21runner/helpme">github.com/rob21runner/helpme</a>. '
             "Tout usage commercial demande une autorisation écrite de l'auteur.</p>")
    return _page("notice", "Mentions légales", body)


@router.get("/legal/privacy")
def privacy(db: Session = Depends(get_db)):
    s = get_settings()
    diag = diagnosis_config(db)
    ai_cloud = diag["enabled"] and diag["provider"] == "claude"
    ai_local = diag["enabled"] and diag["provider"] != "claude"
    stun_google = "google" in s.ice_servers.lower()
    ai_text = (
        "<p>Le pré-diagnostic par intelligence artificielle est <strong>activé</strong>. Quand un aidant demande "
          "l'analyse d'une demande d'aide "
        + "(rien n'est analysé sans cette demande), la capture d'écran et l'état de la machine sont envoyés à <strong>Anthropic PBC</strong> (États-Unis), "
          "qui les analyse pour le compte de l'exploitant (sous-traitant, article 28 du RGPD). Le transfert hors de "
          "l'Union européenne est encadré par le cadre de protection des données UE–États-Unis et les clauses "
          "contractuelles types de la Commission européenne. Selon ses conditions commerciales, Anthropic n'utilise "
          "pas ces données pour entraîner ses modèles et ne les conserve que pour une durée limitée. Le résultat est "
          "présenté à l'aidant comme une suggestion générée par une IA, à vérifier ; aucune décision n'est prise "
          "automatiquement.</p>"
        if ai_cloud else
        "<p>Le pré-diagnostic par intelligence artificielle est activé et fonctionne sur un serveur d'IA de "
        "l'exploitant : les captures ne sont transmises à aucun tiers. Le résultat est présenté comme une "
        "suggestion générée par une IA, à vérifier.</p>"
        if ai_local else
        "<p>Le pré-diagnostic par intelligence artificielle est <strong>désactivé</strong> : aucune capture n'est "
        "analysée par une IA.</p>")
    recipients = [
        "les aidants avec qui le propriétaire du compte a partagé l'ordinateur (et eux seuls) ;",
        f"l'hébergeur du service : {_v(s.legal_host)} ;",
    ]
    if ai_cloud:
        recipients.append("Anthropic PBC (États-Unis), pour le pré-diagnostic par IA (voir ci-dessus) ;")
    if relay.cloudflare_ready():
        stun_google = False                       # Cloudflare fait aussi ce travail (voir relay.py)
        recipients.append("Cloudflare, Inc. (États-Unis), pour établir une prise en main : son serveur voit l'adresse IP de "
                          "l'ordinateur et de l'aidant et, quand la connexion directe est impossible (souvent en 4G ou "
                          "5G), relaie l'image et le son chiffrés de bout en bout, sans pouvoir les lire ;")
    elif s.turn_urls and s.turn_secret:
        recipients.append(f"{s.turn_operator or 'l’hébergeur du relais de connexion'} : quand la connexion directe est "
                          "impossible, l'image et le son de la prise en main passent par ce relais (TURN), chiffrés de "
                          "bout en bout : il voit les adresses IP, jamais le contenu ;")
    if stun_google:
        recipients.append("Google LLC, dont le serveur STUN voit l'adresse IP de l'ordinateur et de l'aidant au "
                          "moment d'établir une prise en main (aucun contenu ne passe par lui) ;")
    recipients.append("si vous activez les notifications sur un appareil, le service de notification de son navigateur "
                      "(Apple, Google, Mozilla ou Microsoft) : il reçoit un message chiffré qu'il ne peut pas lire, et sait "
                      "seulement qu'une notification est envoyée à cet appareil ;")
    recipients.append("Discord, si vous choisissez d'être prévenu dans un salon ou en message privé : il reçoit le nom que "
                      "vous avez donné à l'ordinateur, la nature de la notification (demande d'aide, message ou alerte) et "
                      "un lien vers votre tableau de bord, jamais le texte d'un message ni une capture d'écran. Dans un "
                      "salon, ses membres voient cette notification ;")
    if s.smtp_host:
        recipients.append("le prestataire d'envoi d'e-mails, pour les messages liés à votre compte "
                          "(confirmation, sécurité, suppression) et, si vous le demandez, pour vous prévenir "
                          "des demandes d'aide, des messages et des alertes ; jamais de publicité.")
    body = f"""
<h2>1. Qui est responsable de vos données ?</h2>
<p>{_operator()}. Pour toute question ou pour exercer vos droits : {_v(s.legal_email)}.</p>

<h2>2. Deux catégories de personnes</h2>
<p><strong>L'aidant</strong> crée un compte et aide un proche à distance. <strong>La personne aidée</strong>
utilise l'ordinateur sur lequel l'application Help Me est installée. L'installation se fait avec son accord :
l'application lui présente, à la première ouverture, ce qu'elle fait sur son ordinateur, avant toute connexion.</p>

<h2>3. Données traitées, finalités et bases légales</h2>
<table>
<thead><tr><th>Données</th><th>Pourquoi</th><th>Base légale</th></tr></thead>
<tbody>
<tr><td>Compte aidant : nom, e-mail, mot de passe (haché, jamais en clair), langue, sessions de
connexion (date, navigateur), acceptation des conditions</td><td>Fournir le service, sécuriser l'accès</td>
<td>Exécution du contrat (art. 6.1.b)</td></tr>
<tr><td>Ordinateur aidé : nom donné par l'aidant, nom de la machine, version de Windows et de l'application,
dernière connexion</td><td>Afficher et joindre l'ordinateur</td><td>Exécution du contrat ; consentement de la
personne aidée (art. 6.1.a)</td></tr>
<tr><td>Demande d'aide (déclenchée par la personne aidée, d'un clic) : capture d'écran, titre de la fenêtre
active, état de la machine (processeur, mémoire, disques, programmes en cours)</td><td>Comprendre le problème et
aider</td><td>Consentement de la personne aidée, qui déclenche elle-même chaque envoi</td></tr>
<tr><td>Messagerie : textes, messages vocaux, images</td><td>Échanger entre l'aidant et la personne aidée</td>
<td>Consentement ; exécution du contrat</td></tr>
<tr><td>Prise en main à distance : image de l'écran, son du micro et texte que l'aidant copie ou colle pendant l'aide,
en direct, chiffrés de bout en bout et transmis directement entre les deux appareils ; <em>ils ne sont pas
enregistrés</em>. Un journal garde qui, quand et combien de temps</td><td>Dépanner ; tracer les accès</td><td>Consentement de la personne aidée,
demandé à chaque fois ; intérêt légitime (sécurité) pour le journal</td></tr>
{"<tr><td>Relais de connexion, quand la connexion directe est impossible : pour chaque aidant et chaque mois, nombre de prises en main relayées, durée et volume</td><td>Limiter le coût du relais et les abus</td><td>Intérêt légitime (maîtrise des coûts, sécurité)</td></tr>" if relay.ready() else ""}
<tr><td>Bouclier anti-arnaque : l'application regarde en local, sur l'ordinateur, les programmes lancés, le
titre de la fenêtre et le texte affiché. Rien n'est envoyé, sauf en cas d'alerte : le type d'alerte, le
programme concerné et la courte phrase suspecte repérée</td><td>Protéger la personne aidée contre les arnaques
(faux supports techniques)</td><td>Intérêt vital et légitime de la personne aidée ; consentement donné à
l'installation</td></tr>
<tr><td>Journal technique du serveur : adresse IP, date, adresse demandée</td><td>Faire fonctionner et sécuriser le
service</td><td>Intérêt légitime (sécurité)</td></tr>
<tr><td>Réparations en un clic : action demandée, résultat</td><td>Dépanner ; tracer</td><td>Exécution du contrat
; intérêt légitime</td></tr>
</tbody></table>
<p>Aucune donnée n'est vendue, utilisée à des fins publicitaires ni pour profiler qui que ce soit.</p>

<h2>4. Intelligence artificielle</h2>
{ai_text}

<h2>5. Durées de conservation</h2>
<p>Les données sont supprimées automatiquement à l'échéance :</p>
<ul>
<li>demandes d'aide (captures d'écran, état de la machine, pré-diagnostic) : {_days(s.retention_snapshots_days)} ;</li>
<li>messages (textes, vocaux, images) : {_days(s.retention_messages_days)} ;</li>
<li>alertes de sécurité : {_days(s.retention_alerts_days)} ;</li>
<li>journaux de prise en main et de réparations : {_days(s.retention_logs_days)} ;</li>
<li>ordinateur retiré : ses données sont effacées au retrait, sa fiche {_days(s.retention_revoked_days)} plus tard ;</li>
<li>ordinateur confié à un autre aidant : ses données sont effacées au changement, le nouvel aidant ne les voit pas ;</li>
<li>sessions de connexion : jusqu'à leur expiration ({s.session_days} jours au plus) ;</li>
<li>adresse de notification d'un appareil : jusqu'à ce que vous désactiviez les notifications ou vous déconnectiez sur cet appareil, au plus un an sans l'utiliser ;</li>
<li>réglages de vos autres notifications (e-mail, Discord) : jusqu'à ce que vous les retiriez ou supprimiez votre compte ;</li>
{f"<li>usage du relais de connexion : {relay_usage.KEEP_MONTHS} mois ;</li>" if relay.ready() else ""}
<li>inscription jamais confirmée : 24 heures, puis effacée au passage suivant de la purge (toutes les six heures) ;</li>
<li>journal technique du serveur : taille limitée, les lignes les plus anciennes sont remplacées par les nouvelles ;</li>
<li>compte : jusqu'à sa suppression par l'aidant.</li>
</ul>

<h2>6. Destinataires</h2>
<ul>{"".join(f"<li>{r}</li>" for r in recipients)}</ul>

<h2>7. Cookies</h2>
<p>Un seul cookie est utilisé : <code>hm_session</code>, strictement nécessaire pour rester connecté (sécurisé,
inaccessible aux scripts). Aucun cookie de mesure d'audience, de publicité ou de réseau social : aucun
consentement n'est donc demandé.</p>

<h2>8. Sécurité</h2>
<p>Connexions chiffrées, mots de passe hachés (Argon2), jetons des ordinateurs révocables, prise en main
chiffrée de bout en bout et acceptée à chaque fois par la personne aidée, journal des accès, aucune commande libre
exécutée sur l'ordinateur aidé (catalogue fermé de réparations), mises à jour signées.</p>

<h2>9. Vos droits</h2>
<p>Vous disposez des droits d'accès, de rectification, d'effacement, de limitation, d'opposition et de
portabilité, ainsi que du droit de retirer votre consentement à tout moment. Depuis le tableau de bord,
<strong>Mon compte</strong> permet de télécharger vos données et de supprimer votre compte. La suppression est
immédiate et définitive : vos ordinateurs, leurs captures, messages, alertes et journaux sont effacés. Les messages que
vous avez écrits sur l'ordinateur d'un autre aidant restent dans sa conversation, sans votre nom. La personne
aidée peut à tout moment demander à son aidant de retirer l'ordinateur, désinstaller l'application, ou écrire à
{_v(s.legal_email)}. Nous répondons sous un mois.</p>
<p>Vous pouvez introduire une réclamation auprès de la CNIL (www.cnil.fr, 3 place de Fontenoy, 75007 Paris).</p>
"""
    return _page("privacy", "Politique de confidentialité", body)


def _relay_terms(limits: dict) -> str:
    """Limites du relais, telles que réglées dans l'Administration."""
    caps = []
    if limits["session_minutes"]:
        caps.append(f"{limits['session_minutes']} minutes par prise en main")
    if limits["monthly_hours"]:
        caps.append(f"{limits['monthly_hours']} heures par aidant et par mois")
    return ("<p>La prise en main relie directement les deux appareils. Quand un réseau l'empêche (souvent en 4G ou en 5G), elle "
            "passe par un relais" + (f", limité à {' et '.join(caps)} ; les connexions directes ne sont jamais limitées" if caps else "")
            + ". L'accès au relais peut être suspendu en cas d'usage anormal.</p>\n")


@router.get("/legal/terms")
def terms(db: Session = Depends(get_db)):
    cgu_relay = _relay_terms(relay_limits(db)) if relay.ready() else ""
    cgu = f"""
<h2>Conditions générales d'utilisation</h2>
<h3>1. Objet</h3>
<p>Help Me permet à un aidant d'assister un proche sur son ordinateur Windows : demande d'aide d'un clic,
messagerie, prise en main à distance acceptée par la personne aidée, réparations prédéfinies et alertes contre les
arnaques. Le service est édité par {_operator()}.</p>
<h3>2. Compte</h3>
<p>Le compte est personnel. Vous gardez votre mot de passe secret et nous signalez tout accès suspect. Vous pouvez
télécharger vos données et supprimer votre compte à tout moment depuis <strong>Mon compte</strong>.</p>
<h3>3. Engagements de l'aidant</h3>
<ul>
<li>N'installer Help Me que sur l'ordinateur d'une personne qui en est d'accord, après lui avoir expliqué ce que
fait l'application (elle le lui présente aussi à l'installation) ;</li>
<li>utiliser le service uniquement pour l'aider, jamais pour la surveiller à son insu ou accéder à ses données
sans raison ;</li>
<li>ne partager l'accès qu'avec des personnes de confiance, et le retirer dès qu'il n'est plus utile ;</li>
<li>respecter la loi, notamment le secret des correspondances et la vie privée de la personne aidée.</li>
</ul>
<p>Toute utilisation abusive (surveillance, fraude, accès non consenti) entraîne la suppression du compte, sans
préjudice de poursuites.</p>
<h3>4. Intelligence artificielle et réparations</h3>
<p>Le pré-diagnostic éventuel est produit automatiquement par une intelligence artificielle et clairement
signalé comme tel. Il peut se tromper : c'est une suggestion, que l'aidant vérifie avant d'agir. Les réparations
ne s'exécutent que sur demande de l'aidant.</p>
<h3>5. Disponibilité et responsabilité</h3>
<p>Le service est fourni avec soin mais peut être interrompu pour maintenance ou en cas d'incident. L'éditeur
n'est pas responsable des dommages indirects ni des actions réalisées par l'aidant sur l'ordinateur aidé. Rien
dans ces conditions ne limite les droits que la loi garantit aux consommateurs.</p>
{cgu_relay}<h3>6. Modification des conditions</h3>
<p>En cas de modification, la nouvelle version est présentée à la connexion suivante et doit être acceptée pour
continuer à utiliser le service.</p>
<h3>7. Droit applicable</h3>
<p>Droit français. En cas de litige, une solution amiable est recherchée en priorité ; à défaut, les tribunaux
compétents sont ceux prévus par la loi (pour un consommateur, notamment ceux de son domicile).</p>
"""
    title = "Conditions d'utilisation"
    return _page("terms", title, cgu)
