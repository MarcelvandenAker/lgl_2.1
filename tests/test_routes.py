"""
test_routes.py — Tests voor route-generatie, persistentie en ophalen.

Dekt:
- POST /generate_route — authenticatie, rate limiting, veldvalidatie, succes
- GET  /route/<uuid>   — route ophalen via publieke UUID
- POST /route/opslaan  — route opslaan (tier4 only)
- GET  /route/ophalen  — opgeslagen route ophalen (tier4 only)
"""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from conftest import CSRF_TOKEN, TEST_EHASH, future_dt, make_db_stub


# ── Constanten ────────────────────────────────────────────────────────────────

GELDIG_ROUTE_PAYLOAD = {
    "creative_request": "Ontdek de mooiste plekken",
    "theme": "natuur",
    "transport_mode": "lopen",
    "target_duration_min": 90,
    "start_location": "52.3676,4.9041",
    "start_label": "Amsterdam Centraal",
    "end_strategy": "terug_naar_start",
    "country": "Netherlands",
    "city": "Amsterdam",
    "postal_code": "1012",
    "lang": "nl",
}

NEP_ROUTE_RESULTAAT = {
    "pois": [
        {"naam": "Vondelpark", "lat": 52.358, "lon": 4.868, "beschrijving": "Mooi park"},
    ],
    "total_distance_km": 5.2,
    "total_duration_min": 88,
    "deelroutes": [],
    "end_label": "Amsterdam Centraal",
    "beschrijving": "Een mooie wandeling door Amsterdam",
    "prompt_tokens": 100,
    "completion_tokens": 200,
    "total_tokens": 300,
}


# ─────────────────────────────────────────────────────────────────────────────
# 1. POST /generate_route — AUTHENTICATIE & ABONNEMENT
# ─────────────────────────────────────────────────────────────────────────────


class TestGenerateRouteAuth:
    """generate_route blokkeert correcte ongeauthenticeerde verzoeken."""

    def test_zonder_cookie_geeft_401(self, client):
        resp = client.post(
            "/generate_route",
            json=GELDIG_ROUTE_PAYLOAD,
            content_type="application/json",
        )
        assert resp.status_code == 401
        assert resp.get_json()["error"] == "niet_ingelogd"

    def test_cookie_zonder_abonnement_geeft_402(self, client):
        """Cookie aanwezig maar geen actief abonnement → 402."""
        client.set_cookie("lgl_user", TEST_EHASH)

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT GELDIG_TOT, PLAN FROM GEBRUIKERS" in sql.upper() and fetchone:
                return None  # Geen gebruiker
            return None

        with patch("app.db_execute", side_effect=fake_db):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        assert resp.status_code in (401, 402)

    def test_verlopen_abonnement_geeft_402(self, client):
        """Verlopen abonnement → 402."""
        client.set_cookie("lgl_user", TEST_EHASH)
        from conftest import past_dt

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            if "SELECT GELDIG_TOT, PLAN FROM GEBRUIKERS" in sql.upper() and fetchone:
                return {"geldig_tot": past_dt(60), "plan": "tier2"}
            return None

        with patch("app.db_execute", side_effect=fake_db):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        assert resp.status_code == 402


# ─────────────────────────────────────────────────────────────────────────────
# 2. POST /generate_route — RATE LIMITING
# ─────────────────────────────────────────────────────────────────────────────


class TestGenerateRouteRateLimit:
    """Rate limiting wordt correct toegepast per tier."""

    def test_tier2_rate_limit_geeft_429(self, client):
        """Tier2 met 4+ routes in het afgelopen uur → 429."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(1)

        stub = make_db_stub("tier2", geldig_tot=geldig_tot, route_count=4)

        with (
            patch("app.db_execute", side_effect=stub),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": False, "wacht_minuten": 30}),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        assert resp.status_code == 429
        data = resp.get_json()
        assert data["error"] == "rate_limit"

    def test_429_bevat_wachttijd(self, client):
        """Rate-limit response bevat de wachttijd in minuten."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(1)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": False, "wacht_minuten": 25}),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        assert resp.status_code == 429
        assert "25" in resp.get_json().get("message", "")

    def test_tier1_rate_limit_bericht_verschilt(self, client):
        """Tier1 krijgt een specifieke 'trial'-melding bij rate limit."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(1 / 24)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier1", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier1", "naam": "Try it out", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": False, "wacht_minuten": 45}),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        assert resp.status_code == 429
        data = resp.get_json()
        assert data["plan"] == "tier1"


# ─────────────────────────────────────────────────────────────────────────────
# 3. POST /generate_route — VELDVALIDATIE
# ─────────────────────────────────────────────────────────────────────────────


class TestGenerateRouteValidation:
    """Ontbrekende verplichte velden worden correct gerapporteerd."""

    def test_ontbrekend_veld_geeft_400(self, client):
        """Ontbrekend 'theme' veld resulteert in 400 met 'missing' lijst."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)
        incompleet = {k: v for k, v in GELDIG_ROUTE_PAYLOAD.items() if k != "theme"}

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request"),
            patch("app.insert_lglstat", return_value=1),
        ):
            resp = client.post(
                "/generate_route",
                json=incompleet,
                content_type="application/json",
            )
        assert resp.status_code == 400
        data = resp.get_json()
        assert "theme" in data.get("missing", [])

    def test_meerdere_ontbrekende_velden_worden_gerapporteerd(self, client):
        """Meerdere ontbrekende velden worden allemaal teruggegeven."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)
        incompleet = {"country": "Netherlands", "city": "Amsterdam"}

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request"),
            patch("app.insert_lglstat", return_value=1),
        ):
            resp = client.post(
                "/generate_route",
                json=incompleet,
                content_type="application/json",
            )
        assert resp.status_code == 400
        data = resp.get_json()
        assert len(data.get("missing", [])) >= 3


# ─────────────────────────────────────────────────────────────────────────────
# 4. POST /generate_route — SUCCESPAD
# ─────────────────────────────────────────────────────────────────────────────


class TestGenerateRouteSuccess:
    """Succesvolle route-generatie retourneert correct gevulde response."""

    def test_succesvolle_generatie_retourneert_200(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request"),
            patch("app.insert_lglstat", return_value=42),
            patch("app.update_lglstat"),
            patch("app.sla_route_op", return_value="abc12345"),
            patch("app.generate_route", return_value=NEP_ROUTE_RESULTAAT),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )

        assert resp.status_code == 200
        data = resp.get_json()
        assert "pois" in data
        assert "route_uuid" in data
        assert data["route_uuid"] == "abc12345"

    def test_response_bevat_verwachte_velden(self, client):
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request"),
            patch("app.insert_lglstat", return_value=1),
            patch("app.update_lglstat"),
            patch("app.sla_route_op", return_value="test1234"),
            patch("app.generate_route", return_value=NEP_ROUTE_RESULTAAT),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )

        data = resp.get_json()
        verwacht = [
            "route_uuid", "pois", "total_distance_km",
            "total_duration_min", "deelroutes", "end_label", "beschrijving",
        ]
        for veld in verwacht:
            assert veld in data, f"Verwacht veld '{veld}' ontbreekt in response"

    def test_generate_route_runtime_error_geeft_422(self, client):
        """Als generate_route een RuntimeError gooit (geen POIs), geeft 422."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request"),
            patch("app.insert_lglstat", return_value=1),
            patch("app.generate_route", side_effect=RuntimeError("Geen POIs gevonden")),
        ):
            resp = client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )

        assert resp.status_code == 422
        assert resp.get_json()["error"] == "geen_pois"

    def test_route_request_wordt_gelogd(self, client):
        """log_route_request wordt aangeroepen bij elke succesvolle generatie."""
        client.set_cookie("lgl_user", TEST_EHASH)
        geldig_tot = future_dt(7)

        with (
            patch("app.db_execute", side_effect=make_db_stub("tier2", geldig_tot=geldig_tot)),
            patch("app.get_actief_plan", return_value={"tier": "tier2", "naam": "Day Pass", "geldig_tot": geldig_tot}),
            patch("app.check_route_rate_limit", return_value={"allowed": True, "wacht_minuten": 0}),
            patch("app.log_route_request") as mock_log,
            patch("app.insert_lglstat", return_value=1),
            patch("app.update_lglstat"),
            patch("app.sla_route_op", return_value="abc12345"),
            patch("app.generate_route", return_value=NEP_ROUTE_RESULTAAT),
        ):
            client.post(
                "/generate_route",
                json=GELDIG_ROUTE_PAYLOAD,
                content_type="application/json",
            )
        mock_log.assert_called_once_with(TEST_EHASH)


# ─────────────────────────────────────────────────────────────────────────────
# 5. GET /route/<uuid> — ROUTE OPHALEN VIA UUID
# ─────────────────────────────────────────────────────────────────────────────


class TestRouteViaUUID:
    """Publieke endpoint voor het ophalen van een route via UUID."""

    def test_onbekende_uuid_geeft_404(self, client):
        with patch("app.haal_route_op", return_value=None):
            resp = client.get("/route/onbekend")
        assert resp.status_code == 404
        assert resp.get_json()["error"] == "niet_gevonden"

    def test_bekende_uuid_retourneert_routedata(self, client):
        nep_route = {
            "uuid": "abc12345",
            "city": "Amsterdam",
            "country": "Netherlands",
            "postal_code": "1012",
            "theme": "natuur",
            "transport_mode": "lopen",
            "target_duration_min": 90,
            "start_location": "52.3676,4.9041",
            "start_label": "Amsterdam Centraal",
            "end_strategy": "terug_naar_start",
            "lang": "nl",
            "route_data": {
                "pois": [],
                "total_distance_km": 5.0,
                "total_duration_min": 90,
                "deelroutes": [],
                "end_label": "Amsterdam Centraal",
                "beschrijving": "Test",
            },
        }
        with patch("app.haal_route_op", return_value=nep_route):
            resp = client.get("/route/abc12345")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["city"] == "Amsterdam"
        assert data["route_uuid"] == "abc12345"


# ─────────────────────────────────────────────────────────────────────────────
# 6. POST /route/opslaan  &  GET /route/ophalen — TIER4 ONLY
# ─────────────────────────────────────────────────────────────────────────────


class TestRouteOpslaanOphalen:
    """Route opslaan/ophalen is alleen beschikbaar voor tier4-gebruikers."""

    def test_opslaan_zonder_tier4_geeft_403(self, authed_client):
        """tier2-gebruiker mag routes niet opslaan."""
        resp = authed_client.post(
            "/route/opslaan",
            json={"pois": []},
            content_type="application/json",
        )
        assert resp.status_code == 403
        assert resp.get_json()["error"] == "tier4_required"

    def test_ophalen_zonder_tier4_geeft_403(self, authed_client):
        """tier2-gebruiker mag opgeslagen routes niet ophalen."""
        resp = authed_client.get("/route/ophalen")
        assert resp.status_code == 403

    def test_opslaan_met_tier4_geeft_ok(self, tier4_client):
        """Tier4-gebruiker kan een route opslaan (db_execute al gepatcht via fixture)."""
        resp = tier4_client.post(
            "/route/opslaan",
            json={"pois": [{"naam": "Test POI"}]},
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "ok"

    def test_opslaan_leeg_payload_geeft_400(self, tier4_client):
        """Leeg JSON-object retourneert 400."""
        resp = tier4_client.post(
            "/route/opslaan",
            json={},
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_ophalen_zonder_opgeslagen_route_geeft_404(self, tier4_client):
        """Als er geen opgeslagen route is, geeft /route/ophalen 404."""
        # make_db_stub retourneert None voor opgeslagen_routes standaard
        resp = tier4_client.get("/route/ophalen")
        assert resp.status_code == 404

    def test_ophalen_met_opgeslagen_route(self, client):
        """Tier4-gebruiker haalt correcte route-data op."""
        nep_route = {"pois": [{"naam": "Vondelpark"}], "beschrijving": "Mooi"}
        client.set_cookie("lgl_user", TEST_EHASH)
        stub = make_db_stub("tier4", opgeslagen_route=nep_route)
        with patch("app.db_execute", side_effect=stub):
            resp = client.get("/route/ophalen")
        assert resp.status_code == 200
        data = resp.get_json()
        assert "pois" in data
