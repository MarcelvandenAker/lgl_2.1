"""
conftest.py — Gedeelde fixtures voor de LGL testsuit.

Alle externe afhankelijkheden (database, HERE API, Mollie, Brevo mail)
worden volledig gemockt zodat tests geïsoleerd draaien zonder
netwerkverbinding of echte database.

Fixture-hiërarchie:
  app (session) → client → csrf / authed_client / tier4_client / tier1_client
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

# ── Omgevingsvariabelen instellen VÓÓR de app-import ─────────────────────────
# De app leest deze waarden op module-niveau; ze moeten dus voor de import klaar staan.
_FERNET_KEY = Fernet.generate_key().decode()

os.environ.update(
    {
        "FLASK_SECRET_KEY": "super-geheim-testsleutel-voor-testen-xyzabc",
        "HERE_API_KEY": "test_here_api_key",
        "MOLLIE_API_KEY": "test_mollie_api_key",
        "FERNET_KEY": _FERNET_KEY,
        "COOKIE_SECURE": "0",        # Geen Secure-cookies in tests (geen HTTPS)
        "BASE_URL": "http://localhost:5000",
        "INTERN_SLEUTEL": "test_intern_sleutel",
        "DB_HOST": "localhost",
        "DB_USER": "testuser",
        "DB_PASS": "testpass",
        "DB_NAME": "testdb",
        "BREVO_SMTP_USER": "test@example.com",
        "BREVO_SMTP_KEY": "test_smtp_key",
    }
)

# ── App importeren (pas ná env-vars) ─────────────────────────────────────────
from app import app as _flask_app  # noqa: E402

# ── Test-constanten ──────────────────────────────────────────────────────────
TEST_EMAIL: str = "test@example.com"
TEST_EHASH: str = hashlib.sha256(TEST_EMAIL.encode()).hexdigest()
CSRF_TOKEN: str = "test_csrf_token_abc123"

_fernet_instance = Fernet(_FERNET_KEY.encode())


# ── Hulpfuncties ─────────────────────────────────────────────────────────────

def encrypt_email(email: str = TEST_EMAIL) -> str:
    """Versleutel een e-mailadres met de test-Fernet-sleutel."""
    return _fernet_instance.encrypt(email.strip().lower().encode()).decode()


def future_dt(days: float = 7.0) -> datetime:
    """Geeft een datetime terug in de toekomst (UTC)."""
    return datetime.now(timezone.utc) + timedelta(days=days)


def past_dt(minutes: int = 60) -> datetime:
    """Geeft een datetime terug in het verleden (UTC)."""
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def make_db_stub(
    plan: str = "tier2",
    geldig_tot: datetime | None = None,
    route_count: int = 0,
    opgeslagen_route: dict | None = None,
) -> object:
    """
    Maakt een side_effect-functie voor patch('app.db_execute').

    Simuleert veelgebruikte SQL-queries op basis van patronen in de query-tekst.
    Tests kunnen dit aanvullen door app.db_execute verder te patchen.

    Args:
        plan: Abonnementstier van de testgebruiker ('tier1'–'tier4').
        geldig_tot: Vervaldatum abonnement; standaard 7 dagen in de toekomst.
        route_count: Aantal route-requests in het huidige uur (voor rate limiting).
        opgeslagen_route: Optioneel dict met opgeslagen route (tier4).
    """
    import json as _json

    if geldig_tot is None:
        geldig_tot = future_dt(7)
    ev = encrypt_email()

    def _stub(sql: str, params: tuple = (), fetchone: bool = False, fetchall: bool = False):
        s = " ".join(sql.split()).upper()

        # betaald_vereist / inject_plan — abonnement opzoeken
        if "SELECT GELDIG_TOT, PLAN FROM GEBRUIKERS" in s and fetchone:
            return {"geldig_tot": geldig_tot, "plan": plan}

        # betaal_pagina — inclusief e-mail
        if "SELECT GELDIG_TOT, PLAN, EMAIL_VERSLEUTELD FROM GEBRUIKERS" in s and fetchone:
            return {"geldig_tot": geldig_tot, "plan": plan, "email_versleuteld": ev}

        # Bevestigingsmail ophalen
        if "SELECT EMAIL_VERSLEUTELD FROM GEBRUIKERS" in s and fetchone:
            return {"email_versleuteld": ev}

        # SELECT GELDIG_TOT FROM GEBRUIKERS (na verify)
        if "SELECT GELDIG_TOT FROM GEBRUIKERS" in s and fetchone:
            return {"geldig_tot": geldig_tot}

        # Rate limiting: aantal route-requests tellen
        if "COUNT(*) AS AANTAL" in s and fetchone:
            oudste = past_dt(30) if route_count > 0 else None
            return {"aantal": route_count, "oudste": oudste}

        # Rate limiting login codes
        if "COUNT(*) AS COUNT" in s and fetchone:
            return {"count": 0}

        # Opgeslagen route ophalen
        if "SELECT ROUTE_DATA" in s and "OPGESLAGEN_ROUTES" in s and fetchone:
            if opgeslagen_route:
                return {
                    "route_data": _json.dumps(opgeslagen_route),
                    "opgeslagen_op": datetime.now(),
                }
            return None

        # Route ophalen via UUID
        if "SELECT * FROM ROUTES WHERE UUID" in s and fetchone:
            return None

        # Betalen/bedankt pagina
        if "SELECT B.PLAN FROM BETALINGEN" in s and fetchone:
            return None

        if fetchall:
            return []
        return None  # INSERT / UPDATE / DELETE

    return _stub


# ── App / Client fixtures ─────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def app():
    """Flask-applicatie in test-modus (één instantie per test-sessie)."""
    _flask_app.config["TESTING"] = True
    return _flask_app


@pytest.fixture()
def client(app):
    """Basis test-client zonder authenticatie of abonnement."""
    return app.test_client()


@pytest.fixture()
def csrf(client) -> str:
    """
    Plaatst een CSRF-token in de sessie en geeft de waarde terug.
    Gebruik bij alle POST-verzoeken die CSRF-validatie vereisen.
    """
    with client.session_transaction() as sess:
        sess["csrf_token"] = CSRF_TOKEN
    return CSRF_TOKEN


# ── Geauthenticeerde client-fixtures ─────────────────────────────────────────

@pytest.fixture()
def authed_client(client):
    """
    Test-client met geldige lgl_user-cookie en actief tier2-abonnement.
    app.db_execute wordt voor directe SQL-aanroepen in app.py gemockt.
    """
    client.set_cookie("lgl_user", TEST_EHASH)
    with client.session_transaction() as sess:
        sess["csrf_token"] = CSRF_TOKEN
    with patch("app.db_execute", side_effect=make_db_stub("tier2")):
        yield client


@pytest.fixture()
def tier4_client(client):
    """Test-client met tier4 (Adventurer) abonnement — kan routes opslaan."""
    client.set_cookie("lgl_user", TEST_EHASH)
    with client.session_transaction() as sess:
        sess["csrf_token"] = CSRF_TOKEN
    with patch("app.db_execute", side_effect=make_db_stub("tier4")):
        yield client


@pytest.fixture()
def tier1_client(client):
    """Test-client met tier1 abonnement (1 uur geldig, nog routes beschikbaar)."""
    geldig_tot = future_dt(1 / 24)  # 1 uur
    client.set_cookie("lgl_user", TEST_EHASH)
    with client.session_transaction() as sess:
        sess["csrf_token"] = CSRF_TOKEN
    with patch("app.db_execute", side_effect=make_db_stub("tier1", geldig_tot=geldig_tot)):
        yield client
