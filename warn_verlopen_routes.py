"""
warn_verlopen_routes.py
-----------------------
Stuurt een Brevo-mail naar gebruikers waarvan het abonnement over 3 dagen verloopt
én die minstens 1 opgeslagen route hebben.

Draait als PythonAnywhere scheduled task: dagelijks, bijv. 08:00 UTC.
Instellen via: https://www.pythonanywhere.com/user/LenD/schedule/
"""

import os
import sys
import logging
from pathlib import Path

# PythonAnywhere: zorg dat de app-root in het pad staat
BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from dotenv import load_dotenv
load_dotenv(BASE_DIR / ".env")

from lgl_db import haal_gebruikers_voor_verloop_warning
from mail import send_brevo_email
from cryptography.fernet import Fernet, InvalidToken

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

DAGEN_VOOR_VERLOPEN = 3

FERNET_KEY = os.environ.get("FERNET_KEY")
fernet     = Fernet(FERNET_KEY.encode()) if FERNET_KEY else None


def ontsleutel_email(email_versleuteld: str) -> str | None:
    if not fernet or not email_versleuteld:
        return None
    try:
        return fernet.decrypt(email_versleuteld.encode()).decode()
    except (InvalidToken, Exception):
        return None


def stuur_verloop_warning(email: str, tier: str, geldig_tot) -> bool:
    """Stuurt de verloopwaarschuwing naar één gebruiker."""
    datum_str  = geldig_tot.strftime("%d %b %Y") if geldig_tot else "binnenkort"
    tier_label = {"tier3": "City Week", "tier4": "Adventurous Month"}.get(tier, tier)

    subject = f"Je {tier_label} verloopt over {DAGEN_VOOR_VERLOPEN} dagen"

    html = f"""
    <html><body style="font-family:sans-serif;color:#333;max-width:520px;margin:auto;padding:24px">
      <h2 style="color:#2d6a4f">Je opgeslagen routes verdwijnen binnenkort</h2>
      <p>Je <strong>{tier_label}</strong> abonnement verloopt op <strong>{datum_str}</strong>.</p>
      <p>Na verlopen kun je je opgeslagen routes niet meer bekijken.
         Verleng je abonnement om ze te bewaren.</p>
      <p style="margin-top:24px">
        <a href="https://app.letsgetlost.fun"
           style="background:#2d6a4f;color:#fff;padding:12px 24px;
                  border-radius:8px;text-decoration:none;font-weight:bold">
          Terug naar Let's Get Lost
        </a>
      </p>
      <p style="margin-top:32px;font-size:12px;color:#999">
        Je ontvangt dit bericht omdat je een actief abonnement hebt op letsgetlost.fun.
      </p>
    </body></html>
    """

    plain = (
        f"Je {tier_label} verloopt op {datum_str}.\n\n"
        f"Na verlopen kun je je opgeslagen routes niet meer bekijken.\n"
        f"Verleng je abonnement op https://app.letsgetlost.fun\n"
    )

    return send_brevo_email(email, subject, html, plain)


def main():
    logger.info("▶ warn_verlopen_routes.py — check voor verlopen over %s dagen", DAGEN_VOOR_VERLOPEN)

    gebruikers = haal_gebruikers_voor_verloop_warning(DAGEN_VOOR_VERLOPEN)
    logger.info("  %s gebruiker(s) gevonden", len(gebruikers))

    verzonden = 0
    fouten    = 0

    for g in gebruikers:
        email = ontsleutel_email(g.get("email_versleuteld", ""))
        if not email:
            logger.warning("  ⚠ Kan e-mail niet ontsleutelen voor hash %s", g["email_hash"][:8])
            fouten += 1
            continue

        ok = stuur_verloop_warning(email, g["plan"], g["geldig_tot"])
        if ok:
            logger.info("  ✉ Verstuurd naar %s (tier=%s, verloopt=%s)",
                        email, g["plan"], g["geldig_tot"])
            verzonden += 1
        else:
            logger.error("  ✗ Versturen mislukt voor %s", email)
            fouten += 1

    logger.info("✅ Klaar — %s verzonden, %s fouten", verzonden, fouten)


if __name__ == "__main__":
    main()