"""
test_api.py — Tests voor publieke API-endpoints.

Dekt:
- GET /api/autosuggest        — HERE geocode-suggesties (gemockt)
- GET /api/reverse-geocode    — HERE reverse geocoding (gemockt)
- GET /translations/<lang>.json — vertalingsbestanden serveren
- GET /about                  — statische over-pagina
- GET /                       — homepage
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


# ── Helper: nep HERE API-response ─────────────────────────────────────────────

def _here_response(items: list | None = None) -> MagicMock:
    """Bouwt een nep-requests.Response voor HERE API-calls."""
    mock = MagicMock()
    mock.raise_for_status.return_value = None
    mock.json.return_value = {"items": items or []}
    return mock


# ─────────────────────────────────────────────────────────────────────────────
# 1. GET /api/autosuggest
# ─────────────────────────────────────────────────────────────────────────────


class TestAutosuggest:
    """Geocode-autocomplete endpoint met validatie en HERE-integratie."""

    def test_query_te_kort_geeft_lege_lijst(self, client):
        """Query korter dan 3 tekens → {"items": []} zonder HERE-aanroep."""
        resp = client.get("/api/autosuggest?q=am")
        assert resp.status_code == 200
        assert resp.get_json() == {"items": []}

    def test_query_te_lang_geeft_400(self, client):
        """Query langer dan 200 tekens → 400 fout."""
        resp = client.get(f"/api/autosuggest?q={'x' * 201}")
        assert resp.status_code == 400

    def test_geldige_query_roept_here_api_aan(self, client):
        """Een query van 3+ tekens resulteert in een HERE-aanroep."""
        nep_items = [
            {"title": "Amsterdam, Nederland", "position": {"lat": 52.37, "lng": 4.89}},
        ]
        with patch("requests.get", return_value=_here_response(nep_items)) as mock_get:
            resp = client.get("/api/autosuggest?q=Ams")

        assert resp.status_code == 200
        mock_get.assert_called_once()
        assert "autosuggest.search.hereapi.com" in mock_get.call_args[0][0]

    def test_geldige_query_retourneert_items(self, client):
        """Items met position worden correct doorgegeven."""
        nep_items = [
            {"title": "Amsterdam", "position": {"lat": 52.37, "lng": 4.89}},
            {"title": "Amstelveen", "position": {"lat": 52.31, "lng": 4.86}},
        ]
        with patch("requests.get", return_value=_here_response(nep_items)):
            resp = client.get("/api/autosuggest?q=Amst")

        data = resp.get_json()
        assert len(data["items"]) == 2

    def test_items_zonder_position_worden_gefilterd(self, client):
        """Items zonder position-veld worden eruit gefilterd."""
        nep_items = [
            {"title": "Amsterdam", "position": {"lat": 52.37, "lng": 4.89}},
            {"title": "Zonder positie"},  # geen position
        ]
        with patch("requests.get", return_value=_here_response(nep_items)):
            resp = client.get("/api/autosuggest?q=Amst")

        data = resp.get_json()
        assert len(data["items"]) == 1

    def test_upstream_fout_geeft_502(self, client):
        """HERE API onbereikbaar → 502 upstream_error."""
        import requests as _req

        with patch("requests.get", side_effect=_req.exceptions.ConnectionError("timeout")):
            resp = client.get("/api/autosuggest?q=Rotterdam")

        assert resp.status_code == 502
        assert resp.get_json()["error"] == "upstream_error"

    def test_query_zonder_parameter_geeft_lege_lijst(self, client):
        """Geen q-parameter → lege lijst (q = '', lengte 0 < 3)."""
        resp = client.get("/api/autosuggest")
        assert resp.status_code == 200
        assert resp.get_json() == {"items": []}


# ─────────────────────────────────────────────────────────────────────────────
# 2. GET /api/reverse-geocode
# ─────────────────────────────────────────────────────────────────────────────


class TestReverseGeocode:
    """Reverse geocoding via HERE API."""

    def test_ontbrekende_params_geeft_400(self, client):
        resp = client.get("/api/reverse-geocode")
        assert resp.status_code == 400
        assert resp.get_json()["error"] == "missing_params"

    def test_alleen_lat_geeft_400(self, client):
        resp = client.get("/api/reverse-geocode?lat=52.37")
        assert resp.status_code == 400

    def test_alleen_lng_geeft_400(self, client):
        resp = client.get("/api/reverse-geocode?lng=4.89")
        assert resp.status_code == 400

    def test_geldige_coords_retourneert_here_data(self, client):
        """Geldige lat/lng → HERE-data wordt doorgegeven."""
        nep_data = {"items": [{"address": {"city": "Amsterdam"}}]}
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = nep_data

        with patch("requests.get", return_value=mock_resp) as mock_get:
            resp = client.get("/api/reverse-geocode?lat=52.37&lng=4.89")

        assert resp.status_code == 200
        assert resp.get_json() == nep_data
        mock_get.assert_called_once()
        assert "revgeocode.search.hereapi.com" in mock_get.call_args[0][0]

    def test_upstream_fout_geeft_502(self, client):
        """HERE API onbereikbaar → 502."""
        import requests as _req

        with patch("requests.get", side_effect=_req.exceptions.Timeout("timeout")):
            resp = client.get("/api/reverse-geocode?lat=52.37&lng=4.89")

        assert resp.status_code == 502


# ─────────────────────────────────────────────────────────────────────────────
# 3. GET /translations/<lang>.json
# ─────────────────────────────────────────────────────────────────────────────


class TestTranslations:
    """Vertalingsbestanden worden correct geserveerd."""

    def test_nl_vertaling_retourneert_200(self, client):
        resp = client.get("/translations/nl.json")
        assert resp.status_code == 200
        assert resp.content_type == "application/json"

    def test_en_vertaling_retourneert_200(self, client):
        resp = client.get("/translations/en.json")
        assert resp.status_code == 200

    def test_de_vertaling_retourneert_200(self, client):
        resp = client.get("/translations/de.json")
        assert resp.status_code == 200

    def test_vertaling_is_geldig_json(self, client):
        """Response body is parseerbaar JSON met meer dan 10 sleutels."""
        import json

        resp = client.get("/translations/nl.json")
        data = json.loads(resp.data)
        assert isinstance(data, dict)
        assert len(data) > 10

    def test_onbekende_taal_geeft_404(self, client):
        resp = client.get("/translations/xx.json")
        assert resp.status_code == 404

    def test_sql_injectie_in_taal_geeft_404(self, client):
        """Kwaadaardig taalpad wordt veilig afgewezen."""
        resp = client.get("/translations/../../../etc/passwd.json")
        # Flask routing zal dit al verwerpen, maar voor de zekerheid
        assert resp.status_code in (404, 400, 308)


# ─────────────────────────────────────────────────────────────────────────────
# 4. OVERIGE PAGINA'S
# ─────────────────────────────────────────────────────────────────────────────


class TestOverigePaginas:
    """Statische pagina's retourneren 200."""

    def test_homepage_laadt(self, client):
        resp = client.get("/")
        assert resp.status_code == 200

    def test_about_pagina_laadt(self, client):
        resp = client.get("/about")
        assert resp.status_code == 200

    def test_about_bevat_versienummer(self, client):
        resp = client.get("/about")
        # APP_VERSION is "0.9.8" — moet in de pagina staan
        assert b"0.9" in resp.data

    def test_onbekende_url_geeft_404(self, client):
        resp = client.get("/deze-pagina-bestaat-niet")
        assert resp.status_code == 404
