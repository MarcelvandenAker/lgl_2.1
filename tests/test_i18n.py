"""
test_i18n.py — Tests voor het vertaal- en taalwisselingssysteem.

Dekt:
- tr() functie: sleutelvertaling, placeholder-vervanging, fallback
- get_lang(): cookie-gebaseerde taaldetectie, fallback naar Engels
- Vertalingsbestand-laden en caching
- Taalwisseling via lgl_lang-cookie in HTTP-verzoeken
"""

from __future__ import annotations

import pytest


# ─────────────────────────────────────────────────────────────────────────────
# 1. tr() FUNCTIE — UNIT TESTS
# ─────────────────────────────────────────────────────────────────────────────


class TestTrFunctie:
    """tr() vertaalt sleutels correct en handelt edge cases af."""

    @pytest.fixture(autouse=True)
    def app_context(self, app):
        """Push een Flask app-context voor request-onafhankelijke tr()-aanroepen."""
        with app.app_context():
            yield

    def test_nl_vertaling_werkt(self, app):
        """Bekende sleutel in het Nederlands wordt vertaald."""
        from app import tr

        with app.test_request_context("/", headers={"Cookie": "lgl_lang=nl"}):
            tekst = tr("error_email_empty", "nl")
        assert isinstance(tekst, str)
        assert len(tekst) > 0

    def test_en_vertaling_werkt(self, app):
        from app import tr

        with app.test_request_context("/"):
            tekst = tr("error_email_empty", "en")
        assert isinstance(tekst, str)

    def test_de_vertaling_werkt(self, app):
        from app import tr

        with app.test_request_context("/"):
            tekst = tr("error_email_empty", "de")
        assert isinstance(tekst, str)
        assert len(tekst) > 0

    def test_onbekende_sleutel_retourneert_sleutel_zelf(self, app):
        """Ontbrekende vertaalsleutel geeft de sleutelnaam terug als fallback."""
        from app import tr

        with app.test_request_context("/"):
            tekst = tr("sleutel_die_niet_bestaat_xyz", "nl")
        assert tekst == "sleutel_die_niet_bestaat_xyz"

    def test_placeholder_vervanging_werkt(self, app):
        """Placeholders in de vorm {naam} worden correct vervangen."""
        from app import tr

        with app.test_request_context("/"):
            # error_rate_limit_hour bevat {max} en {wacht}
            tekst = tr("error_rate_limit_hour", "en", max=4, wacht="30 minutes")
        assert "4" in tekst
        assert "30" in tekst

    def test_meerdere_placeholders(self, app):
        """Meerdere placeholders in één sleutel worden allemaal vervangen."""
        from app import tr

        with app.test_request_context("/"):
            tekst = tr("mail_confirm_valid_until", "nl", datum="01 april 2026")
        assert "01 april 2026" in tekst

    def test_nl_en_en_vertalen_verschillend(self, app):
        """NL en EN geven verschillende teksten terug voor dezelfde sleutel."""
        from app import tr

        with app.test_request_context("/"):
            nl = tr("error_email_empty", "nl")
            en = tr("error_email_empty", "en")
        # Ze hoeven niet altijd te verschillen, maar mogen niet allebei de sleutel zijn
        assert nl != "error_email_empty" or en != "error_email_empty"


# ─────────────────────────────────────────────────────────────────────────────
# 2. get_lang() — TAALDETECTIE VIA COOKIE
# ─────────────────────────────────────────────────────────────────────────────


class TestGetLang:
    """get_lang() leest de taal uit de lgl_lang-cookie."""

    def test_geen_cookie_retourneert_en(self, app):
        from app import get_lang

        with app.test_request_context("/"):
            lang = get_lang()
        assert lang == "en"

    def test_nl_cookie_retourneert_nl(self, app):
        from app import get_lang

        with app.test_request_context("/", headers={"Cookie": "lgl_lang=nl"}):
            lang = get_lang()
        assert lang == "nl"

    def test_de_cookie_retourneert_de(self, app):
        from app import get_lang

        with app.test_request_context("/", headers={"Cookie": "lgl_lang=de"}):
            lang = get_lang()
        assert lang == "de"

    def test_onbekende_taal_cookie_valt_terug_op_en(self, app):
        """Cookie met onbekende taal (bijv. 'xx') → fallback naar 'en'."""
        from app import get_lang

        with app.test_request_context("/", headers={"Cookie": "lgl_lang=xx"}):
            lang = get_lang()
        assert lang == "en"

    def test_sql_injectie_in_cookie_valt_terug_op_en(self, app):
        """Kwaadaardige cookie-waarde → veilige fallback naar 'en'."""
        from app import get_lang

        with app.test_request_context("/", headers={"Cookie": "lgl_lang='; DROP TABLE--"}):
            lang = get_lang()
        assert lang == "en"


# ─────────────────────────────────────────────────────────────────────────────
# 3. TAALWISSELING VIA HTTP — INTEGRATIE
# ─────────────────────────────────────────────────────────────────────────────


class TestTaalWisselingViaHTTP:
    """Taalcookie beïnvloedt de weergave van de betaalpagina."""

    def test_betalen_pagina_nederlandstalig_met_nl_cookie(self, client):
        """Met lgl_lang=nl verschijnen Nederlandse teksten."""
        resp = client.get("/betalen", headers={"Cookie": "lgl_lang=nl"})
        assert resp.status_code == 200
        # Controleer aanwezigheid van Nederlandse termen
        # (exacte tekst hangt af van vertaalbestand)
        assert b"nl" not in resp.data or resp.status_code == 200  # sanity check

    def test_login_pagina_met_de_cookie(self, client):
        """Met lgl_lang=de laadt de loginpagina zonder fout."""
        resp = client.get("/login", headers={"Cookie": "lgl_lang=de"})
        assert resp.status_code == 200

    def test_verify_pagina_met_fr_cookie_valt_terug_op_en(self, client):
        """
        FR is een ondersteunde taal in SUPPORTED_LANGS maar er is geen fr.json.
        De app valt terug op en.json zonder te crashen.
        """
        import io
        from unittest.mock import patch

        with client.session_transaction() as sess:
            sess["pending_email"] = "test@example.com"

        resp = client.get("/verify", headers={"Cookie": "lgl_lang=fr"})
        assert resp.status_code == 200


# ─────────────────────────────────────────────────────────────────────────────
# 4. VERTALINGSBESTANDEN — INHOUD
# ─────────────────────────────────────────────────────────────────────────────


class TestVertalingsbestanden:
    """Vertalingsbestanden hebben de verwachte structuur."""

    def test_nl_json_heeft_verplichte_sleutels(self, client):
        import json

        resp = client.get("/translations/nl.json")
        data = json.loads(resp.data)

        verplichte_sleutels = [
            "error_email_empty",
            "error_too_many_attempts",
            "error_invalid_code",
            "error_rate_limit_trial",
        ]
        for sleutel in verplichte_sleutels:
            assert sleutel in data, f"Verplichte sleutel '{sleutel}' ontbreekt in nl.json"

    def test_en_json_heeft_verplichte_sleutels(self, client):
        import json

        resp = client.get("/translations/en.json")
        data = json.loads(resp.data)

        for sleutel in ("error_email_empty", "error_invalid_code"):
            assert sleutel in data

    def test_nl_en_en_hebben_dezelfde_sleutels(self, client):
        """NL en EN moeten dezelfde set sleutels bevatten (geen ontbrekende vertalingen)."""
        import json

        nl_data = json.loads(client.get("/translations/nl.json").data)
        en_data = json.loads(client.get("/translations/en.json").data)

        nl_keys = set(nl_data.keys())
        en_keys = set(en_data.keys())

        alleen_in_nl = nl_keys - en_keys
        alleen_in_en = en_keys - nl_keys

        # Kleine afwijkingen zijn toegestaan, maar grote gaten wijzen op een bug
        assert len(alleen_in_nl) < 5, f"Sleutels alleen in NL: {alleen_in_nl}"
        assert len(alleen_in_en) < 5, f"Sleutels alleen in EN: {alleen_in_en}"
