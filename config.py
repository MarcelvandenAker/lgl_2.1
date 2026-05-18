# config.py

products = {
    "tier1": {
        "naam":           "Exploration Hour",
        "bedrag":         "1.99",
        "duur_uur":       1,
        "max_routes":     2,        # totaallimiet voor hele sessie
        "routes_per_uur": None,     # niet van toepassing op tier1
    },
    "tier2": {
        "naam":           "Discovery Day",
        "bedrag":         "2.99",
        "duur_uur":       24,
        "max_routes":     None,     # geen totaallimiet
        "routes_per_uur": 4,
    },
    "tier3": {
        "naam":           "City Week",
        "bedrag":         "4.99",
        "duur_uur":       7 * 24,
        "max_routes":     None,
        "routes_per_uur": 4,
    },
    "tier4": {
        "naam":           "Adventurous Month",
        "bedrag":         "7.99",
        "duur_uur":       30 * 24,
        "max_routes":     None,
        "routes_per_uur": 4,
    },
}