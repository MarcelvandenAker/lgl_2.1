# app.py
import os
import json
import requests
import hashlib
import secrets
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, request, jsonify, render_template, redirect, url_for, make_response, session, abort
from cryptography.fernet import Fernet, InvalidToken
from route_app import generate_route
from lgl_db import db_execute, init_db, TIER_NAMEN
from config import products
from lgl_db import (create_login_code, verify_login_code,
                    check_code_rate_limit, check_ip_login_rate_limit, log_code_request,
                    check_and_log_code_request, check_and_log_verify,
                    check_route_rate_limit, log_route_request,
                    get_actief_plan,
                    insert_lglstat, update_lglstat,
                    sla_route_op, haal_route_op,
                    sla_opgeslagen_route,
                    haal_opgeslagen_routes_op,
                    haal_opgeslagen_route_op,
                    verwijder_opgeslagen_route,
                    is_subnet_geblokkeerd,
                    blokkeer_subnet_indien_nodig,
                    honeypot_subnet_blokkeer)
from mail import send_brevo_email
from datetime import datetime, timedelta, timezone, date
from zoneinfo import ZoneInfo

import re
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

load_dotenv()

app = Flask(__name__)
from lgl_dashboard import dashboard_bp
app.register_blueprint(dashboard_bp)

_FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY")
if not _FLASK_SECRET_KEY:
    raise RuntimeError("FLASK_SECRET_KEY niet ingesteld in .env")
app.secret_key = _FLASK_SECRET_KEY

HERE_API_KEY = os.environ.get("HERE_API_KEY")
if not HERE_API_KEY:
    raise RuntimeError("HERE_API_KEY niet ingesteld in .env")

MOLLIE_API_KEY = os.environ.get("MOLLIE_API_KEY")
if not MOLLIE_API_KEY:
    raise RuntimeError("MOLLIE_API_KEY niet ingesteld in .env")

FRC_SITEKEY = os.getenv("FRC_SITEKEY", "")
FRC_API_KEY  = os.getenv("FRC_API_KEY", "")

# True in production; set COOKIE_SECURE=0 in .env for local HTTP dev
_COOKIE_SECURE = os.getenv("COOKIE_SECURE", "1") not in ("0", "false", "no")

# -----------------------------------------------------
# Encryptie setup
# -----------------------------------------------------
FERNET_KEY = os.getenv("FERNET_KEY")
if not FERNET_KEY:
    raise RuntimeError("FERNET_KEY niet ingesteld in .env")
fernet = Fernet(FERNET_KEY.encode())

from friendly_captcha_client.client import FriendlyCaptchaClient
_frc_client = FriendlyCaptchaClient(
    api_key=FRC_API_KEY,
    sitekey=FRC_SITEKEY,
    strict=False,          # bij netwerk/API-fout: doorlaten (niet blokkeren)
    api_endpoint="eu",     # EU endpoint
)

# ── Abonnement definities ──────────────────────────────────────────
# VERSION
APP_VERSION = "1.0.0"

# ── Stress test bypass ──────────────────────────────────────────────
# Voeg hier je eigen email_hash toe om rate limiting te omzeilen tijdens tests.
# Leegmaken na gebruik: STRESS_TEST_BYPASS = set()
STRESS_TEST_BYPASS: set = set()

# ── IP blokkeerlijst ─────────────────────────────────────────────────
# Legacy exacte IP-blokkering — subnets worden nu dynamisch uit DB geladen
# via blocked_subnets tabel. Deze set kan leeg blijven.
BLOCKED_IPS: set = set()

EU_COUNTRIES = "AUT,BEL,HRV,CZE,DNK,FIN,FRA,DEU,GRC,HUN,IRL,ITA,LUX,NLD,NOR,POL,PRT,ROU,SVK,SVN,ESP,SWE,CHE,GBR"

# PLANNEN afgeleid uit centrale config — namen en prijzen alleen in config.py aanpassen
PLANNEN = {
    tier: {
        "bedrag":       p["bedrag"],
        "omschrijving": f"Let's Get Lost — {p['naam']}",
    }
    for tier, p in products.items()
}

# ── Ondersteunde talen ─────────────────────────────────────────────
SUPPORTED_LANGS = ['en', 'nl', 'de', 'fr', 'es', 'it']
DEFAULT_LANG     = 'en'

# ── Vertalingen cache ──────────────────────────────────────────────
_translations_cache: dict[str, dict] = {}
_translations_mtime: dict[str, float] = {}

def _load_translations(lang: str) -> dict:
    path = os.path.join(os.path.dirname(__file__), 'translations', f'{lang}.json')
    path_en = os.path.join(os.path.dirname(__file__), 'translations', 'en.json')

    actual_path = path if os.path.exists(path) else path_en

    try:
        mtime = os.path.getmtime(actual_path)
    except OSError:
        mtime = 0.0

    if lang not in _translations_cache or _translations_mtime.get(lang) != mtime:
        with open(actual_path, encoding='utf-8') as f:
            _translations_cache[lang] = json.load(f)
        _translations_mtime[lang] = mtime

    return _translations_cache[lang]

def get_lang() -> str:
    """Lees taal uit query parameter, cookie, fallback naar Engels."""
    lang = request.args.get('lang') or request.cookies.get('lgl_lang', DEFAULT_LANG)
    return lang if lang in SUPPORTED_LANGS else DEFAULT_LANG

def tr(key: str, lang: str = None, **kwargs) -> str:
    """Vertaal een sleutel naar de opgegeven taal."""
    if lang is None:
        lang = get_lang()
    translations = _load_translations(lang)
    text = translations.get(key, key)
    for k, v in kwargs.items():
        text = text.replace(f'{{{k}}}', str(v))
    return text

# ── Flask route voor vertalingen ───────────────────────────────────
@app.get("/translations/<lang>.json")
def serve_translation(lang):
    if lang not in SUPPORTED_LANGS:
        return "", 404
    path = os.path.join(os.path.dirname(__file__), 'translations', f'{lang}.json')
    try:
        with open(path, encoding='utf-8') as f:
            return app.response_class(
                response=json.dumps(json.load(f)),
                mimetype='application/json'
            )
    except FileNotFoundError:
        return "", 404

# -----------------------------------------------------
# Hulpfuncties
# -----------------------------------------------------
def hash_email(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()

def versleutel_email(email: str) -> str:
    return fernet.encrypt(email.strip().lower().encode()).decode()

def ontsleutel_email(versleuteld: str) -> str:
    return fernet.decrypt(versleuteld.encode()).decode()

# -----------------------------------------------------
# CSRF bescherming
# -----------------------------------------------------
def get_csrf_token() -> str:
    """Genereer of haal CSRF token op uit sessie."""
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_hex(32)
    return session['csrf_token']

def validate_csrf():
    """Valideer CSRF token uit formulier. Geeft 400 terug bij mismatch."""
    submitted = request.form.get('csrf_token', '')
    expected  = session.get('csrf_token', '')
    if not submitted or not expected or submitted != expected:
        app.logger.warning("CSRF validatie mislukt voor %s", request.path)
        abort(400)

# Maak csrf_token() beschikbaar in alle Jinja2 templates
app.jinja_env.globals['csrf_token'] = get_csrf_token

# -----------------------------------------------------
# Standaard JSON error response
# -----------------------------------------------------
def api_error(code: str, http_status: int = 400, **extra):
    """Consistente JSON error response: {"error": code, ...extra}"""
    return jsonify({"error": code, **extra}), http_status

def _logo_html() -> str:
    base_url = os.getenv("BASE_URL")
    return f'<div style="text-align:center;margin-bottom:24px;"><img src="{base_url}/static/icons/logo.png" alt="Let\'s Get Lost" width="140" style="display:block;margin:0 auto;"></div>'

# -----------------------------------------------------
# Decorator: betaald vereist
# Cached gebruikersdata op request object zodat context_processor
# geen tweede DB query hoeft te doen.
# -----------------------------------------------------
def betaald_vereist(f):
    @wraps(f)
    def gedecoreerde_functie(*args, **kwargs):
        ehash = request.cookies.get("lgl_user")

        def is_api():
            return request.is_json or request.path.startswith("/generate_route")

        if not ehash:
            if is_api():
                return api_error("niet_ingelogd", 401)
            return redirect(url_for("login"))

        rij = db_execute(
            "SELECT geldig_tot, plan FROM users WHERE email_hash = %s",
            (ehash,), fetchone=True
        )

        if not rij or not rij["geldig_tot"]:
            if is_api():
                return api_error("geen_abonnement", 402)
            return redirect(url_for("betaal_pagina"))

        # ── Timezone-correcte vergelijking ──
        geldig_tot = rij["geldig_tot"]
        if geldig_tot.tzinfo is None:
            geldig_tot = geldig_tot.replace(tzinfo=timezone.utc)
        if geldig_tot < datetime.now(timezone.utc):
            if is_api():
                return api_error("abonnement_verlopen", 402)
            return redirect(url_for("betaal_pagina"))

        request.plan       = rij["plan"] or "tier1"
        request._gebruiker = rij   # ← cache voor context_processor

        # Schrijf plan naar sessie zodat context_processor geen DB-query nodig heeft
        # op niet-beveiligde routes (/, /about, /betalen, …)
        session['_plan_geldig_tot'] = geldig_tot.isoformat()
        session['_plan_plan']       = request.plan

        return f(*args, **kwargs)

    return gedecoreerde_functie

# ── Context processor: gebruik gecachede data indien beschikbaar ───
@app.context_processor
def inject_plan():
    ehash = request.cookies.get("lgl_user")
    if not ehash:
        return {"actief_plan": None, "is_tier2": False, "is_tier3": False, "products": products}

    # 1. Request-level cache (gezet door betaald_vereist op dezelfde request)
    rij = getattr(request, '_gebruiker', None)

    # 2. Sessie-cache (gezet bij vorige beveiligde request — geen DB-query)
    if rij is None:
        cached_tot = session.get('_plan_geldig_tot')
        if cached_tot:
            try:
                gt = datetime.fromisoformat(cached_tot)
                if gt.tzinfo is None:
                    gt = gt.replace(tzinfo=timezone.utc)
                if gt > datetime.now(timezone.utc):
                    rij = {"geldig_tot": gt, "plan": session.get('_plan_plan', 'tier1')}
                else:
                    session.pop('_plan_geldig_tot', None)
                    session.pop('_plan_plan', None)
            except (ValueError, TypeError):
                session.pop('_plan_geldig_tot', None)
                session.pop('_plan_plan', None)

    # 3. Fallback: DB-query (alleen als sessie leeg/verlopen is)
    if rij is None:
        rij = db_execute(
            "SELECT geldig_tot, plan FROM users WHERE email_hash = %s",
            (ehash,), fetchone=True
        )
        # Vul session-cache zodat de volgende request stap 2 raakt en geen DB-query doet
        if rij and rij.get("geldig_tot"):
            _gt = rij["geldig_tot"]
            if _gt.tzinfo is None:
                _gt = _gt.replace(tzinfo=timezone.utc)
            if _gt > datetime.now(timezone.utc):
                session['_plan_geldig_tot'] = _gt.isoformat()
                session['_plan_plan']       = rij["plan"] or "tier1"

    if not rij or not rij["geldig_tot"]:
        return {"actief_plan": None, "is_tier2": False, "is_tier3": False, "products": products}

    nu = datetime.now(timezone.utc)
    geldig_tot = rij["geldig_tot"]
    if geldig_tot.tzinfo is None:
        geldig_tot = geldig_tot.replace(tzinfo=timezone.utc)

    if geldig_tot < nu:
        return {"actief_plan": None, "is_tier2": False, "is_tier3": False, "products": products}

    tier = rij["plan"] or "tier1"
    naam = TIER_NAMEN.get(tier, "Actief abonnement")
    plan = {"tier": tier, "naam": naam, "geldig_tot": geldig_tot}
    is_tier2 = tier in ("tier2", "tier3", "tier4")
    is_tier3 = tier in ("tier3", "tier4")

    return {"actief_plan": plan, "is_tier2": is_tier2, "is_tier3": is_tier3, "products": products}

@app.context_processor
def inject_frc():
    return {"frc_sitekey": FRC_SITEKEY}

# -----------------------------------------------------
# HTTPS enforcement (productie)
# -----------------------------------------------------
@app.before_request
def enforce_https():
    """Redirect HTTP → HTTPS in productie (achter reverse proxy)."""
    if _COOKIE_SECURE and request.headers.get("X-Forwarded-Proto", "https") == "http":
        return redirect(request.url.replace("http://", "https://", 1), code=301)

@app.before_request
def enforce_ip_blocklist():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")
    ip = ip.split(",")[0].strip()

    if ip in ("127.0.0.1", "::1"):  # ← localhost nooit blokkeren
        return

    if ip in BLOCKED_IPS:
        abort(403)

    if ip and is_subnet_geblokkeerd(ip):
        abort(403)

# -----------------------------------------------------
# Serve frontend
# -----------------------------------------------------
@app.get("/")
def serve_index():
    # actief_plan en is_tier2 worden geïnjecteerd door de inject_plan context processor —
    # geen aparte DB-query nodig hier.
    ehash = request.cookies.get("lgl_user")
    lang = get_lang()

    # Route limiet voor knoptekst
    route_gebruikt = None
    route_max = None
    if ehash:
        rij_plan = db_execute(
            "SELECT plan, geldig_tot FROM users WHERE email_hash = %s",
            (ehash,), fetchone=True
        )
        if rij_plan and rij_plan.get("geldig_tot"):
            gt = rij_plan["geldig_tot"]
            if gt.tzinfo is None:
                gt = gt.replace(tzinfo=timezone.utc)
            if gt > datetime.now(timezone.utc):
                tier = rij_plan["plan"] or "tier1"
                limiet = check_route_rate_limit(ehash, plan=tier)
                route_gebruikt = limiet["gebruikt"]
                route_max      = limiet["max"]

    resp = make_response(render_template("index.html",
        logged_in=bool(ehash),
        route_gebruikt=route_gebruikt,
        route_max=route_max,
    ))
    resp.set_cookie('lgl_lang', lang, max_age=365*24*3600, samesite='Lax')
    return resp

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        validate_csrf()

        # ── Friendly Captcha verificatie ──────────────────────────────────────
        lang = get_lang()
        frc_response = request.form.get('frc-captcha-response', '')
        frc_result = _frc_client.verify_captcha_response(frc_response)
        if not frc_result.should_accept:
            app.logger.warning("Friendly Captcha verificatie mislukt")
            return render_template('login.html', error=tr('error_captcha', lang))
        # ─────────────────────────────────────────────────────────────────────

        # ── Honeypot: verborgen veld dat mensen leeg laten, bots vullen in ───
        if request.form.get('_email_confirm', '') != '':
            ip = request.headers.get('X-Forwarded-For', request.remote_addr or '')
            ip = ip.split(',')[0].strip()
            if ip:
                honeypot_subnet_blokkeer(ip)
                app.logger.warning("Honeypot triggered door %s — subnet geblokkeerd", ip)
            return redirect(url_for('serve_index'))
        # ─────────────────────────────────────────────────────────────────────

        email = request.form.get('email', '').strip().lower()

        if not email or not _EMAIL_RE.match(email):
            return render_template('login.html', error=tr('error_email_invalid', lang))

        # ── IP ophalen ────────────────────────────────────────────────────────
        ip = request.headers.get('X-Forwarded-For', request.remote_addr or '')
        ip = ip.split(',')[0].strip()

        # ── Per-IP rate limit check ───────────────────────────────────────────
        if ip and not check_ip_login_rate_limit(ip):
            blokkeer_subnet_indien_nodig(ip)
            return render_template('login.html', error=tr('error_too_many_attempts', lang))
        # ─────────────────────────────────────────────────────────────────────

        ehash_login = hash_email(email)

        if not check_and_log_code_request(ehash_login, ip_address=ip):
            return render_template('login.html', error=tr('error_too_many_attempts', lang))

        if ip:
            geblokkeerd = blokkeer_subnet_indien_nodig(ip)
            if geblokkeerd:
                app.logger.warning("Subnet auto-geblokkeerd na drempel: %s", ip)
                return render_template('login.html', error=tr('error_too_many_attempts', lang))
        # ─────────────────────────────────────────────────────────────────────

        code = create_login_code(ehash_login)
        succes = stuur_koppelcode(email, code, lang)
        if not succes:
            app.logger.error("Mail verzenden mislukt (hash=%s)", ehash_login)

        session['pending_email'] = email
        return redirect(url_for('verify'))

    return render_template('login.html')


@app.route('/verify', methods=['GET', 'POST'])
def verify():
    email = session.get('pending_email')
    if not email:
        return redirect(url_for('login'))

    if request.method == 'POST':
        validate_csrf()
        lang = get_lang()

        ehash_login = hash_email(email)

        if not check_and_log_verify(ehash_login):  # ← was: check_verify_rate_limit + log_verify_attempt
            session.pop('pending_email', None)
            return render_template('login.html', error=tr('error_too_many_attempts', lang))

        code = request.form.get('code', '').strip()

        if verify_login_code(ehash_login, code):
            session.pop('pending_email', None)
            session.pop('_plan_geldig_tot', None)
            session.pop('_plan_plan', None)

            ehash = hash_email(email)
            ev    = versleutel_email(email)

            try:
                db_execute(
                    "INSERT IGNORE INTO users (email_hash, email_versleuteld) VALUES (%s, %s)",
                    (ehash, ev)
                )
            except Exception:
                app.logger.error("Fout bij INSERT gebruiker", exc_info=True)

            actief = db_execute(
                "SELECT geldig_tot FROM users WHERE email_hash = %s",
                (ehash,), fetchone=True
            )

            _geldig_tot = actief["geldig_tot"] if actief else None
            if _geldig_tot and _geldig_tot.tzinfo is None:
                _geldig_tot = _geldig_tot.replace(tzinfo=timezone.utc)
            heeft_actief = bool(
                actief and _geldig_tot and _geldig_tot > datetime.now(timezone.utc)
            )

            redirect_url = session.pop('redirect_after_login', None)
            if redirect_url and redirect_url.startswith("/"):
                target = redirect_url
            elif heeft_actief:
                target = url_for('serve_index')
            else:
                session['toon_melding'] = True
                target = url_for('betaal_pagina')

            resp = make_response(redirect(target))
            resp.set_cookie("lgl_user", ehash, max_age=30 * 24 * 3600,
                            httponly=True, samesite="Lax", secure=_COOKIE_SECURE)
            resp.set_cookie("lgl_known_user", "true", max_age=365 * 24 * 3600,
                            httponly=False, samesite="Lax", secure=True,
                            domain=".letsgetlost.fun")
            return resp

        else:
            return render_template('verify.html',
                                   email=email,
                                   error=tr('error_invalid_code', lang))

    return render_template('verify.html', email=email)


@app.post("/logout")
def logout():
    data = request.get_json(silent=True) or {}
    route_uuid = data.get("route_uuid")
    if route_uuid:
        db_execute("DELETE FROM route_cache WHERE uuid = %s", (route_uuid,))

    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie("lgl_user", httponly=True, samesite="Lax", secure=_COOKIE_SECURE)
    return resp

@app.route('/about')
def about():
    return render_template('about.html', version=APP_VERSION)

# -----------------------------------------------------
# Betaling: Mollie
# -----------------------------------------------------
@app.get("/betalen")
def betaal_pagina():
    toon_melding = session.pop('toon_melding', False)
    ehash        = request.cookies.get("lgl_user")

    abonnement_status = None
    gebruiker_naam    = None
    verlopen_op       = None
    plan_naam         = None
    actief_geldig_tot = None
    knoppen_disabled  = False

    if ehash:
        actief_plan = get_actief_plan(ehash)

        if actief_plan:
            abonnement_status = "actief"
            tier              = actief_plan["tier"]
            plan_naam         = actief_plan["naam"]
            actief_geldig_tot = actief_plan["geldig_tot"].strftime("%d %b %Y %H:%M")

            if tier == "tier1":
                limiet = check_route_rate_limit(ehash, plan="tier1")
                knoppen_disabled = not limiet["allowed"]
            else:
                knoppen_disabled = True
        else:
            rij = db_execute(
                "SELECT geldig_tot, email_versleuteld FROM users WHERE email_hash = %s",
                (ehash,), fetchone=True
            )
            if rij and rij.get("geldig_tot"):
                abonnement_status = "verlopen"
                geldig_tot = rij["geldig_tot"]
                if geldig_tot.tzinfo is None:
                    geldig_tot = geldig_tot.replace(tzinfo=timezone.utc)
                verlopen_op = geldig_tot.strftime("%d %b %Y")
                try:
                    email = ontsleutel_email(rij["email_versleuteld"])
                    gebruiker_naam = email.split("@")[0]
                except Exception:
                    app.logger.warning("Kan email niet ontsleutelen voor statusbanner (hash=%s)", ehash)

    return render_template(
        "betalen.html",
        toon_melding=toon_melding,
        abonnement_status=abonnement_status,
        gebruiker_naam=gebruiker_naam,
        verlopen_op=verlopen_op,
        plan_naam=plan_naam,
        actief_geldig_tot=actief_geldig_tot,
        knoppen_disabled=knoppen_disabled,
    )

@app.post("/betalen/start")
def betalen_start():
    validate_csrf()
    ehash = request.cookies.get("lgl_user")
    if not ehash:
        session['redirect_after_login'] = '/betalen'
        return redirect(url_for("login"))

    # NIEUW
    rij = db_execute(
        "SELECT geldig_tot, plan FROM users WHERE email_hash = %s",
        (ehash,), fetchone=True
    )
    if rij and rij.get("geldig_tot"):
        geldig_tot = rij["geldig_tot"]
        if geldig_tot.tzinfo is None:
            geldig_tot = geldig_tot.replace(tzinfo=timezone.utc)
        if geldig_tot > datetime.now(timezone.utc):
            tier = rij.get("plan") or "tier1"
            # Tier1 met opgebruikte routes: aankoop toestaan
            if tier == "tier1":
                limiet = check_route_rate_limit(ehash, plan="tier1")
                if limiet["allowed"]:
                    return render_template("betalen.html",
                                           fout="Je hebt al een actief abonnement.",
                                           toon_melding=False)
            else:
                return render_template("betalen.html",
                                       fout="Je hebt al een actief abonnement.",
                                       toon_melding=False)

    plan = request.form.get("plan", "tier1")
    if plan not in PLANNEN:
        plan = "tier1"

    p = PLANNEN[plan]
    mollie_key = MOLLIE_API_KEY
    base_url   = os.getenv("BASE_URL", "https://www.letsgetlost.fun")

    try:
        resp = requests.post(
            "https://api.mollie.com/v2/payments",
            headers={"Authorization": f"Bearer {mollie_key}"},
            json={
                "amount":      {"currency": "EUR", "value": p["bedrag"]},
                "description": p["omschrijving"],
                "redirectUrl": f"{base_url}/betalen/bedankt",
                "webhookUrl":  f"{base_url}/betalen/webhook",
                "metadata":    {"email_hash": ehash, "plan": plan},
            },
            timeout=10
        )
        resp.raise_for_status()
        data = resp.json()

        db_execute(
            "INSERT INTO payments (mollie_id, email_hash, plan) VALUES (%s, %s, %s)",
            (data["id"], ehash, plan)
        )
        session['betaald_plan'] = plan

        return redirect(data["_links"]["checkout"]["href"])

    except Exception:
        app.logger.error("Mollie betaling fout", exc_info=True)
        lang = get_lang()
        return render_template("betalen.html", fout=tr('error_payment_failed', lang))

# ── Koppelcode versturen ───────────────────────────────────────────
def stuur_koppelcode(email: str, code: str, lang: str = 'en') -> bool:
    subject = tr('mail_login_subject', lang)
    html    = render_template('email_login.html',
                intro=tr('mail_login_intro', lang),
                code=code,
                valid=tr('mail_login_valid', lang),
                ignore=tr('mail_login_ignore', lang))
    plain   = f"{tr('mail_login_intro', lang)}: {code}\n\n{tr('mail_login_valid', lang)}"
    return send_brevo_email(email, subject, html, plain)

@app.post("/betalen/webhook")
def betalen_webhook():
    mollie_id  = request.form.get("id")
    mollie_key = MOLLIE_API_KEY

    if not mollie_id:
        return "", 400

    try:
        resp = requests.get(
            f"https://api.mollie.com/v2/payments/{mollie_id}",
            headers={"Authorization": f"Bearer {mollie_key}"},
            timeout=10
        )
        resp.raise_for_status()
        betaling = resp.json()
        status   = betaling["status"]
        ehash    = betaling.get("metadata", {}).get("email_hash")
        plan     = betaling.get("metadata", {}).get("plan", "tier1")

        if plan not in PLANNEN:
            plan = "tier1"

        db_execute(
            "UPDATE payments SET status = %s WHERE mollie_id = %s",
            (status, mollie_id)
        )

        if status == "paid" and ehash:
            duur_uur   = products[plan]["duur_uur"]
            geldig_tot = (datetime.now(timezone.utc) + timedelta(hours=duur_uur)).strftime("%Y-%m-%d %H:%M:%S")

            db_execute(
                """UPDATE users
                   SET geldig_tot = %s, plan = %s, herinnering_verstuurd = 0
                   WHERE email_hash = %s""",
                (geldig_tot, plan, ehash)
            )
            db_execute(
                "DELETE FROM route_requests WHERE email_hash = %s",
                (ehash,)
            )

            gebruiker = db_execute(
                "SELECT email_versleuteld FROM users WHERE email_hash = %s",
                (ehash,), fetchone=True
            )
            if gebruiker:
                try:
                    email = ontsleutel_email(gebruiker["email_versleuteld"])
                except InvalidToken:
                    app.logger.error("Kan email niet ontsleutelen voor hash %s", ehash)
                    email = None
                if email:
                    _stuur_bevestiging(email, geldig_tot, plan)

    except Exception:
        app.logger.error("Webhook fout", exc_info=True)
        return "", 500

    return "", 200

@app.get("/betalen/bedankt")
def betalen_bedankt():
    ehash = request.cookies.get("lgl_user")
    plan  = session.pop('betaald_plan', 'tier1')

    if ehash:
        rij = db_execute(
            """SELECT b.plan FROM payments b
               JOIN users g ON b.email_hash = g.email_hash
               WHERE b.email_hash = %s AND b.status = 'paid'
               ORDER BY b.aangemaakt_op DESC LIMIT 1""",
            (ehash,), fetchone=True
        )
        if rij and rij.get("plan") in PLANNEN:
            plan = rij["plan"]

    # Sessie-cache invalideren zodat inject_plan de verse tier uit DB leest
    session.pop('_plan_geldig_tot', None)
    session.pop('_plan_plan', None)

    p = PLANNEN[plan]
    plan_naam = products[plan]['naam']
    return render_template("bedankt.html", plan=plan, plannen=p, plan_naam=plan_naam)

def _stuur_bevestiging(email: str, geldig_tot: str, plan: str = "tier1"):
    try:
        lang = get_lang()
    except Exception:
        lang = DEFAULT_LANG

    dt_utc = datetime.strptime(geldig_tot, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    dt_nl  = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
    datum  = dt_nl.strftime("%d %B %Y %H:%M")
    geldig_tekst = tr('mail_confirm_valid_until', lang, datum=datum)
    base_url = os.getenv("BASE_URL", "https://www.letsgetlost.fun")

    if plan == "tier1":
        intro = tr('mail_confirm_trial_intro', lang)
    elif plan == "tier2":
        intro = tr('mail_confirm_day_intro', lang)
    elif plan == "tier3":
        intro = tr('mail_confirm_week_intro', lang)
    else:
        intro = tr('mail_confirm_adventurer_intro', lang)

    inhoud = render_template('email_bevestiging.html',
                logo=_logo_html(),
                intro=intro,
                geldig_tekst=geldig_tekst,
                enjoy=tr('mail_confirm_enjoy', lang),
                base_url=base_url,
                cta=tr('mail_confirm_cta', lang))
    send_brevo_email(email, tr('mail_confirm_subject', lang), inhoud)

# -----------------------------------------------------
# Herinneringsmail
# -----------------------------------------------------
def stuur_herinneringen():
    rijen = db_execute(
        """SELECT email_hash, email_versleuteld, geldig_tot
           FROM users
           WHERE geldig_tot BETWEEN NOW() AND DATE_ADD(NOW(), INTERVAL 30 DAY)
           AND herinnering_verstuurd = 0""",
        fetchall=True
    )
    base_url = os.getenv("BASE_URL", "https://www.letsgetlost.fun")
    verstuurd = 0
    lang = DEFAULT_LANG

    for rij in (rijen or []):
        try:
            try:
                email = ontsleutel_email(rij["email_versleuteld"])
            except InvalidToken:
                app.logger.error("Kan email niet ontsleutelen voor hash %s", rij['email_hash'])
                continue
            datum  = rij["geldig_tot"].strftime("%d %B %Y")
            inhoud = render_template('email_herinnering.html',
                        logo=_logo_html(),
                        tekst=tr('mail_reminder_text', lang, datum=datum),
                        cta_tekst=tr('mail_reminder_cta_text', lang),
                        betalen_url=f"{base_url}/betalen",
                        cta=tr('mail_reminder_cta', lang))
            send_brevo_email(email, tr('mail_reminder_subject', lang), inhoud)
            db_execute(
                "UPDATE users SET herinnering_verstuurd = 1 WHERE email_hash = %s",
                (rij["email_hash"],)
            )
            verstuurd += 1
        except Exception:
            app.logger.error("Herinnering fout voor %s", rij['email_hash'], exc_info=True)

    return verstuurd

@app.get("/intern/herinneringen")
def stuur_herinneringen_route():
    sleutel = request.headers.get("X-Intern-Sleutel")
    if sleutel != os.getenv("INTERN_SLEUTEL"):
        return "", 403
    return jsonify({"verstuurd": stuur_herinneringen()})

# -----------------------------------------------------
# Reverse geocode
# -----------------------------------------------------
@app.get("/api/reverse-geocode")
def reverse_geocode():
    if not request.cookies.get("lgl_user"):
        return api_error("niet_ingelogd", 401)

    lat = request.args.get("lat")
    lng = request.args.get("lng")

    if not lat or not lng:
        return api_error("missing_params", 400)

    try:
        lat = float(lat)
        lng = float(lng)
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return api_error("invalid_coords", 400)
    except ValueError:
        return api_error("invalid_coords", 400)

    try:
        resp = requests.get(
            "https://revgeocode.search.hereapi.com/v1/revgeocode",
            params={"at": f"{lat},{lng}", "lang": "en", "apiKey": HERE_API_KEY},
            timeout=8,
        )
        resp.raise_for_status()
        return jsonify(resp.json())
    except requests.exceptions.RequestException:
        return api_error("upstream_error", 502)

@app.get("/api/autosuggest")
def autosuggest():
    if not request.cookies.get("lgl_user"):
        return api_error("niet_ingelogd", 401)

    q = request.args.get("q", "").strip()
    if len(q) < 3:
        return jsonify({"items": []})
    if len(q) > 200:
        return api_error("query_too_long", 400)

    try:
        resp = requests.get(
            "https://autosuggest.search.hereapi.com/v1/autosuggest",
            params={
                "q": q,
                "in": "bbox:-25,34,45,72",  # bounding box Europa
                "limit": 5,
                "lang": "en",
                "apiKey": HERE_API_KEY,
            },
            timeout=6,
        )
        resp.raise_for_status()
        data  = resp.json()
        items = [
            i for i in data.get("items", [])
            if i.get("position")
        ]
        return jsonify({"items": items})
    except requests.exceptions.RequestException:
        return api_error("upstream_error", 502)

# -----------------------------------------------------
# Route opslaan & ophalen
# -----------------------------------------------------
@app.post("/route/opslaan")
@betaald_vereist
def route_opslaan():
    """
    Sla de huidige route op — Tier 3 en Tier 4 only.
    Max 5 routes per gebruiker; oudste wordt automatisch overschreven.
    Response bevat 'replaced': True als een oudste route vervangen is.
    """
    if request.plan not in ("tier3", "tier4"):
        return api_error("tier3_required", 403)

    data = request.json or {}
    if not data:
        return api_error("empty_payload", 400)

    route_uuid = data.get("route_uuid", "")
    stad       = data.get("city", data.get("stad", ""))
    thema      = data.get("theme", data.get("thema", ""))

    ehash  = request.cookies.get("lgl_user")
    result = sla_opgeslagen_route(ehash, route_uuid, stad, thema, data)

    return jsonify(result)


@app.get("/route/opgeslagen")
@betaald_vereist
def routes_opgeslagen_lijst():
    """Geeft lijst van opgeslagen routes terug voor 'Mijn routes' nav — Tier 3 en Tier 4."""
    if request.plan not in ("tier3", "tier4"):
        return api_error("tier3_required", 403)

    ehash  = request.cookies.get("lgl_user")
    routes = haal_opgeslagen_routes_op(ehash)
    return jsonify({"routes": routes})


@app.get("/route/opgeslagen/<int:route_id>")
@betaald_vereist
def route_opgeslagen_ophalen(route_id):
    """Haal één volledige opgeslagen route op — Tier 3 en Tier 4."""
    if request.plan not in ("tier3", "tier4"):
        return api_error("tier3_required", 403)

    ehash      = request.cookies.get("lgl_user")
    route_data = haal_opgeslagen_route_op(ehash, route_id)

    if not route_data:
        return api_error("geen_route", 404)

    return jsonify(route_data)


@app.delete("/route/opgeslagen/<int:route_id>")
@betaald_vereist
def route_opgeslagen_verwijderen(route_id):
    """Verwijder een opgeslagen route — Tier 3 en Tier 4, ownership-check ingebouwd."""
    if request.plan not in ("tier3", "tier4"):
        return api_error("tier3_required", 403)

    ehash   = request.cookies.get("lgl_user")
    deleted = verwijder_opgeslagen_route(ehash, route_id)

    if not deleted:
        return api_error("niet_gevonden", 404)

    return jsonify({"status": "ok"})

@app.route('/route/<uuid>/kaart')
@betaald_vereist
def route_kaart(uuid):
    route = haal_route_op(uuid)
    if not route:
        return "Route niet gevonden", 404
    return render_template('kaart.html',
        route_data=route['route_data'],
        lang=request.cookies.get('lgl_lang', 'nl')
    )

@app.get("/api/here-token")
@betaald_vereist  # ← alleen voor ingelogde betalende gebruikers
def here_token():
    """Geeft HERE API key terug — alleen voor geauthenticeerde gebruikers."""
    return jsonify({"key": os.environ.get('HERE_API_KEY')})

@app.get("/route/<route_uuid>")
def route_via_uuid(route_uuid):
    route = haal_route_op(route_uuid)
    if not route:
        return api_error("niet_gevonden", 404)

    data = route["route_data"]
    data["route_uuid"]          = route["uuid"]
    data["city"]                = route["city"]
    data["country"]             = route["country"]
    data["postal_code"]         = route.get("postal_code", "")
    data["theme"]               = route["theme"]
    data["transport_mode"]      = route["transport_mode"]
    data["end_strategy"]        = route["end_strategy"]
    data["target_duration_min"] = route["target_duration_min"]
    data["start_location"]      = route["start_location"]
    data["start_label"]         = route.get("start_label", route["start_location"])

    return jsonify(data)

# -----------------------------------------------------
# Generate route
def haal_stad_op(start_label: str) -> str:
    """Haal stadsnaam op via HERE Geocode als fallback voor lege city."""
    try:
        resp = requests.get(
            "https://geocode.search.hereapi.com/v1/geocode",
            params={"q": start_label, "apiKey": HERE_API_KEY, "lang": "en"},
            timeout=5,
        )
        resp.raise_for_status()
        items = resp.json().get("items", [])
        if items:
            addr = items[0].get("address", {})
            return addr.get("city") or addr.get("district") or addr.get("county") or ""
    except Exception:
        pass
    return ""

# -----------------------------------------------------
@app.post("/generate_route")
@betaald_vereist
def generate_route_api():
    ehash = request.cookies.get("lgl_user")
    lang  = get_lang()

    # plan is al bepaald door @betaald_vereist decorator — geen extra DB-query nodig
    plan = request.plan
    limiet = check_route_rate_limit(ehash, plan=plan)
    if not limiet["allowed"] and ehash not in STRESS_TEST_BYPASS:
        wacht = limiet["wacht_minuten"]

        if lang == "nl":
            wacht_tekst = f"{wacht} minuut" if wacht == 1 else f"{wacht} minuten"
        elif lang == "de":
            wacht_tekst = f"{wacht} Minute" if wacht == 1 else f"{wacht} Minuten"
        else:
            wacht_tekst = f"{wacht} minute" if wacht == 1 else f"{wacht} minutes"

        if plan == "tier1":
            message = tr('error_rate_limit_trial', lang)
        else:
            message = tr('error_rate_limit_hour', lang, max=products[plan]["routes_per_uur"], wacht=wacht_tekst)
        return jsonify({
            "error": "rate_limit",
            "plan": plan,
            "message": message
        }), 429

    log_route_request(ehash)

    try:
        data = request.json or {}

        if not data.get("city") and data.get("start_label"):
            data["city"] = haal_stad_op(data["start_label"])

        new_stat_id = insert_lglstat(
            date.today(),
            data.get("country", ""),
            data.get("city", ""),
            datetime.now().time(),
            APP_VERSION
        )

        required = [
            "creative_request", "theme",
            "transport_mode", "target_duration_min",
            "start_location", "end_strategy"
        ]
        missing = [r for r in required if r not in data]
        if missing:
            return api_error("missing_required_fields", 400, missing=missing)

        try:
            result = generate_route(
                country=data["country"],
                city=data["city"],
                creative_request=data["creative_request"],
                theme=data["theme"],
                transport_mode=data["transport_mode"],
                target_duration_min=int(data["target_duration_min"]),
                start_location=data["start_location"],
                end_strategy=data["end_strategy"],
                lang=data.get("lang", "en")
            )
        except RuntimeError as e:
            return api_error("geen_pois", 422, message=str(e))
        except Exception:
            app.logger.error("Route generation error", exc_info=True)
            return api_error("route_generation_failed", 500)

        if new_stat_id:
            update_lglstat(
                new_stat_id,
                datetime.now().time(),
                result.get("prompt_tokens", 0),
                result.get("completion_tokens", 0),
                result.get("total_tokens", 0)
            )

        route_uuid = sla_route_op(
            country=data.get("country", ""),
            city=data.get("city", ""),
            postal_code=data.get("postal_code", ""),
            start_location=data["start_location"],
            start_label=data.get("start_label", ""),
            theme=data["theme"],
            transport_mode=data["transport_mode"],
            target_duration_min=int(data["target_duration_min"]),
            end_strategy=data["end_strategy"],
            lang=data.get("lang", "en"),
            route_result=result
        )

        response = {
            "route_uuid":          route_uuid,
            "country":             data.get("country", ""),
            "city":                data.get("city", ""),
            "postal_code":         data.get("postal_code", ""),
            "start_label":         data.get("start_label", data["start_location"]),
            "theme":               data["theme"],
            "transport_mode":      data["transport_mode"],
            "end_strategy":        data["end_strategy"],
            "target_duration_min": int(data["target_duration_min"]),
            "start_location":      data["start_location"],
            "pois":                result["pois"],
            "total_distance_km":   result["total_distance_km"],
            "total_duration_min":  result["total_duration_min"],
            "deelroutes":          result["deelroutes"],
            "end_label":           result["end_label"],
            "beschrijving":          result.get("beschrijving", ""),
            "duration_warning_type": result.get("duration_warning_type"),
        }

        return jsonify(response)

    except Exception:
        app.logger.error("Unhandled server error in generate_route_api", exc_info=True)
        return api_error("server_error", 500)



@app.get("/api/route-limiet")
def api_route_limiet():
    ehash = request.cookies.get("lgl_user")
    if not ehash:
        return jsonify({"gebruikt": None, "max": None, "timestamps": [], "window_seconds": 3600})
    rij_plan = db_execute(
        "SELECT plan, geldig_tot FROM users WHERE email_hash = %s",
        (ehash,), fetchone=True
    )
    if not rij_plan or not rij_plan.get("geldig_tot"):
        return jsonify({"gebruikt": None, "max": None, "timestamps": [], "window_seconds": 3600})
    gt = rij_plan["geldig_tot"]
    if gt.tzinfo is None:
        gt = gt.replace(tzinfo=timezone.utc)
    if gt <= datetime.now(timezone.utc):
        return jsonify({"gebruikt": None, "max": None, "timestamps": [], "window_seconds": 3600})
    tier = rij_plan["plan"] or "tier1"
    limiet = check_route_rate_limit(ehash, plan=tier)
    return jsonify({
        "gebruikt": limiet["gebruikt"],
        "max":      limiet["max"],
        "timestamps": limiet.get("timestamps", []),
        "window_seconds": limiet.get("window_seconds", 3600)
    })

@app.get("/favicon.ico")
def favicon():
    return app.send_static_file("icons/lgl_icon-192.png")

@app.get("/sw.js")
def serve_sw():
    response = make_response(
        app.send_static_file("sw.js")
    )
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/offline")
def serve_offline():
    return render_template("offline.html")

# -----------------------------------------------------
# Run server
# -----------------------------------------------------
if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "0") == "1", host="0.0.0.0", port=5000)