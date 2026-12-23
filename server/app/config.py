from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HELPME_", env_file=".env", extra="ignore", env_ignore_empty=True)

    data_dir: Path = Path("data")
    # Base de données : SQLite dans data_dir par défaut. PostgreSQL dès que db_host est rempli (ou database_url,
    # adresse complète, prioritaire). Une fois PostgreSQL configuré, le serveur ne revient jamais à SQLite de
    # lui-même : s'il est injoignable, le démarrage échoue, plutôt que de partir sur une base vide.
    database_url: str = ""
    db_host: str = ""
    db_port: int = 5432
    db_name: str = "helpme"
    db_user: str = "helpme"
    db_password: str = ""
    db_sslmode: str = ""       # vide : chiffrement exigé, sauf si PostgreSQL est sur la même machine
    public_url: str = "http://127.0.0.1:8000"   # URL publique du dashboard (liens dans les notifications)
    cookie_secure: bool = False                 # True en production (HTTPS obligatoire)
    session_days: int = 30
    enrollment_ttl_hours: int = 72
    snapshot_max_bytes: int = 8_000_000
    api_docs: bool = False             # documentation interactive de l'API (/api/docs) : fermée par défaut
    max_body_bytes: int = 10_000_000   # tout corps de requête au-delà est refusé avant d'être lu (413)
    snapshot_min_interval_s: int = 30
    discord_webhook: str = ""                   # optionnel : alerte texte (jamais la capture d'écran)
    # Application Discord de l'exploitant : chaque aidant peut alors choisir un salon, ou un message privé si le bot est
    # réglé. Adresse de retour à déclarer chez Discord : <public_url>/api/notifications/discord/callback
    discord_client_id: str = ""
    discord_client_secret: str = ""
    discord_bot_token: str = ""                 # facultatif : messages privés
    # Serveurs ICE pour la prise de contrôle (JSON). En production, ajouter un serveur TURN
    # (ex. coturn) pour traverser les box/pare-feu stricts : [{"urls": "turn:…", "username": …, "credential": …}]
    ice_servers: str = '[{"urls": "stun:stun.l.google.com:19302"}]'
    # Relais TURN : quand la connexion directe échoue (4G, 5G, pare-feu d'entreprise), l'image et le son passent par
    # lui, toujours chiffrés de bout en bout. Le serveur donne à chaque prise en main un identifiant temporaire : aucun
    # mot de passe fixe dans le code ni dans l'agent (voir relay.py et docs/settings.md). Deux choix :
    # 1. Cloudflare Realtime TURN : l'identifiant de la clé et son jeton secret, rien à installer.
    turn_cloudflare_key_id: str = ""
    turn_cloudflare_token: str = ""
    # 2. coturn (option use-auth-secret). turn_urls : adresses séparées par des virgules, par exemple
    # "turn:turn.exemple.fr:3478?transport=udp,turns:turn.exemple.fr:5349?transport=tcp".
    turn_urls: str = ""
    turn_secret: str = ""
    turn_ttl_s: int = 21600                     # durée de vie d'un identifiant quand le relais est sans limite de durée
    turn_operator: str = ""                     # qui exploite le relais (politique de confidentialité)
    # Limites du relais (valeurs par défaut, modifiables dans l'Administration ; 0 = sans limite). Les connexions directes
    # ne sont jamais limitées.
    relay_session_minutes: int | None = None    # durée maximale d'une prise en main relayée
    relay_monthly_hours: int | None = None      # temps relayé par aidant et par mois ; au-delà, connexion directe seulement
    relay_alert_gb: int | None = None           # volume du mois qui prévient l'administrateur (Cloudflare : 1 000 Go offerts)
    control_request_timeout_s: int = 75
    # Pré-diagnostic par IA : désactivé par défaut. L'activer envoie la capture d'écran et l'état de la machine
    # à l'API Claude d'Anthropic (identifiants : ANTHROPIC_API_KEY ou `ant auth login`). À mentionner dans la
    # politique de confidentialité.
    diagnosis_enabled: bool = False
    diagnosis_provider: str = "claude"                       # claude ou local
    # Trois niveaux : le premier modèle analyse tout ; il passe la main au deuxième (cas complexe) ou au troisième
    # (cas très complexe) seulement quand c'est nécessaire.
    diagnosis_model: str = "claude-haiku-5-5"
    diagnosis_model_complex: str = "claude-sonnet-5-6"
    diagnosis_model_expert: str = "claude-opus-5-6"
    diagnosis_local_url: str = "http://127.0.0.1:11434"     # serveur Ollama
    diagnosis_local_model: str = "qwen2.5vl:7b"
    # Comptes administrateurs (e-mails séparés par des virgules) : accès à la page Administration.
    admin_emails: str = ""

    # Premier compte, créé au démarrage si la base n'en contient AUCUN (hébergement sans ligne de commande).
    # Ensuite sans effet : le mot de passe peut être changé dans l'application et retiré d'ici.
    first_user_email: str = ""
    first_user_name: str = ""
    first_user_password: str = ""
    # Ou, sans rien préparer : tant que la base ne contient aucun compte, une page de premier démarrage propose de
    # le créer, avec un code écrit dans le journal du serveur. Activée par compose.yml.
    setup_page: bool = False

    # Limites de l'IA (valeurs par défaut, modifiables dans l'Administration ; 0 = sans limite)
    ai_monthly_quota: int = 30          # analyses par ordinateur et par mois
    ai_daily_budget_usd: float = 5.0    # dépense maximale par jour sur tout le serveur

    # Conservation des données (RGPD : durée limitée, purge automatique). En jours ; 0 = jamais purgé.
    retention_snapshots_days: int = 30      # demandes d'aide : captures d'écran, état de la machine, diagnostic
    retention_messages_days: int = 365      # messagerie (textes, messages vocaux, images)
    retention_alerts_days: int = 180        # alertes de sécurité
    retention_logs_days: int = 365          # journaux : prises de contrôle, réparations
    retention_revoked_days: int = 30        # ordinateur retiré : ses dernières traces
    # Identité de l'exploitant (mentions légales, conditions, politique de confidentialité). À renseigner avant
    # d'ouvrir le service au public : sans elles, les pages légales affichent « à compléter ».
    legal_operator: str = ""         # nom ou raison sociale (et forme juridique)
    legal_address: str = ""          # adresse postale
    legal_email: str = ""            # contact, et exercice des droits RGPD
    legal_publisher: str = ""        # directeur de la publication
    legal_host: str = ""             # hébergeur : nom, adresse, téléphone
    # Envoi d'e-mails : mot de passe oublié, adresse d'un aidant invité, notifications. Facultatif.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    @property
    def legal_missing(self) -> list[str]:
        need = ["legal_operator", "legal_address", "legal_email", "legal_publisher", "legal_host"]
        return [k for k in need if not getattr(self, k).strip()]

    def is_admin(self, email: str) -> bool:
        return email.strip().lower() in {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    @property
    def ice_server_list(self) -> list[dict]:
        import json
        try:
            value = json.loads(self.ice_servers)
            return value if isinstance(value, list) else []
        except ValueError:
            return []

    @property
    def sqlite_file(self) -> Path:
        return self.data_dir / "helpme.db"

    @property
    def db_url(self) -> URL:
        if self.database_url.strip():
            url = make_url(self.database_url.strip())
            if url.drivername in ("postgres", "postgresql"):      # forme donnée par la plupart des hébergeurs
                url = url.set(drivername="postgresql+psycopg")
        elif self.db_host.strip():
            url = URL.create("postgresql+psycopg", username=self.db_user, password=self.db_password or None,
                             host=self.db_host.strip(), port=self.db_port, database=self.db_name)
        elif self.db_password:
            raise RuntimeError("HELPME_DB_PASSWORD est rempli mais pas HELPME_DB_HOST : indiquez l'adresse du "
                               "serveur PostgreSQL (127.0.0.1 s'il est sur cette machine).")
        else:
            return make_url(f"sqlite:///{self.sqlite_file.as_posix()}")
        if url.get_backend_name() == "postgresql" and "sslmode" not in url.query:
            host = url.host or url.query.get("host") or ""
            local = host in ("", "localhost", "127.0.0.1", "::1") or str(host).startswith("/")
            url = url.update_query_dict({"sslmode": self.db_sslmode.strip() or ("prefer" if local else "require")})
        return url

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    @property
    def messages_dir(self) -> Path:
        return self.data_dir / "messages"

    @property
    def releases_dir(self) -> Path:
        """Installeur de l'agent (helpme-setup.exe) et sa version (latest.json), déposés par scripts/build-agent.ps1."""
        return self.data_dir / "releases"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.snapshots_dir.mkdir(parents=True, exist_ok=True)
    s.messages_dir.mkdir(parents=True, exist_ok=True)
    return s
