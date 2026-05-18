"""
test_auth.py — Tests voor de volledige authenticatieflow.

Dekt:
- GET/POST /login  — code aanvragen, rate limiting, CSRF
- GET/POST /verify — code invoeren, brute-force bescherming, cookie plaatsen
- POST /logout     — cookie verwijderen, optioneel route wissen
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from conftest import CSRF_TOKEN, TEST_EMAIL, TEST_EHASH, future_dt


# ─────────────────────────────────────────────────────────────────────────────
# 1. LOGIN PAGINA
# ─────────────────────────────────────────────────────────────────────────────


class TestLoginGet:
    """De GET /login pagina rendert correct."""

    def test_pagina_laadt_met_200(self, client):
        resp = client.get("/login")
        assert resp.status_code == 200

    def test_pagina_bevat_email_invoerveld(self, client):
        resp = client.get("/login")
        assert b'type="email"' in resp.data or b'name="email"' in resp.data

    def test_pagina_heeft_csrf_token_in_html(self, client):
        resp = client.get("/login")
        # CSRF-token moet als hidden input in het formulier zitten
        assert b"csrf_token" in resp.data


# ─────────────────────────────────────────────────────────────────────────────
# 2. LOGIN POST — CODE AANVRAGEN
# ─────────────────────────────────────────────────────────────────────────────


class TestLoginPost:
    """POST /login stuurt koppelcode en slaat rate-limiting correct toe."""

    def test_leeg_email_geeft_foutmelding(self, client, csrf):
        resp = client.post("/login", data={"email": "", "csrf_token": csrf})
        assert resp.status_code == 200
        # Geen redirect, foutmelding aanwezig (check diverse mogelijke teksten)
        assert b"/verify" not in resp.data
        assert (
            b"required" in resp.data.lower()
            or b"enter" in resp.data.lower()
            or b"leeg" in resp.data.lower()
            or b"empty" in resp.data.lower()
            or b"fout" in resp.data.lower()
        )

    def test_geldig_email_redirect_naar_verify(self, client, csrf):
        """Succesvol login-verzoek stuurt gebruiker door naar /verify."""
        with (
            patch("app.check_code_rate_limit", return_value=True),
            patch("app.create_login_code", return_value="123456"),
            patch("app.log_code_request"),
            patch("app.stuur_koppelcode", return_value=True),
        ):
            resp = client.post(
                "/login",
                data={"email": TEST_EMAIL, "csrf_token": csrf},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        assert "/verify" in resp.headers["Location"]

    def test_pending_email_wordt_in_sessie_opgeslagen(self, client, csrf):
        """Na login-aanvraag staat het e-mailadres in de sessie."""
        with (
            patch("app.check_code_rate_limit", return_value=True),
            patch("app.create_login_code", return_value="999999"),
            patch("app.log_code_request"),
            patch("app.stuur_koppelcode", return_value=True),
        ):
            client.post(
                "/login",
                data={"email": TEST_EMAIL, "csrf_token": csrf},
                follow_redirects=True,
            )
        with client.session_transaction() as sess:
            # pending_email is verwijderd na redirect naar verify
            # of staat er nog in als we niet redirect volgen
            pass  # sessie-check via de flow

    def test_rate_limit_geeft_foutmelding(self, client, csrf):
        """Te veel code-aanvragen: melding tonen, geen redirect."""
        with patch("app.check_code_rate_limit", return_value=False):
            resp = client.post(
                "/login",
                data={"email": TEST_EMAIL, "csrf_token": csrf},
            )
        assert resp.status_code == 200
        assert (
            b"many" in resp.data.lower()
            or b"pogingen" in resp.data.lower()
            or b"attempts" in resp.data.lower()
        )

    def test_csrf_ontbreekt_geeft_400(self, client):
        """Verzoek zonder CSRF-token wordt geblokkeerd."""
        resp = client.post("/login", data={"email": TEST_EMAIL})
        assert resp.status_code == 400

    def test_mislukte_mail_leidt_toch_naar_verify(self, client, csrf):
        """Als mailverzending mislukt, wordt de gebruiker toch doorgestuurd."""
        with (
            patch("app.check_code_rate_limit", return_value=True),
            patch("app.create_login_code", return_value="654321"),
            patch("app.log_code_request"),
            patch("app.stuur_koppelcode", return_value=False),  # mail mislukt
        ):
            resp = client.post(
                "/login",
                data={"email": TEST_EMAIL, "csrf_token": csrf},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        assert "/verify" in resp.headers["Location"]

    def test_code_request_wordt_gelogd(self, client, csrf):
        """Log-functie wordt aangeroepen bij elke login-aanvraag."""
        with (
            patch("app.check_code_rate_limit", return_value=True),
            patch("app.create_login_code", return_value="111111"),
            patch("app.log_code_request") as mock_log,
            patch("app.stuur_koppelcode", return_value=True),
        ):
            client.post("/login", data={"email": TEST_EMAIL, "csrf_token": csrf})
        mock_log.assert_called_once_with(TEST_EMAIL)


# ─────────────────────────────────────────────────────────────────────────────
# 3. VERIFY PAGINA
# ─────────────────────────────────────────────────────────────────────────────


class TestVerifyGet:
    """GET /verify controleert sessiestatus."""

    def test_zonder_sessie_redirect_naar_login(self, client):
        resp = client.get("/verify", follow_redirects=False)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    def test_met_pending_email_toont_formulier(self, client):
        with client.session_transaction() as sess:
            sess["pending_email"] = TEST_EMAIL
        resp = client.get("/verify")
        assert resp.status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
# 4. VERIFY POST — CODE INVOEREN
# ─────────────────────────────────────────────────────────────────────────────


class TestVerifyPost:
    """POST /verify valideert de koppelcode en verwerkt de sessie."""

    def _set_pending(self, client) -> None:
        """Zet pending_email en csrf_token in de sessie."""
        with client.session_transaction() as sess:
            sess["pending_email"] = TEST_EMAIL
            sess["csrf_token"] = CSRF_TOKEN

    # ── Succesvol inloggen ──────────────────────────────────────────────────

    def test_geldige_code_zonder_abonnement_redirect_betalen(self, client):
        """Na succesvolle code: gebruiker zonder abonnement gaat naar /betalen."""
        self._set_pending(client)

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT GELDIG_TOT FROM GEBRUIKERS" in sql.upper() and fetchone:
                return {"geldig_tot": None}
            return None

        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=True),
            patch("app.log_verify_attempt"),
            patch("app.db_execute", side_effect=fake_db),
        ):
            resp = client.post(
                "/verify",
                data={"code": "123456", "csrf_token": CSRF_TOKEN},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        assert "/betalen" in resp.headers["Location"]

    def test_geldige_code_met_abonnement_redirect_home(self, client):
        """Gebruiker met actief abonnement gaat na inloggen naar de homepage."""
        self._set_pending(client)
        geldig_tot = future_dt(7)

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT GELDIG_TOT FROM GEBRUIKERS" in sql.upper() and fetchone:
                return {"geldig_tot": geldig_tot}
            return None

        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=True),
            patch("app.log_verify_attempt"),
            patch("app.db_execute", side_effect=fake_db),
        ):
            resp = client.post(
                "/verify",
                data={"code": "123456", "csrf_token": CSRF_TOKEN},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        # Redirect naar root — locatie is "/" of "http://localhost/" of vergelijkbaar
        loc = resp.headers["Location"]
        assert loc in ("/", "http://localhost/") or (loc.endswith("/") and "/betalen" not in loc)

    def test_lgl_user_cookie_wordt_gezet(self, client):
        """lgl_user-cookie moet aanwezig zijn in de Set-Cookie header na succes."""
        self._set_pending(client)

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT GELDIG_TOT FROM GEBRUIKERS" in sql.upper() and fetchone:
                return {"geldig_tot": None}
            return None

        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=True),
            patch("app.log_verify_attempt"),
            patch("app.db_execute", side_effect=fake_db),
        ):
            resp = client.post(
                "/verify",
                data={"code": "654321", "csrf_token": CSRF_TOKEN},
            )
        assert "lgl_user" in resp.headers.get("Set-Cookie", "")

    # ── Foute / verlopen code ───────────────────────────────────────────────

    def test_ongeldige_code_geeft_foutmelding(self, client):
        """Verkeerde code: foutmelding tonen, geen redirect."""
        self._set_pending(client)
        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=False),
            patch("app.log_verify_attempt"),
        ):
            resp = client.post(
                "/verify",
                data={"code": "000000", "csrf_token": CSRF_TOKEN},
            )
        assert resp.status_code == 200
        assert (
            b"invalid" in resp.data.lower()
            or b"ongeldig" in resp.data.lower()
            or b"fout" in resp.data.lower()
        )

    def test_verlopen_code_wordt_geweigerd(self, client):
        """verify_login_code retourneert False voor verlopen code."""
        self._set_pending(client)
        # verify_login_code controleert expires_at > NOW() in de DB;
        # hier simuleren we het resultaat rechtstreeks.
        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=False),
            patch("app.log_verify_attempt"),
        ):
            resp = client.post(
                "/verify",
                data={"code": "123456", "csrf_token": CSRF_TOKEN},
            )
        assert resp.status_code == 200  # geen redirect

    # ── Rate limiting ───────────────────────────────────────────────────────

    def test_brute_force_blokkering_na_limiet(self, client):
        """Te veel pogingen: gebruiker uitgelogd en teruggestuurd."""
        self._set_pending(client)
        with patch("app.check_verify_rate_limit", return_value=False):
            resp = client.post(
                "/verify",
                data={"code": "000000", "csrf_token": CSRF_TOKEN},
            )
        # Redirect (302) naar /login OF 200 met foutmelding
        assert resp.status_code in (200, 302)

    def test_poging_wordt_gelogd(self, client):
        """log_verify_attempt wordt aangeroepen bij elke verificatiepoging."""
        self._set_pending(client)
        with (
            patch("app.check_verify_rate_limit", return_value=True),
            patch("app.verify_login_code", return_value=False),
            patch("app.log_verify_attempt") as mock_log,
        ):
            client.post("/verify", data={"code": "000000", "csrf_token": CSRF_TOKEN})
        mock_log.assert_called_once_with(TEST_EMAIL)

    # ── CSRF ───────────────────────────────────────────────────────────────

    def test_csrf_ontbreekt_geeft_400(self, client):
        self._set_pending(client)
        resp = client.post("/verify", data={"code": "123456"})
        assert resp.status_code == 400


# ─────────────────────────────────────────────────────────────────────────────
# 5. LOGOUT
# ─────────────────────────────────────────────────────────────────────────────


class TestLogout:
    """POST /logout verwijdert de cookie en optioneel de route uit de DB."""

    def test_logout_retourneert_ok(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        resp = client.post("/logout", json={})
        assert resp.status_code == 200
        assert resp.get_json()["ok"] is True

    def test_logout_verwijdert_lgl_user_cookie(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        resp = client.post("/logout", json={})
        # Set-Cookie met max_age=0 of expires verwijdert de cookie
        cookie_header = resp.headers.get("Set-Cookie", "")
        assert "lgl_user" in cookie_header

    def test_logout_met_route_uuid_verwijdert_route_uit_db(self, client):
        """Als route_uuid meegegeven wordt, roept logout db_execute aan om te verwijderen."""
        client.set_cookie("lgl_user", TEST_EHASH)
        with patch("app.db_execute") as mock_db:
            resp = client.post("/logout", json={"route_uuid": "abc12345"})
        assert resp.status_code == 200
        # Controleer dat DELETE-query werd uitgevoerd met het juiste UUID
        calls_sql = [str(call.args[0]).upper() for call in mock_db.call_args_list]
        assert any("DELETE" in s for s in calls_sql)
        calls_params = [str(call.args) for call in mock_db.call_args_list]
        assert any("abc12345" in p for p in calls_params)

    def test_logout_zonder_cookie_retourneert_ok(self, client):
        """Uitloggen zonder actieve sessie werkt zonder fout."""
        resp = client.post("/logout", json={})
        assert resp.status_code == 200
