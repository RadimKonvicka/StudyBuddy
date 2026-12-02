"""Odesílání e-mailů. Používá se jen pro odkaz na nové heslo.

Dvě cesty:
- **Brevo** (když je vyplněné BREVO_API_KEY): e-mail se pošle přes HTTPS API. Používá se online,
  protože Render na bezplatném plánu blokuje SMTP porty („Network is unreachable“).
- **SMTP** (Gmail, když jsou vyplněné SMTP_USER a SMTP_PASSWORD): pro vlastní počítač.

Když není nastavené nic, e-mail se neposílá. Na vlastním počítači se jeho text vypíše do logu
(odkaz jde zkopírovat z terminálu), v produkci jen chyba bez odkazu.
"""
import logging
import smtplib
from email.message import EmailMessage

import httpx

from .config import get_settings

log = logging.getLogger("studybuddy.mail")

BREVO_URL = "https://api.brevo.com/v3/smtp/email"


class MailError(Exception):
    pass


def send_email(to: str, subject: str, text: str) -> None:
    settings = get_settings()
    if settings.brevo_api_key:
        _send_brevo(to, subject, text)
    elif settings.smtp_user and settings.smtp_password:
        _send_smtp(to, subject, text)
    elif settings.environment == "production":
        # V produkci text e-mailu (odkaz na změnu hesla) do logu nepatří – kdo vidí logy,
        # mohl by změnit cizí heslo.
        log.error("E-mail není nastavený (BREVO_API_KEY nebo SMTP_USER/SMTP_PASSWORD), e-mail na %s se neposlal.", to)
    else:
        log.warning("E-mail není nastavený, neposlal se. Komu: %s\n%s", to, text)


def _send_brevo(to: str, subject: str, text: str) -> None:
    settings = get_settings()
    sender = settings.mail_from or settings.smtp_user
    try:
        res = httpx.post(
            BREVO_URL,
            headers={"api-key": settings.brevo_api_key, "accept": "application/json"},
            json={
                "sender": {"name": "StudyBuddy", "email": sender},
                "to": [{"email": to}],
                "subject": subject,
                "textContent": text,
            },
            timeout=20,
        )
    except httpx.HTTPError as err:
        log.error("E-mail na %s se nepodařilo odeslat (Brevo nedostupné): %s", to, err)
        raise MailError(str(err)) from err
    if res.status_code >= 400:
        # odpověď Brevo říká důvod (špatný klíč, neověřený odesílatel, blokovaná IP…); klíč v ní není
        log.error("E-mail na %s se nepodařilo odeslat (Brevo %s): %s", to, res.status_code, res.text[:300])
        raise MailError(f"Brevo {res.status_code}")


def _send_smtp(to: str, subject: str, text: str) -> None:
    settings = get_settings()
    msg = EmailMessage()
    msg["From"] = f"StudyBuddy <{settings.mail_from or settings.smtp_user}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    try:
        # STARTTLS = spojení se před přihlášením zašifruje, heslo nejde po síti čitelně
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.ehlo()
            # Přihlášení metodou AUTH LOGIN. Výchozí smtp.login() v Pythonu 3.15 zvolí způsob,
            # na který Gmail reaguje ukončením spojení (i se správným heslem).
            smtp.user, smtp.password = settings.smtp_user, settings.smtp_password
            smtp.auth("LOGIN", smtp.auth_login)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as err:
        # Odesílá se na pozadí po odpovědi, takže chybu jen zalogujeme (bez hesla, bez textu e-mailu).
        log.error("E-mail na %s se nepodařilo odeslat: %s", to, err)
        raise MailError(str(err)) from err
