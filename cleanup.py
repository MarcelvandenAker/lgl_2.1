"""
cleanup.py — LGL nachtelijke opschoning
=======================================
Volgorde is belangrijk:
  1. sla_analytics_op()      ← eerst dagdata wegschrijven
  2. verwijder tijdelijke tabellen

Draaien via PythonAnywhere scheduled task (bijv. 03:00 EU tijd).
"""

from dotenv import load_dotenv
load_dotenv()

from datetime import date, timedelta, timezone, datetime
from lgl_db import db_execute, get_db
from config import products

# Tier bedragen in centen (vermijd float-afrondingsfouten)
TIER_CENTEN = {tier: int(round(float(p['bedrag']) * 100)) for tier, p in products.items()}


# ── 1. Analytics wegschrijven vóór cleanup ────────────────────────────────────

def sla_analytics_op(gisteren: date):
    """
    Schrijft een dagsamenvatting weg naar analytics_dagelijks.
    Wordt aangeroepen VÓÓR het leegmaken van de tabellen.
    ON DUPLICATE KEY UPDATE zodat het script veilig herstart kan worden.
    """

    conn = get_db()
    try:
        with conn.cursor() as cur:

            # ── Gebruik: routes, transport, duur, taal ────────────────────────
            cur.execute("""
                SELECT
                    COUNT(*) AS routes_gegenereerd,
                    SUM(transport_mode = 'pedestrian')  AS routes_wandelen,
                    SUM(transport_mode = 'bicycle')     AS routes_fietsen,
                    AVG(target_duration_min)            AS gem_duur_min,
                    SUM(lang = 'nl')                    AS routes_nl,
                    SUM(lang = 'en')                    AS routes_en,
                    SUM(lang = 'de')                    AS routes_de
                FROM route_cache
                WHERE DATE(aangemaakt_op) = %s
            """, (gisteren,))
            rc = cur.fetchone() or {}

            # ── Populairste stad ──────────────────────────────────────────────
            cur.execute("""
                SELECT city FROM route_cache
                WHERE DATE(aangemaakt_op) = %s AND city != ''
                GROUP BY city ORDER BY COUNT(*) DESC LIMIT 1
            """, (gisteren,))
            row = cur.fetchone()
            top_stad = row['city'] if row else ''

            # ── Populairste thema ─────────────────────────────────────────────
            cur.execute("""
                SELECT theme FROM route_cache
                WHERE DATE(aangemaakt_op) = %s AND theme != ''
                GROUP BY theme ORDER BY COUNT(*) DESC LIMIT 1
            """, (gisteren,))
            row = cur.fetchone()
            top_thema = row['theme'] if row else ''

            # ── Populairste land ──────────────────────────────────────────────
            cur.execute("""
                SELECT country FROM route_cache
                WHERE DATE(aangemaakt_op) = %s AND country != ''
                GROUP BY country ORDER BY COUNT(*) DESC LIMIT 1
            """, (gisteren,))
            row = cur.fetchone()
            top_land = row['country'] if row else ''

            # ── Unieke gebruikers via route_requests ──────────────────────────
            cur.execute("""
                SELECT COUNT(DISTINCT email_hash) AS uniek
                FROM route_requests
                WHERE DATE(requested_at) = %s
            """, (gisteren,))
            rr = cur.fetchone() or {}

            # ── Login pogingen ────────────────────────────────────────────────
            cur.execute("""
                SELECT COUNT(*) AS pogingen
                FROM login_code_requests
                WHERE DATE(requested_at) = %s
            """, (gisteren,))
            lp = cur.fetchone() or {}

            # ── Nieuwe registraties ───────────────────────────────────────────
            cur.execute("""
                SELECT COUNT(*) AS nieuw
                FROM users
                WHERE DATE(aangemaakt_op) = %s
            """, (gisteren,))
            nu = cur.fetchone() or {}

            # ── Betalingen & omzet ────────────────────────────────────────────
            cur.execute("""
                SELECT plan, COUNT(*) AS cnt
                FROM payments
                WHERE DATE(aangemaakt_op) = %s AND status = 'paid'
                GROUP BY plan
            """, (gisteren,))
            betalingen = {r['plan']: r['cnt'] for r in cur.fetchall()}

            betalingen_totaal = sum(betalingen.values())
            omzet_cent = sum(
                cnt * TIER_CENTEN.get(tier, 0)
                for tier, cnt in betalingen.items()
            )

            # ── Mistral via lglstat ───────────────────────────────────────────
            cur.execute("""
                SELECT
                    COUNT(*)                                        AS mistral_calls,
                    SUM(t_end IS NULL)                             AS mistral_fouten,
                    COALESCE(SUM(total_tokens), 0)                 AS tokens_totaal,
                    AVG(TIMESTAMPDIFF(SECOND,
                        CAST(CONCAT(DATE(date), ' ', t_start) AS DATETIME),
                        CAST(CONCAT(DATE(date), ' ', t_end)   AS DATETIME)
                    ))                                             AS gem_sec
                FROM lglstat
                WHERE date = %s AND t_end IS NOT NULL
            """, (gisteren,))
            ls = cur.fetchone() or {}

            # ── Wegschrijven ──────────────────────────────────────────────────
            cur.execute("""
                INSERT INTO analytics_dagelijks (
                    dag,
                    routes_gegenereerd, unieke_users, nieuwe_registraties, login_pogingen,
                    routes_wandelen, routes_fietsen, gem_duur_min,
                    routes_nl, routes_en, routes_de,
                    top_stad, top_thema, top_land,
                    betalingen_totaal, omzet_cent,
                    tier1_verkopen, tier2_verkopen, tier3_verkopen, tier4_verkopen,
                    mistral_calls, mistral_fouten, mistral_tokens_totaal, gem_generatietijd_sec
                ) VALUES (
                    %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s
                )
                ON DUPLICATE KEY UPDATE
                    routes_gegenereerd    = VALUES(routes_gegenereerd),
                    unieke_users          = VALUES(unieke_users),
                    nieuwe_registraties   = VALUES(nieuwe_registraties),
                    login_pogingen        = VALUES(login_pogingen),
                    routes_wandelen       = VALUES(routes_wandelen),
                    routes_fietsen        = VALUES(routes_fietsen),
                    gem_duur_min          = VALUES(gem_duur_min),
                    routes_nl             = VALUES(routes_nl),
                    routes_en             = VALUES(routes_en),
                    routes_de             = VALUES(routes_de),
                    top_stad              = VALUES(top_stad),
                    top_thema             = VALUES(top_thema),
                    top_land              = VALUES(top_land),
                    betalingen_totaal     = VALUES(betalingen_totaal),
                    omzet_cent            = VALUES(omzet_cent),
                    tier1_verkopen        = VALUES(tier1_verkopen),
                    tier2_verkopen        = VALUES(tier2_verkopen),
                    tier3_verkopen        = VALUES(tier3_verkopen),
                    tier4_verkopen        = VALUES(tier4_verkopen),
                    mistral_calls         = VALUES(mistral_calls),
                    mistral_fouten        = VALUES(mistral_fouten),
                    mistral_tokens_totaal = VALUES(mistral_tokens_totaal),
                    gem_generatietijd_sec = VALUES(gem_generatietijd_sec)
            """, (
                gisteren,
                int(rc.get('routes_gegenereerd') or 0),
                int(rr.get('uniek') or 0),
                int(nu.get('nieuw') or 0),
                int(lp.get('pogingen') or 0),
                int(rc.get('routes_wandelen') or 0),
                int(rc.get('routes_fietsen') or 0),
                float(rc.get('gem_duur_min') or 0),
                int(rc.get('routes_nl') or 0),
                int(rc.get('routes_en') or 0),
                int(rc.get('routes_de') or 0),
                top_stad, top_thema, top_land,
                betalingen_totaal, omzet_cent,
                betalingen.get('tier1', 0),
                betalingen.get('tier2', 0),
                betalingen.get('tier3', 0),
                betalingen.get('tier4', 0),
                int(ls.get('mistral_calls') or 0),
                int(ls.get('mistral_fouten') or 0),
                int(ls.get('tokens_totaal') or 0),
                float(ls.get('gem_sec') or 0),
            ))
            conn.commit()

    finally:
        conn.close()


# ── 2. Cleanup (ongewijzigd, volgorde bewaard) ────────────────────────────────

def run_cleanup():
    # Verlopen logincodes (ouder dan 15 min)
    db_execute("DELETE FROM login_codes WHERE expires_at < NOW()")

    # Rate limit logs
    db_execute("DELETE FROM login_code_requests WHERE requested_at < DATE_SUB(NOW(), INTERVAL 30 DAY)")

    # Route requests (ouder dan 1 dag)
    db_execute("""
        DELETE FROM route_requests WHERE id IN (
            SELECT id FROM (
                SELECT id FROM route_requests
                WHERE requested_at < DATE_SUB(NOW(), INTERVAL 1 DAY)
            ) tmp
        )
    """)

    # Route cache (ouder dan 1 dag)
    db_execute("DELETE FROM route_cache WHERE aangemaakt_op < NOW() - INTERVAL 1 DAY")

    db_execute("DELETE FROM blocked_subnets WHERE geblokkeerd_tot < NOW()")


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    gisteren = date.today() - timedelta(days=1)
    print(f"📊 Analytics wegschrijven voor {gisteren}...")
    sla_analytics_op(gisteren)
    print("✅ Analytics klaar.")

    print("🧹 Cleanup starten...")
    run_cleanup()
    print("✅ Cleanup klaar.")