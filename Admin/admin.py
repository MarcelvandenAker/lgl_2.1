#!/usr/bin/env python3
"""
admin.py - Let's Get Lost admin console
Gebruik: python Admin\admin.py (vanuit projectroot)
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

from lgl_db import db_execute
from cryptography.fernet import Fernet, InvalidToken

from datetime import datetime, timedelta, timezone

PLANNEN = {
    "tier1": 1 / 24,   # 1 uur
    "tier2": 1,        # 1 dag
    "tier3": 7,        # 7 dagen
    "tier4": 30,       # 30 dagen
}

# Fernet ontsleuteling
_fernet_key = os.getenv("FERNET_KEY")
fernet = Fernet(_fernet_key.encode()) if _fernet_key else None


def ontsleutel(versleuteld: str) -> str:
    if not fernet or not versleuteld:
        return "(niet ontsleutelbaar)"
    try:
        return fernet.decrypt(versleuteld.encode()).decode()
    except InvalidToken:
        return "(ongeldige token)"


# ─────────────────────────────────────────────
# GEBRUIKERS
# ─────────────────────────────────────────────

def toon_gebruikers():
    rows = db_execute("""
        SELECT id, email_hash, email_versleuteld, plan, geldig_tot, aangemaakt_op
        FROM users
        ORDER BY aangemaakt_op DESC
    """, fetchall=True)

    print(f"\nTotaal: {len(rows)} gebruikers\n")

    for r in rows:
        email = ontsleutel(r['email_versleuteld'])
        print(f"{'─'*70}")
        print(f"  ID             : {r['id']}")
        print(f"  Email          : {email}")
        print(f"  Email hash     : {r['email_hash']}")
        print(f"  Versleuteld    : {r['email_versleuteld']}")
        print(f"  Plan           : {r['plan'] or '-'}")
        print(f"  Geldig tot     : {str(r['geldig_tot'])[:19]}")
        print(f"  Aangemaakt op  : {str(r['aangemaakt_op'])[:19]}")

    print(f"{'─'*70}\n")


def wijzig_plan():
    zoek = input("Email of begin van email_hash: ").strip().lower()

    # Probeer eerst op email te matchen via ontsleuteling
    rows = db_execute(
        "SELECT id, email_hash, email_versleuteld, plan FROM users",
        fetchall=True
    )
    user = None
    for r in rows:
        email = ontsleutel(r['email_versleuteld'])
        if email.lower() == zoek or r['email_hash'].startswith(zoek):
            user = r
            user['email'] = email
            break

    if not user:
        print("Gebruiker niet gevonden.")
        return

    print(f"Gevonden: {user['email']} | huidig plan: {user['plan']}")
    print(f"Beschikbare plannen: {', '.join(PLANNEN.keys())}")
    nieuw_plan = input("Nieuw plan: ").strip().lower()
    if nieuw_plan not in PLANNEN:
        print(f"Ongeldig plan. Kies uit: {', '.join(PLANNEN.keys())}")
        return
    geldig_tot = datetime.now(timezone.utc) + timedelta(days=PLANNEN[nieuw_plan])
    print(f"Geldig tot: {geldig_tot.strftime('%Y-%m-%d %H:%M')} UTC")
    bevestig = input(f"Plan wijzigen naar '{nieuw_plan}'? (j/n): ").strip().lower()
    if bevestig == "j":
        db_execute(
            "UPDATE users SET plan = %s, geldig_tot = %s WHERE email_hash = %s",
            (nieuw_plan, geldig_tot, user['email_hash'])
        )
        print(f"Plan en geldig_tot bijgewerkt.")
    else:
        print("Geannuleerd.")

def verwijder_gebruiker():
    zoek = input("Email of begin van email_hash: ").strip().lower()

    rows = db_execute(
        "SELECT id, email_hash, email_versleuteld, plan, geldig_tot, aangemaakt_op FROM users",
        fetchall=True
    )
    user = None
    for r in rows:
        email = ontsleutel(r['email_versleuteld'])
        if email.lower() == zoek or r['email_hash'].startswith(zoek):
            user = r
            user['email'] = email
            break

    if not user:
        print("Gebruiker niet gevonden.")
        return

    # Toon wat er verwijderd gaat worden
    rr = db_execute(
        "SELECT COUNT(*) as n FROM route_requests WHERE email_hash = %s",
        (user['email_hash'],), fetchone=True
    )
    bet = db_execute(
        "SELECT COUNT(*) as n FROM payments WHERE email_hash = %s",
        (user['email_hash'],), fetchone=True
    )

    print(f"\nGebruiker gevonden:")
    print(f"  Email      : {user['email']}")
    print(f"  Plan       : {user['plan'] or '-'}")
    print(f"  Geldig tot : {str(user['geldig_tot'])[:19]}")
    print(f"  Aangemaakt : {str(user['aangemaakt_op'])[:19]}")
    print(f"\nGerelateerde data die ook verwijderd wordt:")
    print(f"  route_requests : {rr['n']} records")
    print(f"  payments       : {bet['n']} records")
    print(f"  login_codes    : (indien aanwezig)")
    print(f"  login_code_requests / attempts : (indien aanwezig)")

    bevestig = input(f"\nGebruiker '{user['email']}' en alle gerelateerde data verwijderen? (j/n): ").strip().lower()
    if bevestig != "j":
        print("Geannuleerd.")
        return

    email_plain = user['email']
    ehash = user['email_hash']

    db_execute("DELETE FROM route_requests WHERE email_hash = %s", (ehash,))
    db_execute("DELETE FROM payments WHERE email_hash = %s", (ehash,))
    db_execute("DELETE FROM login_codes WHERE email_hash = %s", (ehash,))
    db_execute("DELETE FROM login_code_requests WHERE email_hash = %s", (ehash,))
    db_execute("DELETE FROM login_code_attempts WHERE email_hash = %s", (ehash,))
    db_execute("DELETE FROM users WHERE email_hash = %s", (ehash,))

    print(f"Gebruiker '{email_plain}' en alle gerelateerde data verwijderd.")

# ─────────────────────────────────────────────
# STATISTIEKEN
# ─────────────────────────────────────────────

def toon_statistieken():
    rows = db_execute("""
        SELECT date, country, city, COUNT(*) as aantal
        FROM lglstat
        WHERE date >= DATE_SUB(CURDATE(), INTERVAL 14 DAY)
        GROUP BY date, country, city
        ORDER BY date DESC
    """, fetchall=True)
    print(f"\n{'─'*55}")
    print("Routes gegenereerd (laatste 14 dagen)")
    print(f"{'─'*55}")
    print(f"{'DATUM':<12} {'LAND':<8} {'STAD':<20} {'AANTAL':>6}")
    print(f"{'─'*55}")
    for r in rows:
        print(f"{str(r['date']):<12} {str(r['country'])[:6]:<8} {str(r['city'])[:18]:<20} {r['aantal']:>6}")

    totaal = db_execute("SELECT COUNT(*) as n FROM lglstat", fetchone=True)
    print(f"\nTotaal routes ooit: {totaal['n']}")

    tokens = db_execute("""
        SELECT SUM(total_tokens) as totaal, AVG(total_tokens) as gemiddeld
        FROM lglstat WHERE total_tokens > 0
    """, fetchone=True)
    if tokens and tokens['totaal']:
        print(f"Tokens totaal: {int(tokens['totaal']):,}  |  gemiddeld per route: {int(tokens['gemiddeld']):,}")

    rows = db_execute("""
        SELECT app_versie, COUNT(*) as aantal
        FROM lglstat
        WHERE app_versie IS NOT NULL
        GROUP BY app_versie
        ORDER BY aantal DESC
    """, fetchall=True)
    print(f"\n{'─'*30}")
    print("Gebruik per app-versie")
    print(f"{'─'*30}")
    for r in rows:
        print(f"  {str(r['app_versie']):<20} {r['aantal']:>4}x")
    print()


# ─────────────────────────────────────────────
# ACTIEVE SESSIES / KOPPELCODES
# ─────────────────────────────────────────────

def toon_sessies():
    rows = db_execute("""
        SELECT email_hash, requested_at
        FROM login_code_requests
        ORDER BY requested_at DESC
        LIMIT 20
    """, fetchall=True)
    print(f"\n{'─'*60}")
    print("Recente koppelcode-aanvragen (max 20)")
    print(f"{'─'*60}")
    print(f"{'EMAIL_HASH':<66} {'AANGEVRAAGD'}")
    print(f"{'─'*60}")
    for r in rows:
        print(f"{r['email_hash']:<66} {str(r['requested_at'])[:19]}")

    actief = db_execute("""
        SELECT email_hash, expires_at FROM login_codes
        WHERE expires_at > NOW()
    """, fetchall=True)
    print(f"\nActieve koppelcodes (nog geldig): {len(actief)}")
    for r in actief:
        print(f"  {r['email_hash']:<66} geldig tot {str(r['expires_at'])[:19]}")

    rows = db_execute("""
        SELECT email_hash, attempted_at
        FROM login_code_attempts
        ORDER BY attempted_at DESC
        LIMIT 10
    """, fetchall=True)
    if rows:
        print(f"\n{'─'*60}")
        print("Recente mislukte loginpogingen (max 10)")
        print(f"{'─'*60}")
        for r in rows:
            print(f"  {r['email_hash']:<66} {str(r['attempted_at'])[:19]}")

    rows = db_execute("""
        SELECT r.email_hash, COUNT(*) as aantal, u.email_versleuteld
        FROM route_requests r
        LEFT JOIN users u ON u.email_hash = r.email_hash
        WHERE r.requested_at > NOW() - INTERVAL 1 HOUR
        GROUP BY r.email_hash, u.email_versleuteld
        ORDER BY aantal DESC
        LIMIT 10
    """, fetchall=True)
    totaal_uur = db_execute("""
        SELECT COUNT(*) as n FROM route_requests
        WHERE requested_at > NOW() - INTERVAL 1 HOUR
    """, fetchone=True)
    if rows:
        print(f"\n{'─'*60}")
        print(f"Route requests afgelopen uur (top 10)  —  totaal: {totaal_uur['n']}")
        print(f"{'─'*60}")
        for r in rows:
            email = ontsleutel(r['email_versleuteld']) if r['email_versleuteld'] else r['email_hash'][:20] + '…'
            print(f"  {email:<45} {r['aantal']:>3}x")
    else:
        print(f"\nRoute requests afgelopen uur: 0")
    print()


# ─────────────────────────────────────────────
# LOGIN CODES
# ─────────────────────────────────────────────

def verleng_login_code():
    rows = db_execute("""
        SELECT email_hash, code, expires_at
        FROM login_codes
        ORDER BY expires_at DESC
    """, fetchall=True)

    if not rows:
        print("\nGeen login codes gevonden.\n")
        return

    nu = datetime.now(timezone.utc)

    print(f"{'─' * 110}")
    print("Login codes")
    print(f"{'─'*110}")
    print(f"  {'#':<5} {'EMAIL_HASH':<66} {'CODE':<10} {'VERLOOPT':<22} {'STATUS'}")
    print(f"{'─' * 110}")
    for i, r in enumerate(rows, start=1):
        expires = r['expires_at']
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        status = "GELDIG" if expires > nu else "VERLOPEN"
        print(f"  {i:<5} {r['email_hash']:<66} {str(r['code']):<10} {str(r['expires_at'])[:19]:<22} {status}")
    print(f"{'─' * 110}")


    keuze = input("\nEmail hash (of begin): ").strip().lower()
    if not keuze:
        return

    gevonden = next(
        (r for r in rows if r['email_hash'].lower() == keuze or r['email_hash'].lower().startswith(keuze)),
        None
    )
    if not gevonden:
        print("Niet gevonden.")
        return

    print(f"\nGevonden: {gevonden['email_hash']}")
    print(f"Huidige vervaldatum: {str(gevonden['expires_at'])[:19]} UTC")
    print()
    print("Verlengen met:")
    print("  1. 10 minuten")
    print("  2. 30 minuten")
    print("  3. 1 uur")
    print("  4. 24 uur")
    print("  5. Aangepast aantal minuten")

    optie = input("Keuze: ").strip()
    verlengingen = {"1": 10, "2": 30, "3": 60, "4": 1440}

    if optie in verlengingen:
        extra_minuten = verlengingen[optie]
    elif optie == "5":
        try:
            extra_minuten = int(input("Aantal minuten: ").strip())
            if extra_minuten <= 0:
                print("Moet een positief getal zijn.")
                return
        except ValueError:
            print("Ongeldig getal.")
            return
    else:
        print("Ongeldige keuze.")
        return

    # Verleng vanaf nu als al verlopen, anders vanaf huidige expires_at
    expires = gevonden['expires_at']
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    basis = max(expires, nu)
    nieuwe_vervaldatum = basis + timedelta(minutes=extra_minuten)

    print(f"Nieuwe vervaldatum: {nieuwe_vervaldatum.strftime('%Y-%m-%d %H:%M')} UTC")
    bevestig = input("Bevestigen? (j/n): ").strip().lower()
    if bevestig == "j":
        db_execute(
            "UPDATE login_codes SET expires_at = %s WHERE email_hash = %s",
            (nieuwe_vervaldatum, gevonden['email_hash'])
        )
        print(f"Login code verlengd voor {gevonden['email_hash']}.")
    else:
        print("Geannuleerd.")

# ─────────────────────────────────────────────
# MOLLIE / BETALINGEN
# ─────────────────────────────────────────────

def toon_betalingen():
    keuze = input("Alleen 'paid' tonen? (j/n, Enter = j): ").strip().lower()
    where = "" if keuze == "n" else "WHERE b.status = 'paid'"

    rows = db_execute(f"""
        SELECT b.mollie_id, b.email_hash, u.email_versleuteld, b.plan, b.status, b.aangemaakt_op
        FROM payments b
        LEFT JOIN users u ON u.email_hash = b.email_hash
        {where}
        ORDER BY b.aangemaakt_op DESC
        LIMIT 25
    """, fetchall=True)

    if not rows:
        print("\nGeen betalingen gevonden.\n")
        return

    print(f"\n{'─'*85}")
    print("Recente betalingen (max 25)")
    print(f"{'─'*85}")
    print(f"{'MOLLIE_ID':<16} {'EMAIL':<32} {'PLAN':<8} {'STATUS':<12} {'DATUM'}")
    print(f"{'─'*85}")
    for r in rows:
        email = ontsleutel(r['email_versleuteld']) if r['email_versleuteld'] else "-"
        print(f"{r['mollie_id']:<16} {email[:30]:<32} {str(r['plan']):<8} {str(r['status']):<12} {str(r['aangemaakt_op'])[:19]}")

    stats = db_execute("""
        SELECT status, COUNT(*) as aantal FROM payments GROUP BY status
    """, fetchall=True)
    print(f"\n{'─'*30}")
    for r in stats:
        print(f"  {r['status']:<15} {r['aantal']:>4}x")
    print()

def toon_alle_route_requests():
    rows = db_execute("""
        SELECT r.id, r.email_hash, u.email_versleuteld, r.requested_at
        FROM route_requests r
        LEFT JOIN users u ON u.email_hash = r.email_hash
        ORDER BY r.requested_at DESC
        LIMIT 50
    """, fetchall=True)

    if not rows:
        print("\nGeen route requests gevonden.\n")
        return

    nu = datetime.now(timezone.utc)
    uur_geleden = nu - timedelta(hours=1)

    totaal = db_execute("SELECT COUNT(*) as n FROM route_requests", fetchone=True)
    in_uur = db_execute("""
        SELECT COUNT(*) as n FROM route_requests
        WHERE requested_at > NOW() - INTERVAL 1 HOUR
    """, fetchone=True)

    print(f"\n{'─'*75}")
    print(f"Route requests — totaal ooit: {totaal['n']}  |  afgelopen uur: {in_uur['n']}")
    print(f"{'─'*75}")
    print(f"  {'ID':<8} {'EMAIL':<35} {'TIJDSTIP':<22} {''}")
    print(f"{'─'*75}")
    for r in rows:
        email = ontsleutel(r['email_versleuteld']) if r['email_versleuteld'] else r['email_hash'][:20] + '…'
        ts = r['requested_at']
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        in_uur_marker = "← huidig uur" if ts > uur_geleden else ""
        print(f"  {r['id']:<8} {email[:33]:<35} {str(r['requested_at'])[:19]:<22} {in_uur_marker}")
    if totaal['n'] > 50:
        print(f"  ... en {totaal['n'] - 50} oudere records niet getoond")
    print(f"{'─'*75}\n")


def zoek_route_requests():
    zoek = input("Email (of begin van email): ").strip().lower()

    # Zoek email_hash via ontsleuteling
    rows = db_execute(
        "SELECT email_hash, email_versleuteld, plan FROM users",
        fetchall=True
    )
    user = None
    for r in rows:
        email = ontsleutel(r['email_versleuteld'])
        if email.lower() == zoek or email.lower().startswith(zoek):
            user = r
            user['email'] = email
            break

    if not user:
        print("Gebruiker niet gevonden.")
        return

    print(f"\nGebruiker: {user['email']} | plan: {user['plan']}")

    while True:
        # Haal elke keer opnieuw op zodat de lijst na een delete bijgewerkt is
        verzoeken = db_execute("""
            SELECT id, requested_at
            FROM route_requests
            WHERE email_hash = %s
            ORDER BY requested_at DESC
        """, (user['email_hash'],), fetchall=True)

        if not verzoeken:
            print("Geen route requests gevonden.\n")
            return

        nu = datetime.now(timezone.utc)
        uur_geleden = nu - timedelta(hours=1)
        in_huidig_uur = [
            v for v in verzoeken
            if v['requested_at'].replace(tzinfo=timezone.utc) > uur_geleden
        ]

        print(f"\n{'─'*55}")
        print(f"Route requests — totaal: {len(verzoeken)}  |  afgelopen uur: {len(in_huidig_uur)}/4")
        print(f"{'─'*55}")
        print(f"  {'#':<5} {'ID':<8} {'TIJDSTIP':<22} {''}")
        print(f"{'─'*55}")
        for i, v in enumerate(verzoeken[:20], start=1):
            ts = v['requested_at']
            in_uur = "← huidig uur" if ts.replace(tzinfo=timezone.utc) > uur_geleden else ""
            print(f"  {i:<5} {v['id']:<8} {str(ts)[:19]:<22} {in_uur}")
        if len(verzoeken) > 20:
            print(f"  ... en {len(verzoeken) - 20} oudere records")
        print(f"{'─'*55}")

        keuze = input("\nID verwijderen (of Enter om terug te gaan): ").strip()
        if not keuze:
            return

        try:
            del_id = int(keuze)
        except ValueError:
            print("Ongeldig ID, probeer opnieuw.")
            continue

        # Controleer of dit ID ook echt van deze gebruiker is
        match = next((v for v in verzoeken if v['id'] == del_id), None)
        if not match:
            print(f"ID {del_id} niet gevonden voor deze gebruiker.")
            continue

        bevestig = input(f"Record {del_id} ({str(match['requested_at'])[:19]}) verwijderen? (j/n): ").strip().lower()
        if bevestig == "j":
            db_execute("DELETE FROM route_requests WHERE id = %s", (del_id,))
            print(f"Record {del_id} verwijderd.")
        else:
            print("Geannuleerd.")


def verwijder_alle_route_requests():
    zoek = input("Email (of begin van email): ").strip().lower()

    rows = db_execute(
        "SELECT email_hash, email_versleuteld, plan FROM users",
        fetchall=True
    )
    user = None
    for r in rows:
        email = ontsleutel(r['email_versleuteld'])
        if email.lower() == zoek or email.lower().startswith(zoek):
            user = r
            user['email'] = email
            break

    if not user:
        print("Gebruiker niet gevonden.")
        return

    verzoeken = db_execute(
        "SELECT COUNT(*) as n FROM route_requests WHERE email_hash = %s",
        (user['email_hash'],), fetchone=True
    )
    aantal = verzoeken['n']

    if aantal == 0:
        print(f"Geen route requests gevonden voor {user['email']}.")
        return

    print(f"\nGebruiker : {user['email']} | plan: {user['plan']}")
    print(f"Te verwijderen: {aantal} route request(s)")

    bevestig = input(f"Alle {aantal} records verwijderen? (j/n): ").strip().lower()
    if bevestig == "j":
        db_execute(
            "DELETE FROM route_requests WHERE email_hash = %s",
            (user['email_hash'],)
        )
        print(f"{aantal} record(s) verwijderd voor {user['email']}.")
    else:
        print("Geannuleerd.")


import hashlib  # bovenaan toevoegen als nog niet aanwezig

# ─────────────────────────────────────────────
# LOGIN CODES — AANVALSMONITOR
# ─────────────────────────────────────────────

def toon_login_codes_aanval():
    # Volume per tijdvenster
    volume = db_execute("""
        SELECT
            SUM(created_at >= NOW() - INTERVAL 5 MINUTE)  AS last_5min,
            SUM(created_at >= NOW() - INTERVAL 15 MINUTE) AS last_15min,
            SUM(created_at >= NOW() - INTERVAL 60 MINUTE) AS last_60min,
            COUNT(*) AS totaal
        FROM login_codes
    """, fetchone=True)

    print(f"\n{'─'*55}")
    print("Login codes — aanvalsmonitor")
    print(f"{'─'*55}")
    l5  = volume['last_5min']  or 0
    l15 = volume['last_15min'] or 0
    l60 = volume['last_60min'] or 0
    print(f"  Laatste  5 min : {l5:>4}{'  ⚠️  VERDACHT' if l5  > 5  else ''}")
    print(f"  Laatste 15 min : {l15:>4}{'  ⚠️  VERDACHT' if l15 > 10 else ''}")
    print(f"  Laatste 60 min : {l60:>4}{'  ⚠️  VERDACHT' if l60 > 20 else ''}")
    print(f"  Totaal ooit    : {volume['totaal']:>4}")

    # Top hashes
    top = db_execute("""
        SELECT email_hash, COUNT(*) as aantal,
               MIN(created_at) as eerste,
               MAX(created_at) as laatste
        FROM login_codes
        GROUP BY email_hash
        ORDER BY aantal DESC
        LIMIT 20
    """, fetchall=True)

    print(f"\n{'─'*100}")
    print("Top 20 email hashes (meeste codes aangevraagd)")
    print(f"{'─'*100}")
    print(f"  {'EMAIL_HASH':<66} {'AANTAL':>6}  {'EERSTE':<20} {'LAATSTE'}")
    print(f"{'─'*100}")
    for r in top:
        vlag = "  ← VERDACHT" if r['aantal'] > 3 else ""
        print(f"  {r['email_hash']:<66} {r['aantal']:>6}  {str(r['eerste'])[:19]:<20} {str(r['laatste'])[:19]}{vlag}")
    print(f"{'─'*100}")

    # Top IP-adressen
    top_ips = db_execute("""
        SELECT ip_address, COUNT(*) as aantal,
               MIN(requested_at) as eerste,
               MAX(requested_at) as laatste
        FROM login_code_requests
        WHERE ip_address IS NOT NULL
        GROUP BY ip_address
        ORDER BY aantal DESC
        LIMIT 30
    """, fetchall=True)

    if top_ips:
        print(f"\n{'─'*85}")
        print("Top 10 IP-adressen (meeste login-aanvragen)")
        print(f"{'─'*85}")
        print(f"  {'IP-ADRES':<46} {'AANTAL':>6}  {'EERSTE':<20} {'LAATSTE'}")
        print(f"{'─'*85}")
        for r in top_ips:
            vlag = "  ← VERDACHT" if r['aantal'] > 3 else ""
            print(f"  {r['ip_address']:<46} {r['aantal']:>6}  {str(r['eerste'])[:19]:<20} {str(r['laatste'])[:19]}{vlag}")
        print(f"{'─'*85}")

    # Optionele lookup op email
    zoek = input("\nEmail opzoeken in login_codes? (Enter = overslaan): ").strip().lower()
    if not zoek:
        return

    email_hash = hashlib.sha256(zoek.encode()).hexdigest()
    hits = db_execute("""
        SELECT id, code, expires_at, created_at
        FROM login_codes
        WHERE email_hash = %s
        ORDER BY created_at DESC
    """, (email_hash,), fetchall=True)

    print(f"\n  Hash : {email_hash}")
    if not hits:
        print("  Geen login_codes gevonden voor dit adres.")
    else:
        print(f"  {len(hits)} code(s) gevonden:\n")
        for h in hits:
            nu = datetime.now(timezone.utc)
            expires = h['expires_at']
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            status = "GELDIG" if expires > nu else "verlopen"
            print(f"    ID {h['id']}  code={h['code']}  aangemaakt={str(h['created_at'])[:19]}  status={status}")
    print()
# ─────────────────────────────────────────────
# MENU
# ─────────────────────────────────────────────

def menu():
    opties = {
        "1": ("Gebruikers overzicht", toon_gebruikers),
        "2": ("Plan van gebruiker wijzigen", wijzig_plan),
        "3": ("Statistieken (lglstat)", toon_statistieken),
        "4": ("Actieve sessies / koppelcodes", toon_sessies),
        "5": ("Betalingen / Mollie info", toon_betalingen),
        "6": ("Route requests per gebruiker", zoek_route_requests),
        "7": ("Alle route requests (overzicht)", toon_alle_route_requests),
        "8": ("Login code verlengen", verleng_login_code),
        "9": ("Gebruiker verwijderen", verwijder_gebruiker),
        "10": ("Route requests wissen (alles)", verwijder_alle_route_requests),
        "11": ("Login codes aanvalsmonitor", toon_login_codes_aanval),
        "0": ("Afsluiten", None),
    }

    while True:
        print("\n╔══════════════════════════════════╗")
        print("║   Let's Get Lost — Admin Panel   ║")
        print("╠══════════════════════════════════╣")
        for k, (label, _) in opties.items():
            print(f"║  {k}. {label:<30}║")
        print("╚══════════════════════════════════╝")

        keuze = input("Keuze: ").strip()
        if keuze == "0":
            print("Tot ziens!")
            sys.exit(0)
        elif keuze in opties:
            opties[keuze][1]()
        else:
            print("Ongeldige keuze.")


if __name__ == "__main__":
    menu()