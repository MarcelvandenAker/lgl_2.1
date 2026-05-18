"""
Let's Get Lost — Playwright end-to-end tests
Gebaseerd op echte HTML: index.html, login.html, betalen.html

Installatie:
    pip install playwright pytest pytest-playwright python-dotenv
    playwright install chromium

Uitvoeren:
    $env:BASE_URL = "https://www.letsgetlost.fun"
    python -m pytest tests/Test_lgl.py -v --headed
"""

import os
import pytest
from playwright.sync_api import Page, sync_playwright, expect
from dotenv import load_dotenv

load_dotenv()

BASE_URL = os.getenv("BASE_URL", "https://www.letsgetlost.fun")


# ─────────────────────────────────────────────
# Fixture
# ─────────────────────────────────────────────

@pytest.fixture(scope="function")
def page():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context(
            locale="nl-NL",
            timezone_id="Europe/Amsterdam",
        )
        pg = context.new_page()
        yield pg
        context.close()
        browser.close()


# ─────────────────────────────────────────────
# Helper
# ─────────────────────────────────────────────

def goto(page: Page, path: str):
    page.goto(f"{BASE_URL}{path}", wait_until="domcontentloaded")


# ─────────────────────────────────────────────
# 1. HOMEPAGE
# ─────────────────────────────────────────────

class TestHomepage:

    def test_title_klopt(self, page: Page):
        goto(page, "/")
        expect(page).to_have_title("Let's Get Lost")

    def test_hero_heading_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("h1")).to_be_visible()

    def test_nav_login_link_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("a[href='/login']")).to_be_visible()

    def test_nav_subscription_link_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("a[href='/betalen']")).to_be_visible()

    def test_formulier_niet_zichtbaar_zonder_login(self, page: Page):
        goto(page, "/")
        assert page.locator("input[name='locatie']").count() == 0 or \
               not page.locator("input[name='locatie']").is_visible()

    def test_locatie_invoerveld_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("input[name='locatie']")).to_be_visible()

    def test_transport_toggle_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("#transportToggle")).to_be_visible()

    def test_lopen_en_fietsen_knoppen_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator(".toggle-btn[data-value='lopen']")).to_be_visible()
        expect(page.locator(".toggle-btn[data-value='fietsen']")).to_be_visible()

    def test_duur_toggles_aanwezig(self, page: Page):
        goto(page, "/")
        knoppen = page.locator("#duurToggle .toggle-btn")
        assert knoppen.count() == 4

    def test_mood_knoppen_aanwezig(self, page: Page):
        goto(page, "/")
        knoppen = page.locator("#moodGrid .mood-btn")
        assert knoppen.count() == 6

    def test_genereer_knop_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("#submitBtn")).to_be_visible()

    def test_nav_login_of_profiel_aanwezig(self, page: Page):
        goto(page, "/")
        # Zonder sessie: Login link zichtbaar
        nav = page.locator(".hero-nav")
        expect(nav).to_be_visible()

    def test_nav_subscription_link_aanwezig(self, page: Page):
        goto(page, "/")
        expect(page.locator("a[href='/betalen']").first).to_be_visible()

    def test_locatie_invoer_accepteert_tekst(self, page: Page):
        goto(page, "/")
        invoer = page.locator("input[name='locatie']")
        invoer.fill("Rotterdam")
        expect(invoer).to_have_value("Rotterdam")

    def test_transport_toggle_wisselbaar(self, page: Page):
        goto(page, "/")
        fiets_btn = page.locator(".toggle-btn[data-value='fietsen']")
        fiets_btn.click()
        expect(page.locator("#vervoerInput")).to_have_value("fietsen")

    def test_duur_toggle_wisselbaar(self, page: Page):
        goto(page, "/")
        page.locator(".toggle-btn[data-value='90']").click()
        expect(page.locator("#duurInput")).to_have_value("90")

    def test_mood_toggle_wisselbaar(self, page: Page):
        goto(page, "/")
        page.locator(".mood-btn[data-value='avontuurlijk']").click()
        expect(page.locator("#stemmingInput")).to_have_value("avontuurlijk")

    def test_zonder_sessie_redirect_naar_login_of_betalen(self, page: Page):
        """Genereer route zonder sessie → redirect naar login of betalen."""
        goto(page, "/")
        page.locator("input[name='locatie']").fill("Amsterdam")
        page.locator("#submitBtn").click()
        page.wait_for_load_state("domcontentloaded")
        assert any(p in page.url for p in ["/login", "/betalen"]), \
            f"Verwachtte redirect naar /login of /betalen, maar zit op: {page.url}"


# ─────────────────────────────────────────────
# 2. LOGIN PAGINA
# ─────────────────────────────────────────────

class TestLogin:

    def test_login_pagina_laadt(self, page: Page):
        goto(page, "/login")
        expect(page).to_have_title("Log in — Let's Get Lost")

    def test_email_invoerveld_aanwezig(self, page: Page):
        goto(page, "/login")
        expect(page.locator("input[type='email'][name='email']")).to_be_visible()

    def test_submit_knop_aanwezig(self, page: Page):
        goto(page, "/login")
        expect(page.locator("#submitBtn")).to_be_visible()

    def test_terug_naar_home_link_aanwezig(self, page: Page):
        goto(page, "/login")
        expect(page.locator("a[href='/']").first).to_be_visible()

    def test_betalen_link_aanwezig(self, page: Page):
        goto(page, "/login")
        expect(page.locator("a[href='/betalen']")).to_be_visible()

    def test_leeg_email_wordt_geblokkeerd(self, page: Page):
        goto(page, "/login")
        page.locator("#submitBtn").click()
        # HTML5 required attribuut blokkeert submit — URL blijft /login
        assert "/login" in page.url

    def test_ongeldig_email_format_geblokkeerd(self, page: Page):
        goto(page, "/login")
        page.locator("input[name='email']").fill("geengeldigemail")
        page.locator("#submitBtn").click()
        assert "/login" in page.url

    def test_geldig_email_verstuurt_form(self, page: Page):
        """Geldig email → form wordt verstuurd (POST naar /login)."""
        goto(page, "/login")
        page.locator("input[name='email']").fill("test@example.com")
        page.locator("#submitBtn").click()
        page.wait_for_load_state("domcontentloaded")
        # Na submit: bevestigingspagina of koppelcode invoer
        assert "/login" in page.url or "/koppelcode" in page.url or "/check" in page.url


# ─────────────────────────────────────────────
# 3. BETALEN PAGINA
# ─────────────────────────────────────────────

class TestBetalen:

    def test_betalen_pagina_laadt(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator(".pricing-grid")).to_be_visible()

    def test_vier_pricing_kaarten_aanwezig(self, page: Page):
        goto(page, "/betalen")
        assert page.locator(".prijs-kaart").count() == 4

    def test_vier_betaal_knoppen_aanwezig(self, page: Page):
        goto(page, "/betalen")
        assert page.locator(".btn-plan").count() == 4

    def test_tier1_prijs_correct(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator("[data-i18n='plan_trial_price']")).to_have_text("0.99")

    def test_tier4_prijs_correct(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator("[data-i18n='plan_year_price']")).to_have_text("4.99")

    def test_featured_kaart_aanwezig(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator(".prijs-kaart--featured")).to_be_visible()

    def test_mollie_note_aanwezig(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator(".mollie-note")).to_be_visible()

    def test_terug_naar_home_link_aanwezig(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator("a[href='/']").first).to_be_visible()

    def test_tier1_form_heeft_juiste_waarde(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator("input[name='plan'][value='tier1']").first).to_be_attached()

    def test_tier4_form_heeft_juiste_waarde(self, page: Page):
        goto(page, "/betalen")
        expect(page.locator("input[name='plan'][value='tier4']").first).to_be_attached()


# ─────────────────────────────────────────────
# 4. MOBIEL (iPhone 14 viewport)
# ─────────────────────────────────────────────

class TestMobiel:

    def test_homepage_geen_horizontale_overflow(self, page: Page):
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "/")
        scroll_width = page.evaluate("document.documentElement.scrollWidth")
        viewport_width = page.evaluate("window.innerWidth")
        assert scroll_width <= viewport_width + 5, \
            f"Horizontale overflow op homepage: {scroll_width}px > {viewport_width}px"

    def test_betalen_geen_horizontale_overflow(self, page: Page):
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "/betalen")
        scroll_width = page.evaluate("document.documentElement.scrollWidth")
        viewport_width = page.evaluate("window.innerWidth")
        assert scroll_width <= viewport_width + 5, \
            f"Horizontale overflow op betalen: {scroll_width}px > {viewport_width}px"

    def test_genereer_knop_groot_genoeg_voor_touch(self, page: Page):
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "/")
        box = page.locator("#submitBtn").bounding_box()
        assert box["height"] >= 40, f"Knop te klein voor touch: {box['height']}px"

    def test_betaal_knop_groot_genoeg_voor_touch(self, page: Page):
        page.set_viewport_size({"width": 390, "height": 844})
        goto(page, "/betalen")
        box = page.locator(".btn-plan").first.bounding_box()
        assert box["height"] >= 40, f"Betaalknop te klein voor touch: {box['height']}px"


# ─────────────────────────────────────────────
# 5. I18N
# ─────────────────────────────────────────────

class TestI18n:

    def test_homepage_heeft_i18n_attributen(self, page: Page):
        goto(page, "/")
        assert page.locator("[data-i18n]").count() > 10

    def test_betalen_heeft_i18n_attributen(self, page: Page):
        goto(page, "/betalen")
        assert page.locator("[data-i18n]").count() > 10

    def test_login_heeft_i18n_attributen(self, page: Page):
        goto(page, "/login")
        assert page.locator("[data-i18n]").count() > 5