"""E-mails transactionnels, dans la langue du destinataire : confirmation d'adresse, bienvenue, mot de passe, suppression.

Aucun e-mail publicitaire. Un envoi impossible est journalisé, jamais propagé : il ne bloque pas l'action.
Le français est la référence ; tests/test_emails.py vérifie que chaque langue a les mêmes messages et variables.
"""
import re

from . import mailer
from .config import get_settings
from .i18n import DEFAULT, normalize_locale

HELLO = {"fr": ("Bonjour {name},", "Bonjour,"), "en": ("Hello {name},", "Hello,"), "es": ("Hola, {name}:", "Hola:"),
         "de": ("Guten Tag {name},", "Guten Tag,"), "it": ("Ciao {name},", "Ciao,"), "pt": ("Olá {name},", "Olá,")}

# nom du message -> langue -> (objet, paragraphes)
# rappelé sous chaque notification reçue par e-mail
WHY_NOTIFIED = {
    "fr": "Vous recevez cet e-mail parce que vous avez choisi d'être prévenu ainsi. Pour changer : tableau de bord, votre nom, Notifications.",
    "en": "You get this email because you chose to be told this way. To change it: dashboard, your name, Notifications.",
    "es": "Recibes este correo porque elegiste que te avisáramos así. Para cambiarlo: panel, tu nombre, Notificaciones.",
    "de": "Sie erhalten diese E-Mail, weil Sie diese Benachrichtigung gewählt haben. Zum Ändern: Dashboard, Ihr Name, Mitteilungen.",
    "it": "Ricevi questa e-mail perché hai scelto di essere avvisato così. Per cambiare: dashboard, il tuo nome, Notifiche.",
    "pt": "Recebe este e-mail porque escolheu ser avisado assim. Para alterar: painel, o seu nome, Notificações.",
}
TEXTS: dict[str, dict[str, tuple[str, list[str]]]] = {
    "verify": {
        "fr": ("Confirmez votre adresse e-mail – Help Me", [
            "Pour créer votre compte Help Me, confirmez votre adresse e-mail en ouvrant ce lien (valable 24 heures) :", "{link}",
            "Si vous n'êtes pas à l'origine de cette demande, ignorez ce message : aucun compte ne sera créé."]),
        "en": ("Confirm your email address – Help Me", [
            "To create your Help Me account, confirm your email address by opening this link (valid for 24 hours):", "{link}",
            "If you did not make this request, ignore this message: no account will be created."]),
        "es": ("Confirma tu dirección de correo – Help Me", [
            "Para crear tu cuenta de Help Me, confirma tu dirección de correo abriendo este enlace (válido durante 24 horas):", "{link}",
            "Si no has hecho esta solicitud, ignora este mensaje: no se creará ninguna cuenta."]),
        "de": ("Bestätigen Sie Ihre E-Mail-Adresse – Help Me", [
            "Um Ihr Help Me-Konto zu erstellen, bestätigen Sie Ihre E-Mail-Adresse über diesen Link (24 Stunden gültig):", "{link}",
            "Falls Sie das nicht angefordert haben, ignorieren Sie diese Nachricht: Es wird kein Konto erstellt."]),
        "it": ("Conferma il tuo indirizzo e-mail – Help Me", [
            "Per creare il tuo account Help Me, conferma il tuo indirizzo e-mail aprendo questo link (valido 24 ore):", "{link}",
            "Se non hai fatto tu questa richiesta, ignora questo messaggio: non verrà creato alcun account."]),
        "pt": ("Confirme o seu endereço de e-mail – Help Me", [
            "Para criar a sua conta Help Me, confirme o seu endereço de e-mail abrindo esta ligação (válida durante 24 horas):", "{link}",
            "Se não fez este pedido, ignore esta mensagem: não será criada nenhuma conta."]),
    },
    "already_registered": {
        "fr": ("Votre compte Help Me", [
            "Quelqu'un a demandé à créer un compte Help Me avec cette adresse, mais vous en avez déjà un. Connectez-vous ici :", "{link}",
            "Si ce n'est pas vous, ignorez ce message."]),
        "en": ("Your Help Me account", [
            "Someone asked to create a Help Me account with this address, but you already have one. Sign in here:", "{link}",
            "If this was not you, ignore this message."]),
        "es": ("Tu cuenta de Help Me", [
            "Alguien ha pedido crear una cuenta de Help Me con esta dirección, pero ya tienes una. Inicia sesión aquí:", "{link}",
            "Si no has sido tú, ignora este mensaje."]),
        "de": ("Ihr Help Me-Konto", [
            "Jemand wollte mit dieser Adresse ein Help Me-Konto erstellen, aber Sie haben bereits eines. Melden Sie sich hier an:", "{link}",
            "Falls Sie das nicht waren, ignorieren Sie diese Nachricht."]),
        "it": ("Il tuo account Help Me", [
            "Qualcuno ha chiesto di creare un account Help Me con questo indirizzo, ma ne hai già uno. Accedi qui:", "{link}",
            "Se non sei stato tu, ignora questo messaggio."]),
        "pt": ("A sua conta Help Me", [
            "Alguém pediu para criar uma conta Help Me com este endereço, mas já tem uma. Inicie sessão aqui:", "{link}",
            "Se não foi você, ignore esta mensagem."]),
    },
    "welcome": {
        "fr": ("Bienvenue sur Help Me", [
            "Votre compte est créé. Prochaine étape : ajouter l'ordinateur de votre proche depuis le tableau de bord.", "{link}",
            "Rien ne se passe sur son ordinateur sans son accord : c'est votre proche qui accepte chaque prise en main."]),
        "en": ("Welcome to Help Me", [
            "Your account is ready. Next step: add your loved one's computer from the dashboard.", "{link}",
            "Nothing happens on their computer without their consent: they accept every remote control session themselves."]),
        "es": ("Te damos la bienvenida a Help Me", [
            "Tu cuenta está lista. Siguiente paso: añade el ordenador de tu familiar desde el panel.", "{link}",
            "No ocurre nada en su ordenador sin su consentimiento: esa persona acepta cada sesión de control."]),
        "de": ("Willkommen bei Help Me", [
            "Ihr Konto ist eingerichtet. Nächster Schritt: Fügen Sie im Dashboard den Computer Ihres Angehörigen hinzu.", "{link}",
            "Auf dem Computer passiert nichts ohne Zustimmung: Jede Fernsteuerung wird dort einzeln angenommen."]),
        "it": ("Ti diamo il benvenuto in Help Me", [
            "Il tuo account è pronto. Prossimo passo: aggiungi il computer del tuo familiare dalla dashboard.", "{link}",
            "Sul suo computer non succede nulla senza il suo consenso: è lui o lei ad accettare ogni controllo remoto."]),
        "pt": ("Boas-vindas ao Help Me", [
            "A sua conta está pronta. Próximo passo: adicione o computador do seu familiar a partir do painel.", "{link}",
            "Nada acontece no computador dessa pessoa sem o seu acordo: é ela que aceita cada controlo remoto."]),
    },
    "password_changed": {
        "fr": ("Votre mot de passe Help Me a changé", [
            "Le mot de passe de votre compte Help Me vient d'être modifié. Les autres appareils connectés ont été déconnectés.",
            "Si vous n'êtes pas à l'origine de ce changement, choisissez tout de suite un nouveau mot de passe ici :", "{link}"]),
        "en": ("Your Help Me password was changed", [
            "The password of your Help Me account has just been changed. Other signed-in devices have been signed out.",
            "If you did not make this change, choose a new password right away here:", "{link}"]),
        "es": ("Tu contraseña de Help Me ha cambiado", [
            "La contraseña de tu cuenta de Help Me se acaba de cambiar. Se ha cerrado la sesión en los demás dispositivos.",
            "Si no has hecho este cambio, elige enseguida una nueva contraseña aquí:", "{link}"]),
        "de": ("Ihr Help Me-Passwort wurde geändert", [
            "Das Passwort Ihres Help Me-Kontos wurde soeben geändert. Andere angemeldete Geräte wurden abgemeldet.",
            "Falls Sie das nicht waren, wählen Sie hier sofort ein neues Passwort:", "{link}"]),
        "it": ("La tua password di Help Me è cambiata", [
            "La password del tuo account Help Me è appena stata modificata. Gli altri dispositivi collegati sono stati disconnessi.",
            "Se non hai fatto tu questa modifica, scegli subito una nuova password qui:", "{link}"]),
        "pt": ("A sua palavra-passe do Help Me foi alterada", [
            "A palavra-passe da sua conta Help Me acabou de ser alterada. A sessão foi terminada nos outros dispositivos.",
            "Se não fez esta alteração, escolha já uma nova palavra-passe aqui:", "{link}"]),
    },
    "password_reset": {
        "fr": ("Choisir un nouveau mot de passe – Help Me", [
            "Pour choisir un nouveau mot de passe, ouvrez ce lien (valable une heure, une seule fois) :", "{link}",
            "Si vous n'avez rien demandé, ignorez ce message : votre mot de passe ne change pas."]),
        "en": ("Choose a new password – Help Me", [
            "To choose a new password, open this link (valid for one hour, once only):", "{link}",
            "If you did not ask for this, ignore this message: your password stays the same."]),
        "es": ("Elige una nueva contraseña – Help Me", [
            "Para elegir una nueva contraseña, abre este enlace (válido una hora y una sola vez):", "{link}",
            "Si no has pedido nada, ignora este mensaje: tu contraseña no cambia."]),
        "de": ("Neues Passwort wählen – Help Me", [
            "Um ein neues Passwort zu wählen, öffnen Sie diesen Link (eine Stunde und nur einmal gültig):", "{link}",
            "Falls Sie nichts angefordert haben, ignorieren Sie diese Nachricht: Ihr Passwort bleibt unverändert."]),
        "it": ("Scegli una nuova password – Help Me", [
            "Per scegliere una nuova password, apri questo link (valido un'ora, una sola volta):", "{link}",
            "Se non hai chiesto nulla, ignora questo messaggio: la tua password non cambia."]),
        "pt": ("Escolher uma nova palavra-passe – Help Me", [
            "Para escolher uma nova palavra-passe, abra esta ligação (válida durante uma hora, uma única vez):", "{link}",
            "Se não pediu nada, ignore esta mensagem: a sua palavra-passe não muda."]),
    },
    "account_deleted": {
        "fr": ("Votre compte Help Me est supprimé", [
            "Votre compte Help Me vient d'être supprimé, avec vos ordinateurs, leurs captures d'écran, leurs messages et leurs journaux. "
            "Cette suppression est définitive.",
            "Help Me peut être désinstallé des ordinateurs concernés : il ne se connecte plus à notre service."]),
        "en": ("Your Help Me account has been deleted", [
            "Your Help Me account has just been deleted, along with your computers, their screenshots, messages and logs. "
            "This cannot be undone.",
            "Help Me can be uninstalled from those computers: it no longer connects to our service."]),
        "es": ("Tu cuenta de Help Me se ha eliminado", [
            "Tu cuenta de Help Me se acaba de eliminar, junto con tus ordenadores, sus capturas de pantalla, mensajes y registros. "
            "Esta eliminación es definitiva.",
            "Puedes desinstalar Help Me de esos ordenadores: ya no se conecta a nuestro servicio."]),
        "de": ("Ihr Help Me-Konto wurde gelöscht", [
            "Ihr Help Me-Konto wurde soeben gelöscht, samt Ihren Computern, deren Bildschirmfotos, Nachrichten und Protokollen. "
            "Das lässt sich nicht rückgängig machen.",
            "Help Me kann auf diesen Computern deinstalliert werden: Es verbindet sich nicht mehr mit unserem Dienst."]),
        "it": ("Il tuo account Help Me è stato eliminato", [
            "Il tuo account Help Me è appena stato eliminato, con i tuoi computer, le loro schermate, i messaggi e i registri. "
            "L'eliminazione è definitiva.",
            "Puoi disinstallare Help Me da quei computer: non si collega più al nostro servizio."]),
        "pt": ("A sua conta Help Me foi eliminada", [
            "A sua conta Help Me acabou de ser eliminada, com os seus computadores, as respetivas capturas de ecrã, mensagens e registos. "
            "Esta eliminação é definitiva.",
            "O Help Me pode ser desinstalado desses computadores: já não se liga ao nosso serviço."]),
    },
    "device_transferred": {
        "fr": ("Un ordinateur a changé d'aidant – Help Me", [
            "L'ordinateur « {device} » n'est plus sur votre compte : {helper} s'en occupe maintenant. Le changement a été fait sur cet ordinateur, avec un code.",
            "Vous n'y avez plus accès, "
            "et vos échanges avec cet ordinateur sont effacés.",
            "Si ce changement vous surprend, appelez tout de suite la personne qui utilise cet ordinateur. Votre tableau de bord :", "{link}"]),
        "en": ("A computer has a new helper – Help Me", [
            "The computer “{device}” is no longer on your account: {helper} now looks after it. The change was made on that computer, with a code.",
            "You no longer have access to it, "
            "and your exchanges with it have been erased.",
            "If this comes as a surprise, call the person who uses that computer right away. Your dashboard:", "{link}"]),
        "es": ("Un ordenador ha cambiado de ayudante – Help Me", [
            "El ordenador «{device}» ya no está en tu cuenta: ahora se ocupa {helper}. El cambio se ha hecho en ese ordenador, con un código.",
            "Ya no tienes acceso, "
            "y tus intercambios con ese ordenador se han borrado.",
            "Si este cambio te sorprende, llama enseguida a la persona que usa ese ordenador. Tu panel:", "{link}"]),
        "de": ("Ein Computer hat eine neue Hilfsperson – Help Me", [
            "Der Computer „{device}“ gehört nicht mehr zu Ihrem Konto: {helper} kümmert sich jetzt darum. Die Änderung wurde an diesem Computer mit einem Code vorgenommen.",
            "Sie haben keinen Zugriff mehr, "
            "und Ihr Austausch mit diesem Computer wurde gelöscht.",
            "Falls Sie das überrascht, rufen Sie sofort die Person an, die diesen Computer benutzt. Ihr Dashboard:", "{link}"]),
        "it": ("Un computer ha cambiato assistente – Help Me", [
            "Il computer «{device}» non è più nel tuo account: ora se ne occupa {helper}. La modifica è stata fatta su quel computer, con un codice.",
            "Non hai più accesso, "
            "e i tuoi scambi con quel computer sono stati cancellati.",
            "Se questa modifica ti sorprende, chiama subito la persona che usa quel computer. La tua dashboard:", "{link}"]),
        "pt": ("Um computador mudou de ajudante – Help Me", [
            "O computador «{device}» já não está na sua conta: agora é {helper} que trata dele. A alteração foi feita nesse computador, com um código.",
            "Já não tem acesso, "
            "e as suas trocas com esse computador foram apagadas.",
            "Se esta alteração o surpreende, ligue já à pessoa que usa esse computador. O seu painel:", "{link}"]),
    },
    # prévenu par e-mail : au choix de l'aidant (channels.py) ; ni texte de message, ni capture
    "notify_help": {
        "fr": ("{device} demande de l'aide · Help Me", [
            "{device} vient de demander de l'aide. Son écran est visible ici :", "{link}", WHY_NOTIFIED["fr"]]),
        "en": ("{device} needs help · Help Me", [
            "{device} has just asked for help. You can see the screen here:", "{link}", WHY_NOTIFIED["en"]]),
        "es": ("{device} pide ayuda · Help Me", [
            "{device} acaba de pedir ayuda. Puedes ver su pantalla aquí:", "{link}", WHY_NOTIFIED["es"]]),
        "de": ("{device} braucht Hilfe · Help Me", [
            "{device} hat gerade um Hilfe gebeten. Den Bildschirm sehen Sie hier:", "{link}", WHY_NOTIFIED["de"]]),
        "it": ("{device} chiede aiuto · Help Me", [
            "{device} ha appena chiesto aiuto. Puoi vedere lo schermo qui:", "{link}", WHY_NOTIFIED["it"]]),
        "pt": ("{device} pede ajuda · Help Me", [
            "{device} acabou de pedir ajuda. Pode ver o ecrã aqui:", "{link}", WHY_NOTIFIED["pt"]]),
    },
    "notify_message": {
        "fr": ("{device} vous a écrit · Help Me", [
            "Un nouveau message de {device} vous attend. Pour le lire :", "{link}", WHY_NOTIFIED["fr"]]),
        "en": ("{device} wrote to you · Help Me", [
            "A new message from {device} is waiting for you. Read it here:", "{link}", WHY_NOTIFIED["en"]]),
        "es": ("{device} te ha escrito · Help Me", [
            "Tienes un mensaje nuevo de {device}. Para leerlo:", "{link}", WHY_NOTIFIED["es"]]),
        "de": ("{device} hat Ihnen geschrieben · Help Me", [
            "Eine neue Nachricht von {device} wartet auf Sie. Hier können Sie sie lesen:", "{link}", WHY_NOTIFIED["de"]]),
        "it": ("{device} ti ha scritto · Help Me", [
            "Ti aspetta un nuovo messaggio da {device}. Per leggerlo:", "{link}", WHY_NOTIFIED["it"]]),
        "pt": ("{device} escreveu-lhe · Help Me", [
            "Tem uma nova mensagem de {device}. Para a ler:", "{link}", WHY_NOTIFIED["pt"]]),
    },
    "notify_alert": {
        "fr": ("{device} : alerte de sécurité · Help Me", [
            "Help Me a repéré quelque chose de suspect sur {device}. Pour voir l'alerte :", "{link}", WHY_NOTIFIED["fr"]]),
        "en": ("{device}: security alert · Help Me", [
            "Help Me has spotted something suspicious on {device}. See the alert here:", "{link}", WHY_NOTIFIED["en"]]),
        "es": ("{device}: alerta de seguridad · Help Me", [
            "Help Me ha detectado algo sospechoso en {device}. Para ver la alerta:", "{link}", WHY_NOTIFIED["es"]]),
        "de": ("{device}: Sicherheitswarnung · Help Me", [
            "Help Me hat auf {device} etwas Verdächtiges bemerkt. Zur Warnung:", "{link}", WHY_NOTIFIED["de"]]),
        "it": ("{device}: avviso di sicurezza · Help Me", [
            "Help Me ha notato qualcosa di sospetto su {device}. Per vedere l'avviso:", "{link}", WHY_NOTIFIED["it"]]),
        "pt": ("{device}: alerta de segurança · Help Me", [
            "O Help Me detetou algo suspeito em {device}. Para ver o alerta:", "{link}", WHY_NOTIFIED["pt"]]),
    },
    "notify_test": {
        "fr": ("Les e-mails de Help Me arrivent bien", [
            "Ceci est un essai : vous serez prévenu à cette adresse quand un proche aura besoin de vous. Vos réglages :", "{link}", WHY_NOTIFIED["fr"]]),
        "en": ("Emails from Help Me are working", [
            "This is a test: you'll be told at this address when someone close to you needs you. Your settings:", "{link}", WHY_NOTIFIED["en"]]),
        "es": ("Los correos de Help Me llegan bien", [
            "Esto es una prueba: te avisaremos en esta dirección cuando un familiar te necesite. Tus ajustes:", "{link}", WHY_NOTIFIED["es"]]),
        "de": ("E-Mails von Help Me kommen an", [
            "Dies ist ein Test: An diese Adresse werden Sie benachrichtigt, wenn ein Angehöriger Sie braucht. Ihre Einstellungen:", "{link}", WHY_NOTIFIED["de"]]),
        "it": ("Le e-mail di Help Me arrivano", [
            "Questa è una prova: ti avviseremo a questo indirizzo quando un familiare avrà bisogno di te. Le tue impostazioni:", "{link}", WHY_NOTIFIED["it"]]),
        "pt": ("Os e-mails do Help Me estão a chegar", [
            "Isto é um teste: será avisado neste endereço quando um familiar precisar de si. As suas definições:", "{link}", WHY_NOTIFIED["pt"]]),
    },
    # à l'administrateur : usage du relais de connexion (relay_usage.py) ; {device} est ici un volume en Go
    "notify_relay_near": {
        "fr": ("Relais : un aidant approche de sa limite du mois · Help Me", [
            "Un aidant a utilisé 80 % de son temps de relais du mois. Arrivé à la limite, il gardera les connexions directes jusqu'au mois prochain. Son nom et ses chiffres sont dans l'Administration :", "{link}"]),
        "en": ("Relay: a helper is close to this month's limit · Help Me", [
            "A helper has used 80% of this month's relay time. Once the limit is reached, only direct connections will work until next month. Their name and figures are in Administration:", "{link}"]),
        "es": ("Relé: un ayudante se acerca a su límite del mes · Help Me", [
            "Un ayudante ha usado el 80 % de su tiempo de relé del mes. Al llegar al límite, conservará las conexiones directas hasta el mes que viene. Su nombre y sus cifras están en Administración:", "{link}"]),
        "de": ("Relay: Ein Helfer nähert sich seinem Monatslimit · Help Me", [
            "Ein Helfer hat 80 % seiner monatlichen Relay-Zeit genutzt. Ist das Limit erreicht, bleiben bis zum nächsten Monat nur direkte Verbindungen möglich. Name und Zahlen finden Sie in der Verwaltung:", "{link}"]),
        "it": ("Relay: un assistente si avvicina al limite del mese · Help Me", [
            "Un assistente ha usato l'80% del suo tempo di relay del mese. Raggiunto il limite, manterrà le connessioni dirette fino al mese prossimo. Il suo nome e i suoi dati sono in Amministrazione:", "{link}"]),
        "pt": ("Relé: um ajudante aproxima-se do limite do mês · Help Me", [
            "Um ajudante usou 80% do seu tempo de relé do mês. Ao atingir o limite, mantém as ligações diretas até ao próximo mês. O nome e os números estão na Administração:", "{link}"]),
    },
    "notify_relay_limit": {
        "fr": ("Relais : un aidant a atteint sa limite du mois · Help Me", [
            "Un aidant a utilisé tout son temps de relais du mois. Il garde les connexions directes. Pour lui rouvrir le relais, ou le suspendre, ouvrez sa fiche dans l'Administration :", "{link}"]),
        "en": ("Relay: a helper has reached this month's limit · Help Me", [
            "A helper has used all of this month's relay time. Direct connections still work. To give them the relay back, or suspend it, open their record in Administration:", "{link}"]),
        "es": ("Relé: un ayudante ha alcanzado su límite del mes · Help Me", [
            "Un ayudante ha usado todo su tiempo de relé del mes. Conserva las conexiones directas. Para devolverle el relé, o suspenderlo, abre su ficha en Administración:", "{link}"]),
        "de": ("Relay: Ein Helfer hat sein Monatslimit erreicht · Help Me", [
            "Ein Helfer hat seine gesamte monatliche Relay-Zeit genutzt. Direkte Verbindungen bleiben möglich. Um das Relay wieder freizugeben oder zu sperren, öffnen Sie den Eintrag in der Verwaltung:", "{link}"]),
        "it": ("Relay: un assistente ha raggiunto il limite del mese · Help Me", [
            "Un assistente ha usato tutto il suo tempo di relay del mese. Mantiene le connessioni dirette. Per riaprirgli il relay, o sospenderlo, apri la sua scheda in Amministrazione:", "{link}"]),
        "pt": ("Relé: um ajudante atingiu o limite do mês · Help Me", [
            "Um ajudante usou todo o seu tempo de relé do mês. Mantém as ligações diretas. Para lhe devolver o relé, ou suspendê-lo, abra a ficha na Administração:", "{link}"]),
    },
    "notify_relay_total": {
        "fr": ("Relais : {device} Go utilisés ce mois-ci · Help Me", [
            "Le relais de connexion a transporté {device} Go ce mois-ci, le seuil que vous avez choisi. Cloudflare offre 1 000 Go par mois, puis facture. Le détail par aidant :", "{link}"]),
        "en": ("Relay: {device} GB used this month · Help Me", [
            "The connection relay has carried {device} GB this month, the threshold you chose. Cloudflare includes 1,000 GB a month, then charges. Details by helper:", "{link}"]),
        "es": ("Relé: {device} GB usados este mes · Help Me", [
            "El relé de conexión ha transportado {device} GB este mes, el umbral que elegiste. Cloudflare ofrece 1000 GB al mes y después cobra. El detalle por ayudante:", "{link}"]),
        "de": ("Relay: {device} GB in diesem Monat genutzt · Help Me", [
            "Das Verbindungsrelay hat in diesem Monat {device} GB übertragen, die von Ihnen gewählte Schwelle. Bei Cloudflare sind 1.000 GB pro Monat frei, danach wird abgerechnet. Details pro Helfer:", "{link}"]),
        "it": ("Relay: {device} GB usati questo mese · Help Me", [
            "Il relay di connessione ha trasportato {device} GB questo mese, la soglia che hai scelto. Cloudflare offre 1.000 GB al mese, poi fattura. Il dettaglio per assistente:", "{link}"]),
        "pt": ("Relé: {device} GB usados este mês · Help Me", [
            "O relé de ligação transportou {device} GB este mês, o limiar que escolheu. A Cloudflare oferece 1000 GB por mês e depois cobra. O detalhe por ajudante:", "{link}"]),
    },
}
def safe_name(name: str) -> str:
    """Nom utilisable dans un e-mail. À l'inscription il est choisi par un inconnu et l'adresse n'est pas encore
    vérifiée : un nom qui contient un lien servirait à envoyer de la publicité ou une arnaque à n'importe qui."""
    name = " ".join((name or "").split())
    return "" if "@" in name or "/" in name or re.search(r"\w\.\w{2,}", name) else name


def compose(kind: str, locale: str | None, name: str = "",
            **vars_) -> tuple[str, str]:
    """(objet, texte) d'un message dans la langue demandée, le français à défaut."""
    lang = normalize_locale(locale) or DEFAULT
    subject, parts = TEXTS[kind][lang]
    subject = subject.format(**vars_)
    name = safe_name(name)
    hello = HELLO[lang][0].replace("{name}", name) if name else HELLO[lang][1]
    body = [p.format(**vars_) for p in parts]
    return subject, "\n\n".join([hello, *body, "Help Me."])


async def send(kind: str, to: str, locale: str | None = None, name: str = "",
               **vars_) -> bool:
    subject, body = compose(kind, locale, name,
                            **vars_)
    return await mailer.send(to, subject, body)


def url(path: str) -> str:
    return get_settings().public_url.rstrip("/") + path
