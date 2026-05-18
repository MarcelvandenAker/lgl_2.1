"""
test_subscriptions.py — Unit tests voor abonnementslogica in lgl_db.py.

Test de functies rechtstreeks (niet via Flask-routes) om de kernlogica
geïsoleerd te valideren. lgl_db.db_execute wordt gemockt zodat er geen
echte databaseverbinding nodig is.

Dekt:
- check_route_rate_limit voor tier1 en tier2/3/4
- get_actief_plan — actief, verlopen, tier1-limiet
- TIER_NAMEN en ROUTES_PER_UUR constanten
- create_login_code / verify_login_code logica
- check_code_rate_limit / check_verify_rate_limit
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

import lgl_db


# ── Hulpfuncties ──────────────────────────────────────────────────────────────

def future_dt(days: float = 7.0) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


def past_dt(minutes: int = 60) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


# ─────────────────────────────────────────────────────────────────────────────
# 1. CONSTANTEN
# ─────────────────────────────────────────────────────────────────────────────


class TestConstanten:
    """Module-level constanten zijn correct gedefinieerd."""

    def test_routes_per_uur_is_4(self):
        assert lgl_db.ROUTES_PER_UUR == 4

    def test_tier_namen_bevat_vier_tiers(self):
        assert set(lgl_db.TIER_NAMEN.keys()) == {"tier1", "tier2", "tier3", "tier4"}

    def test_tier_namen_zijn_strings(self):
        for tier, naam in lgl_db.TIER_NAMEN.items():
            assert isinstance(naam, str) and len(naam) > 0, f"Lege naam voor {tier}"

    def test_tier1_heet_try_it_out(self):
        assert "Try it out" in lgl_db.TIER_NAMEN["tier1"]

    def test_tier4_heet_adventurer(self):
        assert "Adventurer" in lgl_db.TIER_NAMEN["tier4"]


# ─────────────────────────────────────────────────────────────────────────────
# 2. check_route_rate_limit — TIER1
# ─────────────────────────────────────────────────────────────────────────────


class TestRateLimitTier1:
    """Tier1: max 2 routes per uur."""

    def test_nul_requests_is_allowed(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 0, "oudste": None}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier1")
        assert result["allowed"] is True
        assert result["wacht_minuten"] == 0

    def test_een_request_is_allowed(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 1, "oudste": past_dt(10)}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier1")
        assert result["allowed"] is True

    def test_twee_requests_is_geblokkeerd(self):
        """Bij 2 requests is de limiet bereikt voor tier1."""
        oudste = past_dt(30)  # 30 minuten geleden
        with patch("lgl_db.db_execute", return_value={"aantal": 2, "oudste": oudste}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier1")
        assert result["allowed"] is False
        assert result["wacht_minuten"] > 0

    def test_wachttijd_is_maximaal_60_minuten(self):
        """Wachttijd kan nooit meer dan 60 minuten zijn."""
        oudste = past_dt(1)  # net 1 minuut geleden
        with patch("lgl_db.db_execute", return_value={"aantal": 2, "oudste": oudste}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier1")
        assert result["wacht_minuten"] <= 60


# ─────────────────────────────────────────────────────────────────────────────
# 3. check_route_rate_limit — TIER2/3/4
# ─────────────────────────────────────────────────────────────────────────────


class TestRateLimitTier2:
    """Tier2/3/4: max 4 routes per uur."""

    def test_nul_requests_allowed(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 0, "oudste": None}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier2")
        assert result["allowed"] is True

    def test_drie_requests_allowed(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 3, "oudste": past_dt(20)}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier2")
        assert result["allowed"] is True

    def test_vier_requests_geblokkeerd(self):
        oudste = past_dt(45)
        with patch("lgl_db.db_execute", return_value={"aantal": 4, "oudste": oudste}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier2")
        assert result["allowed"] is False
        assert result["wacht_minuten"] > 0

    def test_tier3_gedraagt_zich_als_tier2(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 4, "oudste": past_dt(10)}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier3")
        assert result["allowed"] is False

    def test_tier4_gedraagt_zich_als_tier2(self):
        with patch("lgl_db.db_execute", return_value={"aantal": 4, "oudste": past_dt(10)}):
            result = lgl_db.check_route_rate_limit("hash123", plan="tier4")
        assert result["allowed"] is False


# ─────────────────────────────────────────────────────────────────────────────
# 4. get_actief_plan
# ─────────────────────────────────────────────────────────────────────────────


class TestGetActiefPlan:
    """get_actief_plan retourneert het juiste plan of None."""

    def test_geen_gebruiker_retourneert_none(self):
        with patch("lgl_db.db_execute", return_value=None):
            result = lgl_db.get_actief_plan("onbekend_hash")
        assert result is None

    def test_verlopen_abonnement_retourneert_none(self):
        verlopen = past_dt(60)
        with patch("lgl_db.db_execute", return_value={"geldig_tot": verlopen, "plan": "tier2"}):
            result = lgl_db.get_actief_plan("hash123")
        assert result is None

    def test_actief_tier2_abonnement(self):
        geldig_tot = future_dt(7)
        with patch("lgl_db.db_execute", return_value={"geldig_tot": geldig_tot, "plan": "tier2"}):
            result = lgl_db.get_actief_plan("hash123")
        assert result is not None
        assert result["tier"] == "tier2"
        assert result["naam"] == lgl_db.TIER_NAMEN["tier2"]

    def test_actief_tier3_abonnement(self):
        geldig_tot = future_dt(5)
        with patch("lgl_db.db_execute", return_value={"geldig_tot": geldig_tot, "plan": "tier3"}):
            result = lgl_db.get_actief_plan("hash123")
        assert result is not None
        assert result["tier"] == "tier3"

    def test_tier1_met_routes_beschikbaar(self):
        """Tier1 met minder dan 2 requests is actief."""
        geldig_tot = future_dt(1 / 24)
        with patch(
            "lgl_db.db_execute",
            side_effect=[
                {"geldig_tot": geldig_tot, "plan": "tier1"},  # abonnement ophalen
                {"aantal": 1, "oudste": past_dt(10)},         # rate limit check
            ],
        ):
            result = lgl_db.get_actief_plan("hash123")
        assert result is not None
        assert result["tier"] == "tier1"

    def test_tier1_rate_limit_bereikt_retourneert_none(self):
        """Tier1 met 2+ requests in het uur: abonnement geldt als inactief."""
        geldig_tot = future_dt(1 / 24)
        with patch(
            "lgl_db.db_execute",
            side_effect=[
                {"geldig_tot": geldig_tot, "plan": "tier1"},  # abonnement ophalen
                {"aantal": 2, "oudste": past_dt(30)},          # rate limit bereikt
            ],
        ):
            result = lgl_db.get_actief_plan("hash123")
        assert result is None

    def test_geldig_tot_zonder_timezone_wordt_correct_vergeleken(self):
        """datetime zonder tzinfo wordt als UTC behandeld."""
        # DB geeft soms naive datetime terug
        naive_geldig_tot = datetime.utcnow() + timedelta(days=3)
        assert naive_geldig_tot.tzinfo is None  # geen tzinfo

        with patch("lgl_db.db_execute", return_value={"geldig_tot": naive_geldig_tot, "plan": "tier2"}):
            result = lgl_db.get_actief_plan("hash123")
        assert result is not None


# ─────────────────────────────────────────────────────────────────────────────
# 5. create_login_code / verify_login_code
# ─────────────────────────────────────────────────────────────────────────────


class TestLoginCodes:
    """Login-code aanmaken en verifiëren."""

    def test_create_login_code_retourneert_6_cijfers(self):
        with patch("lgl_db.db_execute"):
            code = lgl_db.create_login_code("test@example.com")
        assert code.isdigit()
        assert len(code) == 6

    def test_create_login_code_is_uniek_bij_herhaling(self):
        """Twee opeenvolgende aanroepen geven (met grote kans) verschillende codes."""
        codes = set()
        with patch("lgl_db.db_execute"):
            for _ in range(10):
                codes.add(lgl_db.create_login_code("test@example.com"))
        # Met 10 aanroepen mogen er niet allemaal dezelfde zijn
        assert len(codes) > 1

    def test_verify_geldige_code_retourneert_true(self):
        with patch("lgl_db.db_execute", return_value={"code": "123456"}):
            result = lgl_db.verify_login_code("test@example.com", "123456")
        assert result is True

    def test_verify_ongeldige_code_retourneert_false(self):
        """Geen rij gevonden (code fout of verlopen) → False."""
        with patch("lgl_db.db_execute", return_value=None):
            result = lgl_db.verify_login_code("test@example.com", "000000")
        assert result is False

    def test_verify_roept_delete_aan_na_succes(self):
        """Na succesvolle verificatie wordt de code verwijderd."""
        calls = []

        def fake_db(sql, params=(), fetchone=False, fetchall=False):
            calls.append(sql.strip().upper())
            if fetchone:
                return {"code": "123456"}
            return None

        with patch("lgl_db.db_execute", side_effect=fake_db):
            lgl_db.verify_login_code("test@example.com", "123456")

        assert any("DELETE" in s for s in calls)


# ─────────────────────────────────────────────────────────────────────────────
# 6. check_code_rate_limit / check_verify_rate_limit
# ─────────────────────────────────────────────────────────────────────────────


class TestCodeRateLimits:
    """Rate limiting functies voor code-aanvragen en verificatiepogingen."""

    def test_code_request_onder_limiet_is_allowed(self):
        with patch("lgl_db.db_execute", return_value={"count": 2}):
            result = lgl_db.check_code_rate_limit("test@example.com")
        assert result is True  # 2 < 3 (max_requests)

    def test_code_request_op_limiet_is_geblokkeerd(self):
        with patch("lgl_db.db_execute", return_value={"count": 3}):
            result = lgl_db.check_code_rate_limit("test@example.com")
        assert result is False  # 3 >= 3

    def test_verify_pogingen_onder_limiet(self):
        with patch("lgl_db.db_execute", return_value={"count": 4}):
            result = lgl_db.check_verify_rate_limit("test@example.com")
        assert result is True  # 4 < 5

    def test_verify_pogingen_op_limiet_geblokkeerd(self):
        with patch("lgl_db.db_execute", return_value={"count": 5}):
            result = lgl_db.check_verify_rate_limit("test@example.com")
        assert result is False  # 5 >= 5
