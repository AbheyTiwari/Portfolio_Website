import html
import logging
import re
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import resend

from app.core.config import Settings

logger = logging.getLogger("app.email")


def send_notification(user_message: str, ai_reply: str, settings: Settings) -> None:
    safe_user_message = html.escape(user_message, quote=True)
    safe_ai_reply = html.escape(ai_reply, quote=True)
    html_body = f"""
    <html><body style="font-family:monospace;background:#0a0a0a;color:#f0ede8;padding:2rem;">
    <h2>Someone wants to connect via the portfolio AI</h2>
    <p>{datetime.now().strftime('%d %B %Y at %H:%M:%S')}</p>
    <h3>Their message:</h3><div>{safe_user_message}</div>
    <h3>AI replied:</h3><div>{safe_ai_reply}</div>
    </body></html>
    """
    subject = re.sub(r"[\r\n]+", " ", f"Portfolio contact — {datetime.now():%d %b %Y %H:%M}")
    recipient = settings.notify_email or ""
    if not recipient:
        logger.info("notification_skipped", extra={"event": "notification_skipped", "provider": "none"})
        return

    if settings.resend_api_key:
        try:
            resend.api_key = settings.resend_api_key.get_secret_value()
            resend.Emails.send({
                "from": "onboarding@resend.dev",
                "to": recipient,
                "subject": subject,
                "html": html_body,
            })
            logger.info("notification_sent", extra={"event": "notification_sent", "provider": "resend"})
            return
        except Exception as exc:
            logger.warning(
                "notification_provider_failed",
                extra={"event": "notification_provider_failed", "provider": "resend", "error_type": type(exc).__name__},
            )

    if settings.smtp_email and settings.smtp_password:
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = settings.smtp_email
            msg["To"] = recipient
            msg.attach(MIMEText(html_body, "html"))
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
                server.login(settings.smtp_email, settings.smtp_password.get_secret_value())
                server.sendmail(settings.smtp_email, recipient, msg.as_string())
            logger.info("notification_sent", extra={"event": "notification_sent", "provider": "smtp"})
        except Exception as exc:
            logger.warning(
                "notification_provider_failed",
                extra={"event": "notification_provider_failed", "provider": "smtp", "error_type": type(exc).__name__},
            )
    else:
        logger.info("notification_skipped", extra={"event": "notification_skipped", "provider": "none"})
