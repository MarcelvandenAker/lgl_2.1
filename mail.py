import smtplib
import os
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger(__name__)

def send_brevo_email(to_address, subject, html_body, plain_body=None):
    smtp_user = os.environ.get('BREVO_SMTP_USER')
    smtp_key  = os.environ.get('BREVO_SMTP_KEY')
    mail_from = os.environ.get('MAIL_FROM', 'noreply@letsgetlost.fun')
    mail_name = os.environ.get('MAIL_FROM_NAME', "Let's Get Lost")

    msg = MIMEMultipart('alternative')
    msg['Subject'] = subject
    msg['From']    = f"{mail_name} <{mail_from}>"
    msg['To']      = to_address

    # Plaintext fallback
    if plain_body:
        msg.attach(MIMEText(plain_body, 'plain'))

    # HTML versie
    msg.attach(MIMEText(html_body, 'html'))

    try:
        with smtplib.SMTP('smtp-relay.brevo.com', 587) as server:
            server.starttls()
            server.login(smtp_user, smtp_key)
            server.sendmail(mail_from, [to_address], msg.as_string())
        return True
    except Exception:
        logger.error("Fout bij versturen mail naar %s", to_address, exc_info=True)
        return False