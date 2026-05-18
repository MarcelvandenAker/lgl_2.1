"""
LGL Admin Dashboard
===================
Beveiliging: vaste tokens in de URL
  - Marcel:     /admin/dashboard?token=<MARCEL_TOKEN>
  - Co-founder: /admin/dashboard?token=<COFOUNDER_TOKEN>

Genereer veilige tokens via:
  python3 -c "import secrets; print(secrets.token_urlsafe(32))"

Zet tokens in PythonAnywhere environment variables, NOOIT hardcoded.
  Web tab → Environment variables:
    DASHBOARD_TOKEN_MARCEL    = <jouw token>
    DASHBOARD_TOKEN_XERAH     = <haar token>

Tijdvensters:
  - live=True  (days <= 1) : query's op live tabellen (route_cache, route_requests, ...)
  - live=False (days >  1) : query's op analytics_dagelijks (historisch)
  - get_metrics() combineert altijd: vandaag/gisteren live + ouder historisch
"""

from flask import Blueprint, render_template, request, abort
from datetime import datetime, timedelta, date, timezone
from functools import wraps
from lgl_db import db_execute
from config import products
import os

dashboard_bp = Blueprint('dashboard', __name__)

# ── Tier bedragen ──────────────────────────────────────────────────────────────
TIER_BEDRAGEN = {tier: float(p['bedrag']) for tier, p in products.items()}
TIER_CENTEN   = {tier: int(round(float(p['bedrag']) * 100)) for tier, p in products.items()}

# ── Tokens ────────────────────────────────────────────────────────────────────
VALID_TOKENS = {
    os.environ.get('DASHBOARD_TOKEN_MARCEL', 'vervang-mij-marcel'): 'Marcel',
    os.environ.get('DASHBOARD_TOKEN_XERAH',  'vervang-mij-xerah'):  'Xerah',
}

# ── Token guard ───────────────────────────────────────────────────────────────
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.args.get('token', '')
        if token not in VALID_TOKENS:
            abort(403)
        kwargs['viewer'] = VALID_TOKENS[token]
        kwargs['token']  = token
        return f(*args, **kwargs)
    return decorated


# ══════════════════════════════════════════════════════════════════════════════
# LIVE metrics — rechtstreeks uit de operationele tabellen (max. 2 dagen terug)
# ══════════════════════════════════════════════════════════════════════════════

def get_live_metrics(days=1):
    """
    Query's op route_cache, route_requests, lglstat, payments, users.
    Gebruik alleen voor korte vensters (today / yesterday) omdat deze
    tabellen nachtelijks worden leeggemaakt.
    """
    start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if days > 1:
        start = start - timedelta(days=days - 1)
    m = {}

    # ── Routes per dag ────────────────────────────────────────────────────────
    rows = db_execute("""
        SELECT COUNT(*) as total, DATE(aangemaakt_op) as dag
        FROM route_cache
        WHERE aangemaakt_op >= %s
        GROUP BY DATE(aangemaakt_op)
        ORDER BY dag ASC
    """, (start,), fetchall=True) or []

    m['routes_total']   = sum(r['total'] for r in rows)
    m['routes_per_dag'] = [{'dag': str(r['dag']), 'count': r['total']} for r in rows]

    # ── Transport verdeling ───────────────────────────────────────────────────
    rij = db_execute("""
        SELECT
            SUM(transport_mode = 'pedestrian') AS wandelen,
            SUM(transport_mode = 'bicycle')    AS fietsen,
            AVG(target_duration_min)           AS gem_duur
        FROM route_cache WHERE aangemaakt_op >= %s
    """, (start,), fetchone=True) or {}
    m['routes_wandelen'] = int(rij.get('wandelen') or 0)
    m['routes_fietsen']  = int(rij.get('fietsen') or 0)
    m['gem_duur_min']    = round(float(rij.get('gem_duur') or 0), 1)

    # ── Top stad & thema ──────────────────────────────────────────────────────
    rij = db_execute("""
        SELECT city FROM route_cache
        WHERE aangemaakt_op >= %s AND city != ''
        GROUP BY city ORDER BY COUNT(*) DESC LIMIT 1
    """, (start,), fetchone=True)
    m['top_stad'] = rij['city'] if rij else '–'

    rij = db_execute("""
        SELECT theme FROM route_cache
        WHERE aangemaakt_op >= %s AND theme != ''
        GROUP BY theme ORDER BY COUNT(*) DESC LIMIT 1
    """, (start,), fetchone=True)
    m['top_thema'] = rij['theme'] if rij else '–'

    # ── Taalverdeling ─────────────────────────────────────────────────────────
    rij = db_execute("""
        SELECT
            SUM(lang = 'nl') AS nl,
            SUM(lang = 'en') AS en,
            SUM(lang = 'de') AS de
        FROM route_cache WHERE aangemaakt_op >= %s
    """, (start,), fetchone=True) or {}
    m['routes_nl'] = int(rij.get('nl') or 0)
    m['routes_en'] = int(rij.get('en') or 0)
    m['routes_de'] = int(rij.get('de') or 0)

    # ── Actieve gebruikers ────────────────────────────────────────────────────
    rij = db_execute("""
        SELECT COUNT(DISTINCT email_hash) as uniek
        FROM route_requests WHERE requested_at >= %s
    """, (start,), fetchone=True)
    m['actieve_gebruikers'] = rij['uniek'] if rij else 0

    # ── Nieuwe registraties ───────────────────────────────────────────────────
    rij = db_execute("""
        SELECT COUNT(*) as total FROM users WHERE aangemaakt_op >= %s
    """, (start,), fetchone=True)
    m['nieuwe_gebruikers'] = rij['total'] if rij else 0

    # ── Betalingen & omzet ────────────────────────────────────────────────────
    rows = db_execute("""
        SELECT plan, COUNT(*) as cnt
        FROM payments
        WHERE aangemaakt_op >= %s AND status = 'paid'
        GROUP BY plan ORDER BY plan ASC
    """, (start,), fetchall=True) or []

    betaling_rows = []
    for r in rows:
        bedrag = TIER_BEDRAGEN.get(r['plan'], 0.0)
        betaling_rows.append({
            'tier':  r['plan'],
            'cnt':   r['cnt'],
            'omzet': bedrag * r['cnt'],
        })
    m['betalingen']        = betaling_rows
    m['omzet_totaal']      = sum(r['omzet'] for r in betaling_rows)
    m['betalingen_aantal'] = sum(r['cnt'] for r in betaling_rows)

    tier_counts = {r['plan']: r['cnt'] for r in rows}
    m['tier1_verkopen'] = tier_counts.get('tier1', 0)
    m['tier2_verkopen'] = tier_counts.get('tier2', 0)
    m['tier3_verkopen'] = tier_counts.get('tier3', 0)
    m['tier4_verkopen'] = tier_counts.get('tier4', 0)

    # ── Mistral / lglstat ─────────────────────────────────────────────────────
    try:
        rij = db_execute("""
            SELECT
                COUNT(*) as totaal,
                SUM(t_end IS NULL) as fouten,
                SUM(total_tokens) as tokens,
                AVG(TIMESTAMPDIFF(SECOND,
                    CAST(CONCAT(date, ' ', t_start) AS DATETIME),
                    CAST(CONCAT(date, ' ', t_end)   AS DATETIME)
                )) as gem_sec
            FROM lglstat WHERE date >= %s
        """, (start.date(),), fetchone=True)
        m['fouten_totaal']       = int(rij['fouten'] or 0) if rij else 0
        m['mistral_tokens']      = int(rij['tokens'] or 0) if rij else 0
        m['gem_generatietijd']   = round(float(rij['gem_sec'] or 0), 1) if rij else 0
        m['mistral_calls']       = int(rij['totaal'] or 0) if rij else 0

        rows = db_execute("""
            SELECT country as error_type, COUNT(*) as cnt
            FROM lglstat
            WHERE date >= %s AND t_end IS NULL AND country != ''
            GROUP BY country ORDER BY cnt DESC LIMIT 8
        """, (start.date(),), fetchall=True) or []
        m['fouten'] = rows
    except Exception:
        m['fouten'] = []
        m['fouten_totaal'] = m['mistral_tokens'] = m['mistral_calls'] = 0
        m['gem_generatietijd'] = 0

    # ── HERE API schatting ────────────────────────────────────────────────────
    m['here_calls'] = m['routes_total'] * 3
    daggemiddelde = m['routes_total'] / max(days, 1)
    m['here_maand_schatting']    = int(daggemiddelde * 30 * 3)
    m['mistral_maand_schatting'] = int(daggemiddelde * 30 * 2)

    # ── Lifetime totalen ──────────────────────────────────────────────────────
    rij = db_execute(
        "SELECT COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls FROM lglstat",
        fetchone=True
    )
    m['mistral_tokens_lifetime'] = int(rij['tokens'] if rij else 0)
    m['here_calls_lifetime']     = int((rij['calls'] if rij else 0) * 3)
    m['routes_lifetime']         = int(rij['calls'] if rij else 0)

    # ── Gebruikersconversie ───────────────────────────────────────────────────
    rij = db_execute("SELECT COUNT(*) AS totaal FROM users", fetchone=True)
    m['accounts_totaal'] = int(rij['totaal'] if rij else 0)

    rij = db_execute(
        "SELECT COUNT(DISTINCT email_hash) AS betalend FROM payments WHERE status = 'paid'",
        fetchone=True
    )
    m['accounts_betalend'] = int(rij['betalend'] if rij else 0)
    m['conversie_pct'] = round(
        m['accounts_betalend'] / m['accounts_totaal'] * 100, 1
    ) if m['accounts_totaal'] > 0 else 0

    # —— Top IP-adressen login-aanvragen (beveiliging) ———————————————————————————————————————————————
    rows = db_execute("""
        SELECT
            ip_address,
            COUNT(*) AS aantal,
            MIN(requested_at) AS eerste,
            MAX(requested_at) AS laatste
        FROM login_code_requests
        WHERE ip_address IS NOT NULL
          AND requested_at >= %s
        GROUP BY ip_address
        ORDER BY aantal DESC
        LIMIT 10
    """, (start,), fetchall=True) or []
    m['top_ip_adressen'] = [
        {
            'ip':     r['ip_address'],
            'aantal': r['aantal'],
            'eerste': r['eerste'].strftime('%Y-%m-%d %H:%M:%S') if r['eerste'] else '',
            'laatste': r['laatste'].strftime('%Y-%m-%d %H:%M:%S') if r['laatste'] else '',
            'verdacht': r['aantal'] >= 5,
        }
        for r in rows
    ]

    m['bron'] = 'live'
    return m


# ══════════════════════════════════════════════════════════════════════════════
# HISTORISCHE metrics — uit analytics_dagelijks
# ══════════════════════════════════════════════════════════════════════════════

def get_historische_metrics(days=30):
    """
    Query's op analytics_dagelijks voor langere tijdvensters.
    Geeft dezelfde sleutels terug als get_live_metrics() zodat
    de template identiek blijft.
    """
    start_dag = date.today() - timedelta(days=days)
    m = {}

    # ── Totalen ───────────────────────────────────────────────────────────────
    rij = db_execute("""
        SELECT
            COALESCE(SUM(routes_gegenereerd), 0)    AS routes_total,
            COALESCE(SUM(unieke_users), 0)           AS actieve_gebruikers,
            COALESCE(SUM(nieuwe_registraties), 0)    AS nieuwe_gebruikers,
            COALESCE(SUM(routes_wandelen), 0)        AS routes_wandelen,
            COALESCE(SUM(routes_fietsen), 0)         AS routes_fietsen,
            COALESCE(AVG(gem_duur_min), 0)           AS gem_duur_min,
            COALESCE(SUM(routes_nl), 0)              AS routes_nl,
            COALESCE(SUM(routes_en), 0)              AS routes_en,
            COALESCE(SUM(routes_de), 0)              AS routes_de,
            COALESCE(SUM(betalingen_totaal), 0)      AS betalingen_aantal,
            COALESCE(SUM(omzet_cent), 0)             AS omzet_cent,
            COALESCE(SUM(tier1_verkopen), 0)         AS tier1_verkopen,
            COALESCE(SUM(tier2_verkopen), 0)         AS tier2_verkopen,
            COALESCE(SUM(tier3_verkopen), 0)         AS tier3_verkopen,
            COALESCE(SUM(tier4_verkopen), 0)         AS tier4_verkopen,
            COALESCE(SUM(mistral_calls), 0)          AS mistral_calls,
            COALESCE(SUM(mistral_fouten), 0)         AS fouten_totaal,
            COALESCE(SUM(mistral_tokens_totaal), 0)  AS mistral_tokens,
            COALESCE(AVG(gem_generatietijd_sec), 0)  AS gem_generatietijd
        FROM analytics_dagelijks
        WHERE dag >= %s
    """, (start_dag,), fetchone=True) or {}

    m['routes_total']        = int(rij.get('routes_total') or 0)
    m['actieve_gebruikers']  = int(rij.get('actieve_gebruikers') or 0)
    m['nieuwe_gebruikers']   = int(rij.get('nieuwe_gebruikers') or 0)
    m['routes_wandelen']     = int(rij.get('routes_wandelen') or 0)
    m['routes_fietsen']      = int(rij.get('routes_fietsen') or 0)
    m['gem_duur_min']        = round(float(rij.get('gem_duur_min') or 0), 1)
    m['routes_nl']           = int(rij.get('routes_nl') or 0)
    m['routes_en']           = int(rij.get('routes_en') or 0)
    m['routes_de']           = int(rij.get('routes_de') or 0)
    m['betalingen_aantal']   = int(rij.get('betalingen_aantal') or 0)
    m['omzet_totaal']        = int(rij.get('omzet_cent') or 0) / 100
    m['tier1_verkopen']      = int(rij.get('tier1_verkopen') or 0)
    m['tier2_verkopen']      = int(rij.get('tier2_verkopen') or 0)
    m['tier3_verkopen']      = int(rij.get('tier3_verkopen') or 0)
    m['tier4_verkopen']      = int(rij.get('tier4_verkopen') or 0)
    m['mistral_calls']       = int(rij.get('mistral_calls') or 0)
    m['fouten_totaal']       = int(rij.get('fouten_totaal') or 0)
    m['mistral_tokens']      = int(rij.get('mistral_tokens') or 0)
    m['gem_generatietijd']   = round(float(rij.get('gem_generatietijd') or 0), 1)

    # ── Betalingen per tier (voor tabel) ──────────────────────────────────────
    betaling_rows = []
    for tier in ['tier1', 'tier2', 'tier3', 'tier4']:
        cnt   = m[f'{tier}_verkopen']
        omzet = cnt * TIER_BEDRAGEN.get(tier, 0.0)
        if cnt > 0:
            betaling_rows.append({'tier': tier, 'cnt': cnt, 'omzet': omzet})
    m['betalingen'] = betaling_rows

    # ── Routes per dag (voor grafiek) ────────────────────────────────────────
    rows = db_execute("""
        SELECT dag, routes_gegenereerd as total
        FROM analytics_dagelijks
        WHERE dag >= %s
        ORDER BY dag ASC
    """, (start_dag,), fetchall=True) or []
    m['routes_per_dag'] = [{'dag': str(r['dag']), 'count': r['total']} for r in rows]

    # ── Groei per week (uniek voor historisch) ────────────────────────────────
    rows = db_execute("""
        SELECT
            YEARWEEK(dag, 1)            AS week,
            MIN(dag)                    AS week_start,
            SUM(routes_gegenereerd)     AS routes,
            SUM(unieke_users)           AS users,
            SUM(omzet_cent) / 100       AS omzet
        FROM analytics_dagelijks
        WHERE dag >= %s
        GROUP BY YEARWEEK(dag, 1)
        ORDER BY week ASC
    """, (start_dag,), fetchall=True) or []
    m['groei_per_week'] = [
        {
            'week_start': str(r['week_start']),
            'routes':     int(r['routes'] or 0),
            'users':      int(r['users'] or 0),
            'omzet':      float(r['omzet'] or 0),
        }
        for r in rows
    ]

    # ── Top steden (historisch totaal) ────────────────────────────────────────
    rows = db_execute("""
        SELECT top_stad, COUNT(*) as dagen
        FROM analytics_dagelijks
        WHERE dag >= %s AND top_stad != ''
        GROUP BY top_stad ORDER BY dagen DESC LIMIT 5
    """, (start_dag,), fetchall=True) or []
    m['top_steden'] = [{'stad': r['top_stad'], 'dagen': r['dagen']} for r in rows]

    # ── Top thema's (historisch totaal) ───────────────────────────────────────
    rows = db_execute("""
        SELECT top_thema, COUNT(*) as dagen
        FROM analytics_dagelijks
        WHERE dag >= %s AND top_thema != ''
        GROUP BY top_thema ORDER BY dagen DESC LIMIT 5
    """, (start_dag,), fetchall=True) or []
    m['top_themas'] = [{'thema': r['top_thema'], 'dagen': r['dagen']} for r in rows]

    # ── Foutrate % ────────────────────────────────────────────────────────────
    m['fout_percentage'] = (
        round(m['fouten_totaal'] / m['mistral_calls'] * 100, 1)
        if m['mistral_calls'] > 0 else 0
    )

    # ── HERE schatting ────────────────────────────────────────────────────────
    m['here_calls'] = m['routes_total'] * 3
    daggemiddelde = m['routes_total'] / max(days, 1)
    m['here_maand_schatting']    = int(daggemiddelde * 30 * 3)
    m['mistral_maand_schatting'] = int(daggemiddelde * 30 * 2)

    # ── Lifetime totalen ──────────────────────────────────────────────────────
    rij = db_execute(
        "SELECT COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls FROM lglstat",
        fetchone=True
    )
    m['mistral_tokens_lifetime'] = int(rij['tokens'] if rij else 0)
    m['here_calls_lifetime']     = int((rij['calls'] if rij else 0) * 3)
    m['routes_lifetime']         = int(rij['calls'] if rij else 0)

    # ── Gebruikersconversie ───────────────────────────────────────────────────
    rij = db_execute("SELECT COUNT(*) AS totaal FROM users", fetchone=True)
    m['accounts_totaal'] = int(rij['totaal'] if rij else 0)

    rij = db_execute(
        "SELECT COUNT(DISTINCT email_hash) AS betalend FROM payments WHERE status = 'paid'",
        fetchone=True
    )
    m['accounts_betalend'] = int(rij['betalend'] if rij else 0)
    m['conversie_pct'] = round(
        m['accounts_betalend'] / m['accounts_totaal'] * 100, 1
    ) if m['accounts_totaal'] > 0 else 0

    # Compatibiliteit met live-template velden
    m['fouten']         = []
    m['top_ip_adressen'] = []  # niet beschikbaar in historische data
    m['top_stad']  = m['top_steden'][0]['stad']  if m['top_steden']  else '–'
    m['top_thema'] = m['top_themas'][0]['thema'] if m['top_themas']  else '–'
    m['bron']      = 'historisch'

    return m



# ══════════════════════════════════════════════════════════════════════════════
# SECURITY metrics — altijd live, onafhankelijk van days-venster
# ══════════════════════════════════════════════════════════════════════════════

def get_security_metrics():
    """
    Beveiligingsdata voor het dashboard:
    - Login-volume per tijdvenster (5/15/60 min)
    - Top IPs vandaag (met blokkeringsstatus)
    - Actieve subnet-blokkeringen
    - Honeypot hits vandaag
    """
    s = {}

    # Volume per tijdvenster
    rij = db_execute("""
        SELECT
            SUM(requested_at >= NOW() - INTERVAL 5  MINUTE) AS last_5min,
            SUM(requested_at >= NOW() - INTERVAL 15 MINUTE) AS last_15min,
            SUM(requested_at >= NOW() - INTERVAL 60 MINUTE) AS last_60min
        FROM login_code_requests
    """, fetchone=True) or {}
    s['last_5min']  = int(rij.get('last_5min')  or 0)
    s['last_15min'] = int(rij.get('last_15min') or 0)
    s['last_60min'] = int(rij.get('last_60min') or 0)

    # Top IPs vandaag
    rows = db_execute("""
        SELECT
            ip_address,
            COUNT(*) AS aantal,
            MAX(requested_at) AS laatste
        FROM login_code_requests
        WHERE ip_address IS NOT NULL
          AND requested_at >= CURDATE()
        GROUP BY ip_address
        ORDER BY aantal DESC
        LIMIT 15
    """, fetchall=True) or []

    # Haal geblokkeerde subnets op voor kruischeck
    geblokkeerd_rows = db_execute(
        "SELECT subnet FROM blocked_subnets WHERE geblokkeerd_tot > NOW()",
        fetchall=True
    ) or []
    geblokkeerde_subnets = {r['subnet'] for r in geblokkeerd_rows}

    import ipaddress as _ip
    def in_blocked_subnet(ip_str):
        try:
            ip = _ip.ip_address(ip_str)
            subnet = str(_ip.ip_network(f"{ip_str}/24", strict=False))
            return subnet in geblokkeerde_subnets
        except ValueError:
            return False

    s['top_ips'] = [
        {
            'ip_address': r['ip_address'],
            'aantal':     r['aantal'],
            'laatste':    str(r['laatste'])[:16] if r['laatste'] else '',
            'geblokkeerd': in_blocked_subnet(r['ip_address']),
        }
        for r in rows
    ]

    # Actieve subnet-blokkeringen
    blocked = db_execute("""
        SELECT subnet, reden, geblokkeerd_tot
        FROM blocked_subnets
        WHERE geblokkeerd_tot > NOW()
        ORDER BY geblokkeerd_tot DESC
    """, fetchall=True) or []
    s['blocked_subnet_list'] = [
        {
            'subnet':         r['subnet'],
            'reden':          r['reden'] or '',
            'geblokkeerd_tot': str(r['geblokkeerd_tot'])[:16],
        }
        for r in blocked
    ]
    s['geblokkeerde_subnets'] = len(blocked)

    # Honeypot hits vandaag
    rij = db_execute("""
        SELECT COUNT(*) AS hits
        FROM blocked_subnets
        WHERE reden = 'honeypot'
          AND geblokkeerd_op >= CURDATE()
    """, fetchone=True) or {}
    s['honeypot_hits'] = int(rij.get('hits') or 0)

    return s

# ══════════════════════════════════════════════════════════════════════════════
# GECOMBINEERDE metrics — kiest automatisch live vs historisch
# ══════════════════════════════════════════════════════════════════════════════

def get_metrics(days=7):
    """
    Hoofdfunctie die de template aanroept.
    - days <= 2 : live tabellen (alles beschikbaar na cleanup)
    - days >  2 : analytics_dagelijks (historisch compleet)
    Security metrics worden altijd live opgehaald, onafhankelijk van het venster.
    """
    if days <= 2:
        m = get_live_metrics(days)
    else:
        m = get_historische_metrics(days)
    m['security'] = get_security_metrics()
    return m


# ── Routes ────────────────────────────────────────────────────────────────────

@dashboard_bp.route('/admin/dashboard')
@token_required
def dashboard(viewer, token):
    days    = int(request.args.get('days', 7))
    metrics = get_metrics(days)
    now     = datetime.now(timezone.utc).strftime('%d %b %Y, %H:%M UTC')
    return render_template(
        'admin_dashboard.html',
        metrics=metrics, days=days,
        viewer=viewer, token=token, now=now,
    )