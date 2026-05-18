from dotenv import load_dotenv
load_dotenv()

import os
import csv
import io
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from lgl_db import db_execute
from mail import send_brevo_email_met_bijlage

from config import products

# ── Constanten ────────────────────────────────────────────────────────────────

HERE_KOSTEN_PER_CALL    = float(os.getenv("HERE_KOSTEN_PER_CALL",    "0.00089"))
HERE_CALLS_PER_ROUTE    = int(os.getenv("HERE_CALLS_PER_ROUTE",      "12"))      # gemiddelde
MISTRAL_INPUT_PER_1M    = float(os.getenv("MISTRAL_INPUT_PER_1M",    "0.10"))    # € per 1M tokens
MISTRAL_OUTPUT_PER_1M   = float(os.getenv("MISTRAL_OUTPUT_PER_1M",   "0.30"))    # € per 1M tokens

# Kommagescheiden lijst van ontvangers, bijv: "marcel@dnb.nl,info@letsgetlost.fun"
_rapport_emails_raw = os.getenv("RAPPORT_EMAIL", os.getenv("MAIL_FROM", ""))
RAPPORT_EMAILS      = [e.strip() for e in _rapport_emails_raw.split(",") if e.strip()]

TIER_PRIJZEN = {tier: float(p["bedrag"]) for tier, p in products.items()}
TIER_NAMEN   = {tier: p["naam"] for tier, p in products.items()}

nu_nl = datetime.now(ZoneInfo("Europe/Amsterdam")).strftime("%d-%m-%Y %H:%M")

print(f"📊 LGL Rapport — {nu_nl}")

# ══════════════════════════════════════════════════════════════════════════════
# 1. GEBRUIK & GROEI
# ══════════════════════════════════════════════════════════════════════════════

print("\n── Gebruik & Groei ──")

# Routes per dag
routes_per_dag = db_execute("""
    SELECT DATE(aangemaakt_op) AS dag,
           COUNT(*)            AS aantal
    FROM route_cache
    GROUP BY dag
    ORDER BY dag DESC
""", fetchall=True) or []

# Populairste steden
top_steden = db_execute("""
    SELECT city,
           country,
           COUNT(*) AS aantal
    FROM route_cache
    WHERE city != ''
    GROUP BY city, country
    ORDER BY aantal DESC
    LIMIT 20
""", fetchall=True) or []

# Populairste thema's
top_themas = db_execute("""
    SELECT theme,
           COUNT(*) AS aantal
    FROM route_cache
    GROUP BY theme
    ORDER BY aantal DESC
""", fetchall=True) or []

# Transportmodi
transport_verdeling = db_execute("""
    SELECT transport_mode,
           COUNT(*) AS aantal,
           ROUND(AVG(target_duration_min), 0) AS gem_duur_min
    FROM route_cache
    GROUP BY transport_mode
    ORDER BY aantal DESC
""", fetchall=True) or []

# Taalverdeling
taal_verdeling = db_execute("""
    SELECT lang,
           COUNT(*) AS aantal
    FROM route_cache
    GROUP BY lang
    ORDER BY aantal DESC
""", fetchall=True) or []

print(f"  Routes per dag: {len(routes_per_dag)} dagen met data")
print(f"  Steden: {len(top_steden)} unieke steden")

# ══════════════════════════════════════════════════════════════════════════════
# 2. FINANCIEEL
# ══════════════════════════════════════════════════════════════════════════════

print("\n── Financieel ──")

# Betalingen per tier
betalingen_per_tier = db_execute("""
    SELECT plan,
           COUNT(*)                                        AS aantal,
           COUNT(CASE WHEN status = 'paid' THEN 1 END)    AS betaald,
           COUNT(CASE WHEN status = 'open' THEN 1 END)    AS open,
           COUNT(CASE WHEN status = 'canceled' THEN 1 END) AS geannuleerd,
           COUNT(CASE WHEN status = 'failed' THEN 1 END)  AS mislukt
    FROM payments
    GROUP BY plan
    ORDER BY plan
""", fetchall=True) or []

# Omzet per tier (alleen paid)
omzet_per_tier = db_execute("""
    SELECT plan,
           COUNT(*) AS aantal_paid
    FROM payments
    WHERE status = 'paid'
    GROUP BY plan
    ORDER BY plan
""", fetchall=True) or []

# Betalingen per maand
betalingen_per_maand = db_execute("""
    SELECT DATE_FORMAT(aangemaakt_op, '%%Y-%%m') AS maand,
           COUNT(CASE WHEN status = 'paid' THEN 1 END) AS betaald,
           plan
    FROM payments
    WHERE status = 'paid'
    GROUP BY maand, plan
    ORDER BY maand DESC, plan
""", fetchall=True) or []

# Gebruikers totaal vs met abonnement ooit gehad
gebruikers_totaal = db_execute("""
    SELECT COUNT(*) AS totaal FROM users
""", fetchone=True) or {"totaal": 0}

gebruikers_ooit_betaald = db_execute("""
    SELECT COUNT(DISTINCT email_hash) AS totaal
    FROM payments
    WHERE status = 'paid'
""", fetchone=True) or {"totaal": 0}

# Actieve abonnementen nu
actief_nu = db_execute("""
    SELECT plan,
           COUNT(*) AS aantal
    FROM users
    WHERE geldig_tot > NOW()
    GROUP BY plan
    ORDER BY plan
""", fetchall=True) or []

# Verlopen abonnementen (niet verlengd)
verlopen_niet_verlengd = db_execute("""
    SELECT COUNT(*) AS aantal
    FROM users
    WHERE geldig_tot IS NOT NULL
      AND geldig_tot < NOW()
""", fetchone=True) or {"aantal": 0}

# Omzet berekenen
totaal_omzet = 0.0
omzet_lookup = {}
for rij in omzet_per_tier:
    plan   = rij["plan"]
    aantal = rij["aantal_paid"]
    bedrag = TIER_PRIJZEN.get(plan, 0.0) * aantal
    omzet_lookup[plan] = {"aantal": aantal, "omzet": bedrag}
    totaal_omzet += bedrag

print(f"  Totale omzet (paid): €{totaal_omzet:.2f}")
print(f"  Gebruikers totaal: {gebruikers_totaal['totaal']}")
print(f"  Ooit betaald: {gebruikers_ooit_betaald['totaal']}")

# ══════════════════════════════════════════════════════════════════════════════
# 3. PERFORMANCE & KOSTEN
# ══════════════════════════════════════════════════════════════════════════════

print("\n── Performance & Kosten ──")

# Mistral tokens totaal en gemiddeld
token_totalen = db_execute("""
    SELECT COUNT(*)                                AS aantal_routes,
           SUM(total_tokens)                       AS totaal_tokens,
           SUM(prompt_tokens)                      AS totaal_input,
           SUM(completion_tokens)                  AS totaal_output,
           ROUND(AVG(total_tokens), 0)             AS gem_tokens,
           ROUND(AVG(prompt_tokens), 0)            AS gem_input,
           ROUND(AVG(completion_tokens), 0)        AS gem_output,
           ROUND(AVG(
               TIME_TO_SEC(TIMEDIFF(t_end, t_start))
           ), 1)                                   AS gem_sec
    FROM lglstat
    WHERE t_end IS NOT NULL
      AND total_tokens > 0
""", fetchone=True) or {}

# Per app versie
per_versie = db_execute("""
    SELECT app_versie,
           COUNT(*)                         AS routes,
           ROUND(AVG(total_tokens), 0)      AS gem_tokens,
           ROUND(AVG(
               TIME_TO_SEC(TIMEDIFF(t_end, t_start))
           ), 1)                            AS gem_sec
    FROM lglstat
    WHERE t_end IS NOT NULL
      AND total_tokens > 0
      AND app_versie IS NOT NULL
    GROUP BY app_versie
    ORDER BY app_versie DESC
""", fetchall=True) or []

# Per dag (voor trend)
performance_per_dag = db_execute("""
    SELECT date,
           COUNT(*)                         AS routes,
           ROUND(AVG(total_tokens), 0)      AS gem_tokens,
           ROUND(AVG(
               TIME_TO_SEC(TIMEDIFF(t_end, t_start))
           ), 1)                            AS gem_sec
    FROM lglstat
    WHERE t_end IS NOT NULL
      AND total_tokens > 0
    GROUP BY date
    ORDER BY date DESC
""", fetchall=True) or []

# Kosten berekenen
aantal_routes    = int(token_totalen.get("aantal_routes") or 0)
totaal_input     = int(token_totalen.get("totaal_input")  or 0)
totaal_output    = int(token_totalen.get("totaal_output") or 0)

mistral_kosten   = (totaal_input  / 1_000_000 * MISTRAL_INPUT_PER_1M +
                    totaal_output / 1_000_000 * MISTRAL_OUTPUT_PER_1M)
here_kosten      = aantal_routes * HERE_CALLS_PER_ROUTE * HERE_KOSTEN_PER_CALL
totaal_kosten    = mistral_kosten + here_kosten

print(f"  Routes geanalyseerd: {aantal_routes}")
print(f"  Mistral kosten: €{mistral_kosten:.4f}")
print(f"  HERE kosten (schatting): €{here_kosten:.4f}")
print(f"  Totale API kosten: €{totaal_kosten:.4f}")

# ══════════════════════════════════════════════════════════════════════════════
# CSV OPBOUWEN
# ══════════════════════════════════════════════════════════════════════════════

print("\n── CSV opbouwen ──")

output = io.StringIO()
w      = csv.writer(output, delimiter=";")

def sectie(titel):
    w.writerow([])
    w.writerow([f"=== {titel} ==="])

def header(*kolommen):
    w.writerow(kolommen)

# ── 1. Gebruik & Groei ────────────────────────────────────────────────────────

sectie("GEBRUIK & GROEI")

header("Datum", "Routes gegenereerd")
for rij in routes_per_dag:
    w.writerow([rij["dag"], rij["aantal"]])

sectie("TOP STEDEN")
header("Stad", "Land", "Aantal routes")
for rij in top_steden:
    w.writerow([rij["city"], rij["country"], rij["aantal"]])

sectie("THEMA VERDELING")
header("Thema", "Aantal routes")
for rij in top_themas:
    w.writerow([rij["theme"], rij["aantal"]])

sectie("TRANSPORT & GEMIDDELDE DUUR")
header("Transportmodus", "Aantal routes", "Gem. gewenste duur (min)")
for rij in transport_verdeling:
    w.writerow([rij["transport_mode"], rij["aantal"], rij["gem_duur_min"]])

sectie("TAALVERDELING")
header("Taal", "Aantal routes")
for rij in taal_verdeling:
    w.writerow([rij["lang"], rij["aantal"]])

# ── 2. Financieel ─────────────────────────────────────────────────────────────

sectie("FINANCIEEL — BETALINGEN PER TIER")
header("Plan", "Naam", "Totaal", "Betaald", "Open", "Geannuleerd", "Mislukt", "Omzet (€)")
for rij in betalingen_per_tier:
    plan   = rij["plan"]
    naam   = TIER_NAMEN.get(plan, plan)
    omzet  = omzet_lookup.get(plan, {}).get("omzet", 0.0)
    w.writerow([plan, naam, rij["aantal"], rij["betaald"], rij["open"],
                rij["geannuleerd"], rij["mislukt"], f"{omzet:.2f}"])

w.writerow(["TOTAAL", "", "", "", "", "", "", f"{totaal_omzet:.2f}"])

sectie("FINANCIEEL — OMZET PER MAAND")
header("Maand", "Plan", "Naam", "Aantal betaald", "Omzet (€)")
for rij in betalingen_per_maand:
    plan   = rij["plan"]
    naam   = TIER_NAMEN.get(plan, plan)
    omzet  = TIER_PRIJZEN.get(plan, 0.0) * rij["betaald"]
    w.writerow([rij["maand"], plan, naam, rij["betaald"], f"{omzet:.2f}"])

sectie("FINANCIEEL — GEBRUIKERS")
header("Omschrijving", "Aantal")
w.writerow(["Totaal geregistreerd", gebruikers_totaal["totaal"]])
w.writerow(["Ooit betaald", gebruikers_ooit_betaald["totaal"]])
w.writerow(["Verlopen, niet verlengd", verlopen_niet_verlengd["aantal"]])

sectie("FINANCIEEL — ACTIEVE ABONNEMENTEN NU")
header("Plan", "Naam", "Aantal actief")
for rij in actief_nu:
    w.writerow([rij["plan"], TIER_NAMEN.get(rij["plan"], rij["plan"]), rij["aantal"]])

# ── 3. Performance & Kosten ───────────────────────────────────────────────────

sectie("PERFORMANCE & KOSTEN — TOTAAL")
header("Omschrijving", "Waarde")
w.writerow(["Routes geanalyseerd",          aantal_routes])
w.writerow(["Totaal tokens (Mistral)",       totaal_input + totaal_output])
w.writerow(["Totaal input tokens",           totaal_input])
w.writerow(["Totaal output tokens",          totaal_output])
w.writerow(["Gem. tokens per route",         token_totalen.get("gem_tokens", "-")])
w.writerow(["Gem. verwerkingstijd (sec)",    token_totalen.get("gem_sec", "-")])
w.writerow(["Mistral kosten totaal (€)",     f"{mistral_kosten:.4f}"])
w.writerow(["HERE kosten schatting (€)",     f"{here_kosten:.4f}"])
w.writerow(["Totale API kosten (€)",         f"{totaal_kosten:.4f}"])
w.writerow(["Kosten per route (€)",          f"{totaal_kosten / aantal_routes:.4f}" if aantal_routes else "-"])
w.writerow(["Marge per route gem. (€)",
            f"{(totaal_omzet / aantal_routes) - (totaal_kosten / aantal_routes):.4f}"
            if aantal_routes and totaal_omzet else "-"])

sectie("PERFORMANCE — PER APP VERSIE")
header("Versie", "Routes", "Gem. tokens", "Gem. sec")
for rij in per_versie:
    w.writerow([rij["app_versie"], rij["routes"], rij["gem_tokens"], rij["gem_sec"]])

sectie("PERFORMANCE — PER DAG")
header("Datum", "Routes", "Gem. tokens", "Gem. sec")
for rij in performance_per_dag:
    w.writerow([rij["date"], rij["routes"], rij["gem_tokens"], rij["gem_sec"]])

# ══════════════════════════════════════════════════════════════════════════════
# MAIL VERZENDEN
# ══════════════════════════════════════════════════════════════════════════════

print("\n── Mail verzenden ──")

csv_inhoud   = output.getvalue()
onderwerp    = f"LGL Rapport — {nu_nl}"
bijlage_naam = f"lgl_rapport_{datetime.now(ZoneInfo('Europe/Amsterdam')).strftime('%Y%m%d')}.csv"

html_body = f"""
<div style="font-family:sans-serif;max-width:600px;margin:auto">
    <h2 style="color:#5B8DEF">Let's Get Lost 🗺️</h2>
    <p>Rapport gegenereerd op <strong>{nu_nl}</strong>.</p>
    <p>Zie de bijgevoegde CSV (<code>{bijlage_naam}</code>) voor:</p>
    <ul>
        <li>Gebruik &amp; Groei (routes, steden, thema's, transport, taal)</li>
        <li>Financieel (betalingen, omzet, gebruikers)</li>
        <li>Performance &amp; Kosten (Mistral, HERE, marge per route)</li>
    </ul>
    <p style="color:#888;font-size:0.85rem">
        Totale omzet: <strong>€{totaal_omzet:.2f}</strong> &nbsp;|&nbsp;
        API kosten: <strong>€{totaal_kosten:.4f}</strong> &nbsp;|&nbsp;
        Routes: <strong>{aantal_routes}</strong>
    </p>
</div>
"""

if not RAPPORT_EMAILS:
    print("❌ Geen RAPPORT_EMAIL ingesteld in .env — rapport niet verzonden")
    print("\n── CSV (fallback stdout) ──")
    print(csv_inhoud)
else:
    succes = send_brevo_email_met_bijlage(
        to_addresses   = RAPPORT_EMAILS,
        subject        = onderwerp,
        html_body      = html_body,
        bijlage_inhoud = csv_inhoud,
        bijlage_naam   = bijlage_naam,
    )

    if succes:
        print(f"✅ Rapport verzonden naar: {', '.join(RAPPORT_EMAILS)}")
    else:
        print(f"❌ Verzenden mislukt naar: {', '.join(RAPPORT_EMAILS)}")
        print("\n── CSV (fallback stdout) ──")
        print(csv_inhoud)