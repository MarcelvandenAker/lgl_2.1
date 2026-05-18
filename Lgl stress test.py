"""
LGL Stress Test Script
======================
Simuleert N gelijktijdige route-generatie requests naar de LGL app.

Gebruik:
    python lgl_stress_test.py

Vereisten:
    pip install aiohttp

Instellen:
    1. Log in op app.letsgetlost.fun
    2. Open DevTools → Application → Cookies
    3. Kopieer de waarde van 'lgl_user' naar LGL_USER_COOKIE hieronder
"""

import asyncio
import aiohttp
import json
import time
import statistics
from datetime import datetime

# ─── INSTELLINGEN ─────────────────────────────────────────────────────────────

LGL_USER_COOKIE = "a18f41f0895b4fb3e4706deceb4a4760c9b078e230f67bc0b4394b45bc2f8e77"   # <-- invullen

BASE_URL        = "https://app.letsgetlost.fun"
ENDPOINT        = "/generate_route"

AANTAL_GEBRUIKERS = 20   # gelijktijdige requests per wave
WAVES             = 3    # aantal waves
WAVE_PAUSE        = 15   # seconden pauze tussen waves

# Voorbeeldpayload — pas aan naar wens
PAYLOAD = {
    "creative_request": "Een ontspannen wandeling langs historische plekken",
    "theme":            "history",
    "transport_mode":   "walking",
    "target_duration_min": 60,
    "start_location":   "52.3676,4.9041",
    "end_strategy":     "return",
    "country":          "Netherlands",
    "city":             "Amsterdam",
    "lang":             "nl"
}

# ─── RESULTATEN ───────────────────────────────────────────────────────────────

resultaten = []

# ─── REQUEST FUNCTIE ──────────────────────────────────────────────────────────

async def doe_request(sessie: aiohttp.ClientSession, gebruiker_nr: int, wave_nr: int):
    cookies = {"lgl_user": LGL_USER_COOKIE}
    headers = {"Content-Type": "application/json"}
    start   = time.monotonic()
    status  = None
    categorie = None

    try:
        async with sessie.post(
            BASE_URL + ENDPOINT,
            json=PAYLOAD,
            headers=headers,
            cookies=cookies,
            timeout=aiohttp.ClientTimeout(total=120)
        ) as resp:
            status = resp.status
            await resp.text()  # lees body leeg
            duur = time.monotonic() - start

            if status == 200:
                categorie = "200"
            elif status == 429:
                categorie = "429"
            elif status >= 500:
                categorie = "5xx"
            else:
                categorie = str(status)

    except asyncio.TimeoutError:
        duur = time.monotonic() - start
        categorie = "timeout"
    except Exception as e:
        duur = time.monotonic() - start
        categorie = "error"
        print(f"  [Wave {wave_nr} | #{gebruiker_nr}] Fout: {e}")

    resultaten.append({
        "wave":      wave_nr,
        "gebruiker": gebruiker_nr,
        "duur":      round(duur, 2),
        "status":    status,
        "categorie": categorie
    })

    print(f"  [Wave {wave_nr} | #{gebruiker_nr:02d}] {categorie} — {duur:.1f}s")


# ─── WAVE RUNNER ──────────────────────────────────────────────────────────────

async def run_wave(wave_nr: int):
    print(f"\n▶ Wave {wave_nr} — {AANTAL_GEBRUIKERS} gelijktijdige requests")
    async with aiohttp.ClientSession() as sessie:
        taken = [
            doe_request(sessie, i + 1, wave_nr)
            for i in range(AANTAL_GEBRUIKERS)
        ]
        await asyncio.gather(*taken)


# ─── RAPPORT ──────────────────────────────────────────────────────────────────

def print_rapport():
    print("\n" + "═" * 55)
    print("  LGL STRESS TEST RAPPORT")
    print("═" * 55)

    durations = [r["duur"] for r in resultaten]
    cats = {}
    for r in resultaten:
        cats[r["categorie"]] = cats.get(r["categorie"], 0) + 1

    totaal = len(durations)
    print(f"  Totaal requests : {totaal}")
    print(f"  Waves           : {WAVES} × {AANTAL_GEBRUIKERS} gebruikers")
    print()
    print("  Responstijden (seconden):")
    print(f"    Min     : {min(durations):.1f}s")
    print(f"    Gem     : {statistics.mean(durations):.1f}s")
    print(f"    Mediaan : {statistics.median(durations):.1f}s")
    if totaal >= 2:
        sorted_d = sorted(durations)
        p95_idx = int(0.95 * totaal)
        print(f"    P95     : {sorted_d[p95_idx]:.1f}s")
    print(f"    Max     : {max(durations):.1f}s")
    print()
    print("  Foutcategorieën:")
    for cat, aantal in sorted(cats.items()):
        print(f"    {cat:10s} : {aantal}x")
    print("═" * 55)

    # Opslaan als JSON
    output = {
        "tijdstip":   datetime.now().isoformat(),
        "instellingen": {
            "aantal_gebruikers": AANTAL_GEBRUIKERS,
            "waves":             WAVES,
            "wave_pause":        WAVE_PAUSE
        },
        "resultaten": resultaten,
        "samenvatting": {
            "totaal":   totaal,
            "min":      min(durations),
            "gem":      round(statistics.mean(durations), 2),
            "mediaan":  round(statistics.median(durations), 2),
            "max":      max(durations),
            "categorieen": cats
        }
    }

    with open("lgl_stress_resultaten.json", "w") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"\n  Resultaten opgeslagen in lgl_stress_resultaten.json")


# ─── MAIN ─────────────────────────────────────────────────────────────────────

async def main():
    if LGL_USER_COOKIE == "JOUW_LGL_USER_COOKIE_HIER":
        print("⚠️  Vul eerst LGL_USER_COOKIE in bovenaan het script!")
        return

    print(f"LGL Stress Test — {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"Endpoint : {BASE_URL}{ENDPOINT}")
    print(f"Config   : {WAVES} waves × {AANTAL_GEBRUIKERS} gebruikers, {WAVE_PAUSE}s pauze")

    for wave_nr in range(1, WAVES + 1):
        await run_wave(wave_nr)
        if wave_nr < WAVES:
            print(f"\n⏸  Pauze {WAVE_PAUSE}s voor volgende wave...")
            await asyncio.sleep(WAVE_PAUSE)

    print_rapport()

if __name__ == "__main__":
    asyncio.run(main())