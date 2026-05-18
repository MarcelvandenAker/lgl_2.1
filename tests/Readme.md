# LGL End-to-End Tests

Playwright testset voor de kritieke flows van letsgetlost.fun.

## Installatie

```bash
pip install playwright pytest-playwright
playwright install chromium
```

## Uitvoeren

```bash
# Tegen productie
pytest tests/test_lgl.py -v

# Tegen lokale dev server
BASE_URL=http://localhost:5000 pytest tests/test_lgl.py -v

# Alleen één flow testen
pytest tests/test_lgl.py::TestBetalenPagina -v

# Met zichtbare browser (handig bij debuggen)
pytest tests/test_lgl.py -v --headed
```

## Wat wordt getest?

| Class | Flow | Tests |
|---|---|---|
| `TestPaginasLaden` | Algemeen | Homepage, betalen, koppelcode laden correct |
| `TestBetalenPagina` | Betalen | Pricing cards, prijzen, Mollie redirect |
| `TestKoppelcode` | Auth | Lege/ongeldige/te korte code afgewezen |
| `TestRouteGenereren` | Routes | Formulier aanwezig, redirect zonder sessie |
| `TestI18n` | Taal | i18n attributen aanwezig |
| `TestMobiel` | Mobiel | Geen overflow, knoppen groot genoeg |

## Tips

- De Mollie-redirect test submittet écht een form — zorg dat je een test-modus hebt in Mollie, of skip deze test in productie met `pytest -k "not mollie"`
- Voeg een `.env` toe met `BASE_URL=https://www.letsgetlost.fun` voor automatisch gebruik