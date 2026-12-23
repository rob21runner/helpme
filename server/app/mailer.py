"""Envoi d'e-mails transactionnels (SMTP), par exemple la confirmation de résiliation exigée sur support durable.

Sans configuration SMTP, rien n'est envoyé et l'administration le signale (voir Settings.legal_missing)."""
import asyncio
import html
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from .config import get_settings

log = logging.getLogger("helpme.mailer")


def configured() -> bool:
    s = get_settings()
    return bool(s.smtp_host.strip() and s.smtp_from.strip())


def to_html(body: str) -> str:
    """Version mise en forme du même texte : logo « Help Me. », paragraphes, liens de notre site cliquables."""
    base = get_settings().public_url.rstrip("/")
    parts = body.split("\n\n")
    if parts and parts[-1] == "Help Me.":
        parts.pop()                                  # signature du texte brut : le logo est déjà en haut
    out = []
    for p in parts:
        text = html.escape(p).replace("\n", "<br>")
        if base and p.startswith(base + "/") and not any(c.isspace() for c in p):
            text = f'<a href="{text}" style="color:#2f5d86;word-break:break-all">{text}</a>'
        out.append(f'<p style="margin:0 0 16px">{text}</p>')
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="color-scheme" content="light"></head>'
            '<body style="margin:0;padding:24px;background:#f4f7fa">'
            '<div style="max-width:520px;margin:0 auto;padding:28px;background:#ffffff;border-radius:14px;color:#1d1d1f;'
            "font:16px/1.5 -apple-system,'Segoe UI',Roboto,Arial,sans-serif\">"
            '<p style="margin:0 0 24px;font-size:22px;color:#2f3b52">Help Me<span style="color:#a3c7e4">.</span></p>'
            + "".join(out) + "</div></body></html>")


def _send(to: str, subject: str, body: str) -> None:
    s = get_settings()
    msg = EmailMessage()
    # « Help Me. » contient un point : le nom doit être entre guillemets (RFC 5322)
    msg["From"], msg["To"], msg["Subject"] = formataddr(parseaddr(s.smtp_from)), to, subject
    msg.set_content(body)
    msg.add_alternative(to_html(body), subtype="html")
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
        smtp.starttls()
        if s.smtp_user:
            smtp.login(s.smtp_user, s.smtp_password)
        smtp.send_message(msg)


async def send(to: str, subject: str, body: str) -> bool:
    """True si l'e-mail est parti. Une erreur d'envoi est journalisée, jamais propagée."""
    if not configured():
        log.warning("SMTP non configuré : e-mail « %s » non envoyé", subject)
        return False
    try:
        await asyncio.to_thread(_send, to, subject, body)
        return True
    except (OSError, smtplib.SMTPException):
        log.exception("envoi de l'e-mail « %s » impossible", subject)
        return False
