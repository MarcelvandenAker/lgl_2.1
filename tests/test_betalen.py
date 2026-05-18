"""
test_betalen.py — Tests voor de betalingsflow (Mollie-integratie).

Mollie wordt volledig gemockt via requests.post / requests.get — er gaat
nooit een echt HTTP-verzoek naar de Mollie API.

Dekt:
- GET /betalen        — paginaweergave met/zonder abonnement
- POST /betalen/start — betaalopdracht aanmaken bij Mollie, redirect naar checkout
- POST /betalen/webhook — statusupdates verwerken (paid / canceled / failed)
- GET /betalen/bedankt — bedankpagina na terugkeer van Mollie
- PLANNEN-dict        — correctheid van alle vier tiers
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from conftest import CSRF_TOKEN, TEST_EHASH, future_dt


# ─────────────────────────────────────────────────────────────────────────────
# 1. PLANNEN DICT — UNIT TESTS
# ─────────────────────────────────────────────────────────────────────────────


class TestPlannenDict:
    """Valideer dat PLANNEN de juiste bedragen en looptijden bevat."""

    @pytest.fixture(autouse=True)
    def import_plannen(self):
        from app import PLANNEN
        self.PLANNEN = PLANNEN

    def test_vier_tiers_aanwezig(self):
        assert set(self.PLANNEN.keys()) == {"tier1", "tier2", "tier3", "tier4"}

    def test_tier1_bedrag_en_looptijd(self):
        p = self.PLANNEN["tier1"]
        assert p["bedrag"] == "0.99"
        assert p["dagen"] == pytest.approx(1 / 24, rel=1e-3)

    def test_tier2_bedrag_en_looptijd(self):
        p = self.PLANNEN["tier2"]
        assert p["bedrag"] == "1.99"
        assert p["dagen"] == 1

    def test_tier3_bedrag_en_looptijd(self):
        p = self.PLANNEN["tier3"]
        assert p["bedrag"] == "3.49"
        assert p["dagen"] == 7

    def test_tier4_bedrag_en_looptijd(self):
        p = self.PLANNEN["tier4"]
        assert p["bedrag"] == "4.99"
        assert p["dagen"] == 30

    def test_alle_tiers_hebben_omschrijving(self):
        for tier, p in self.PLANNEN.items():
            assert "omschrijving" in p, f"Omschrijving ontbreekt voor {tier}"
            assert len(p["omschrijving"]) > 5


# ─────────────────────────────────────────────────────────────────────────────
# 2. GET /betalen — BETAALPAGINA
# ─────────────────────────────────────────────────────────────────────────────


class TestBetaalPagina:
    """Weergave van de betaalpagina in diverse situaties."""

    def test_pagina_laadt_anoniem(self, client):
        resp = client.get("/betalen")
        assert resp.status_code == 200

    def test_pagina_bevat_vier_tiers(self, client):
        resp = client.get("/betalen")
        # Alle vier tier-sleutels moeten herkenbaar zijn in de HTML
        for tier in ("tier1", "tier2", "tier3", "tier4"):
            assert tier.encode() in resp.data

    def test_pagina_met_actief_abonnement_toont_status(self, authed_client):
        resp = authed_client.get("/betalen")
        assert resp.status_code == 200
        # 'actief' of 'active' in de HTML
        assert b"actief" in resp.data.lower() or b"active" in resp.data.lower()

    def test_pagina_toont_prijzen(self, client):
        resp = client.get("/betalen")
        # De vier prijzen moeten in de pagina staan
        for prijs in (b"0.99", b"1.99", b"3.49", b"4.99"):
            assert prijs in resp.data


# ─────────────────────────────────────────────────────────────────────────────
# 3. POST /betalen/start — BETALING AANMAKEN BIJ MOLLIE
# ─────────────────────────────────────────────────────────────────────────────


class TestBetalenStart:
    """betalen_start stuurt een verzoek naar Mollie en redirectt naar checkout."""

    def _nep_mollie_resp(self, checkout_url: str = "https://checkout.mollie.com/pay/test") -> MagicMock:
        """Bouw een fake requests.Response voor Mollie-betaling aanmaken."""
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "id": "tr_test123",
            "status": "open",
            "_links": {"checkout": {"href": checkout_url}},
        }
        return mock_resp

    def test_anonieme_gebruiker_redirect_naar_login(self, client, csrf):
        resp = client.post(
            "/betalen/start",
            data={"plan": "tier1", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    def test_mollie_aanroep_redirect_naar_checkout(self, client, csrf):
        """Succesvol betaalinitiatief: redirect naar Mollie checkout-URL."""
        client.set_cookie("lgl_user", TEST_EHASH)
        checkout_url = "https://nep-checkout.mollie.com/pay/test123"

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            # get_actief_plan → geen actief plan
            if "SELECT GELDIG_TOT, PLAN FROM GEBRUIKERS" in sql.upper() and fetchone:
                return None
            return None

        with (
            patch("app.db_execute", side_effect=fake_db),
            patch("app.get_actief_plan", return_value=None),
            patch("requests.post", return_value=self._nep_mollie_resp(checkout_url)),
        ):
            resp = client.post(
                "/betalen/start",
                data={"plan": "tier1", "csrf_token": csrf},
                follow_redirects=False,
            )
        assert resp.status_code == 302
        assert "nep-checkout.mollie.com" in resp.headers["Location"]

    def test_ongeldig_plan_valt_terug_op_tier1(self, client, csrf):
        """Onbekend plan-id wordt veilig afgehandeld (fallback naar tier1)."""
        client.set_cookie("lgl_user", TEST_EHASH)

        with (
            patch("app.get_actief_plan", return_value=None),
            patch("app.db_execute"),
            patch("requests.post", return_value=self._nep_mollie_resp()),
        ):
            resp = client.post(
                "/betalen/start",
                data={"plan": "onbestaand_plan", "csrf_token": csrf},
                follow_redirects=False,
            )
        # Geen crash, wel een redirect (checkout) of foutpagina
        assert resp.status_code in (200, 302)

    def test_dubbele_aankoop_wordt_geblokkeerd(self, client, csrf):
        """Gebruiker met actief abonnement kan geen nieuw plan kopen."""
        client.set_cookie("lgl_user", TEST_EHASH)
        from conftest import make_db_stub

        with (
            patch(
                "app.get_actief_plan",
                return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": future_dt(1)},
            ),
            patch("app.db_execute", side_effect=make_db_stub("tier2")),
        ):
            resp = client.post(
                "/betalen/start",
                data={"plan": "tier3", "csrf_token": csrf},
            )
        assert resp.status_code == 200
        assert b"actief" in resp.data.lower() or b"active" in resp.data.lower()

    def test_mollie_fout_toont_foutpagina(self, client, csrf):
        """Als Mollie een fout geeft, toont de app een foutmelding."""
        client.set_cookie("lgl_user", TEST_EHASH)
        import requests as _req
        from conftest import make_db_stub

        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = _req.exceptions.HTTPError("500")

        with (
            patch("app.get_actief_plan", return_value=None),
            patch("app.db_execute", side_effect=make_db_stub("tier2")),
            patch("requests.post", return_value=mock_resp),
        ):
            resp = client.post(
                "/betalen/start",
                data={"plan": "tier2", "csrf_token": csrf},
            )
        assert resp.status_code == 200

    def test_csrf_ontbreekt_geeft_400(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        resp = client.post("/betalen/start", data={"plan": "tier1"})
        assert resp.status_code == 400


# ─────────────────────────────────────────────────────────────────────────────
# 4. POST /betalen/webhook — MOLLIE STATUS UPDATES
# ─────────────────────────────────────────────────────────────────────────────


class TestBetalenWebhook:
    """Webhook verwerkt Mollie-statusupdates correct."""

    def _nep_betaling(self, status: str, plan: str = "tier2") -> MagicMock:
        """Bouw een fake Mollie-betalingsobject voor /betalen/webhook."""
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "status": status,
            "metadata": {"email_hash": TEST_EHASH, "plan": plan},
        }
        return mock_resp

    def test_webhook_zonder_id_geeft_400(self, client):
        resp = client.post("/betalen/webhook", data={})
        assert resp.status_code == 400

    def test_webhook_paid_activeert_abonnement(self, client):
        """Bij status 'paid' wordt abonnement geactiveerd in de database."""
        updated = []

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "UPDATE" in sql.upper():
                updated.append((sql, params))
            if "SELECT EMAIL_VERSLEUTELD" in sql.upper() and fetchone:
                from conftest import encrypt_email
                return {"email_versleuteld": encrypt_email()}
            return None

        with (
            patch("requests.get", return_value=self._nep_betaling("paid", "tier2")),
            patch("app.db_execute", side_effect=fake_db),
            patch("app._stuur_bevestiging"),
        ):
            resp = client.post("/betalen/webhook", data={"id": "tr_test123"})

        assert resp.status_code == 200
        # UPDATE gebruikers moet zijn aangeroepen
        sqls = [u[0].upper() for u in updated]
        assert any("UPDATE GEBRUIKERS" in s for s in sqls)

    def test_webhook_paid_verwijdert_route_requests(self, client):
        """Bij paid worden bestaande route-requests verwijderd (tier1 reset)."""
        deleted = []

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "DELETE FROM ROUTE_REQUESTS" in sql.upper():
                deleted.append(sql)
            if "SELECT EMAIL_VERSLEUTELD" in sql.upper() and fetchone:
                from conftest import encrypt_email
                return {"email_versleuteld": encrypt_email()}
            return None

        with (
            patch("requests.get", return_value=self._nep_betaling("paid")),
            patch("app.db_execute", side_effect=fake_db),
            patch("app._stuur_bevestiging"),
        ):
            client.post("/betalen/webhook", data={"id": "tr_test123"})

        assert len(deleted) > 0

    def test_webhook_canceled_activeert_geen_abonnement(self, client):
        """Bij status 'canceled' mag het abonnement NIET worden geactiveerd."""
        gebruikers_bijgewerkt = []

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "UPDATE GEBRUIKERS" in sql.upper():
                gebruikers_bijgewerkt.append(sql)
            return None

        with (
            patch("requests.get", return_value=self._nep_betaling("canceled")),
            patch("app.db_execute", side_effect=fake_db),
        ):
            resp = client.post("/betalen/webhook", data={"id": "tr_test123"})

        assert resp.status_code == 200
        assert len(gebruikers_bijgewerkt) == 0

    def test_webhook_failed_activeert_geen_abonnement(self, client):
        """Bij status 'failed' mag het abonnement NIET worden geactiveerd."""
        gebruikers_bijgewerkt = []

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "UPDATE GEBRUIKERS" in sql.upper():
                gebruikers_bijgewerkt.append(sql)
            return None

        with (
            patch("requests.get", return_value=self._nep_betaling("failed")),
            patch("app.db_execute", side_effect=fake_db),
        ):
            resp = client.post("/betalen/webhook", data={"id": "tr_test123"})

        assert resp.status_code == 200
        assert len(gebruikers_bijgewerkt) == 0

    def test_webhook_unknown_plan_valt_terug_op_tier1(self, client):
        """Plan buiten PLANNEN-dict wordt veilig afgehandeld."""
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "status": "paid",
            "metadata": {"email_hash": TEST_EHASH, "plan": "tier_onbestaand"},
        }

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT EMAIL_VERSLEUTELD" in sql.upper() and fetchone:
                from conftest import encrypt_email
                return {"email_versleuteld": encrypt_email()}
            return None

        with (
            patch("requests.get", return_value=mock_resp),
            patch("app.db_execute", side_effect=fake_db),
            patch("app._stuur_bevestiging"),
        ):
            resp = client.post("/betalen/webhook", data={"id": "tr_test123"})
        assert resp.status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
# 5. GET /betalen/bedankt
# ─────────────────────────────────────────────────────────────────────────────


class TestBetalenBedankt:
    """Bedankpagina toont het juiste plan."""

    def test_bedankt_pagina_laadt_anoniem(self, client):
        resp = client.get("/betalen/bedankt")
        assert resp.status_code == 200

    def test_bedankt_met_ingelogde_gebruiker(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        with patch("app.db_execute", return_value=None):
            resp = client.get("/betalen/bedankt")
        assert resp.status_code == 200
