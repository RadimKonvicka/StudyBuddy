"""Odesílání e-mailů přes SMTP (Gmail). Používá se jen pro odkaz na nové heslo.

Když SMTP není nastavené (vývoj na vlastním počítači), e-mail se neposílá a jeho text se
vypíše do logu serveru – odkaz se pak dá zkopírovat z terminálu, kde běží uvicorn.
"""
import logging
import smtplib
from email.message import EmailMessage

from .config import get_settings

log = logging.getLogger("studybuddy.mail")


class MailError(Exception):
    pass


def send_email(to: str, subject: str, text: str) -> None:
    settings = get_settings()
    if not settings.smtp_user or not settings.smtp_password:
        if settings.environment == "production":
            # V produkci text e-mailu (odkaz na změnu hesla) do logu nepatří – kdo vidí logy,
            # mohl by změnit cizí heslo.
            log.error("SMTP není nastavené (SMTP_USER, SMTP_PASSWORD), e-mail na %s se neposlal.", to)
        else:
            log.warning("SMTP není nastavené, e-mail se neposlal. Komu: %s\n%s", to, text)
        return

    msg = EmailMessage()
    msg["From"] = f"StudyBuddy <{settings.smtp_user}>"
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
