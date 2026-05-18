import os
import json
import logging
import random
import time
import requests
from typing import List, Tuple, Optional
from math import radians, sin, cos, sqrt, atan2
import urllib.parse
import re
from concurrent.futures import ThreadPoolExecutor
from mistralai import Mistral

logger = logging.getLogger(__name__)

# =====================================================
# IN-MEMORY POI CACHE
# =====================================================
_poi_cache: dict = {}
_POI_CACHE_TTL = 7200  # 2 uur

# =====================================================
# HERE API RETRY HELPER
# =====================================================

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

def _here_get(url: str, params: list | dict, timeout: int, max_retries: int = 2) -> requests.Response:
    """
    GET naar HERE API met exponentiële back-off bij timeout of 5xx/429.
    Gooit de laatste uitzondering als alle pogingen mislukken.
    """
    delay = 1.0
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if r.status_code in _RETRYABLE_STATUS and attempt < max_retries:
                logger.warning("HERE %s → HTTP %s, retry %s/%s na %.1fs",
                               url, r.status_code, attempt + 1, max_retries, delay)
                time.sleep(delay)
                delay *= 2
                continue
            r.raise_for_status()
            return r
        except requests.exceptions.Timeout as exc:
            last_exc = exc
            if attempt < max_retries:
                logger.warning("HERE %s timeout, retry %s/%s na %.1fs",
                               url, attempt + 1, max_retries, delay)
                time.sleep(delay)
                delay *= 2
            else:
                raise
    raise last_exc  # noqa — wordt nooit bereikt, maar appease type checkers

from dotenv import load_dotenv
load_dotenv()

MISTRAL_API_KEY = os.environ.get("MISTRAL_API_KEY")
HERE_API_KEY    = os.environ.get("HERE_API_KEY")

client = Mistral(api_key=MISTRAL_API_KEY)

TARGET_TOLERANCE_MIN  = 30
MAX_VALIDATOR_RETRIES = 5

# HERE-gevalideerde extensie voor te korte routes:
# als de finale route < SHORT_ROUTE_THRESHOLD * target is, proberen we
# tot MAX_HERE_EXTENSION_CALLS extra POIs uit de extension_pool toe te voegen,
# elk gevalideerd via een echte HERE-call.
SHORT_ROUTE_THRESHOLD     = 0.75   # < 75% van target = te kort
MAX_HERE_EXTENSION_CALLS  = 5      # max extra HERE-calls per route
EXTENSION_CANDIDATES_PER_ROUND = 3  # top-N kandidaten per ronde scoren op haversine
# Strakkere tolerantie voor HERE-extensie: we werken hier met echte HERE-tijden,
# geen haversine-schattingen, dus mogen we strenger zijn dan TARGET_TOLERANCE_MIN.
HERE_EXTENSION_TOLERANCE_MIN = 12
MAX_ROUTE_RETRIES     = 3

# =====================================================
# CONSTANTEN
# =====================================================

LANG_NAMES = {
    "en": "English", "nl": "Dutch", "de": "German",
    "fr": "French",  "es": "Spanish", "it": "Italian"
}

TRANSPORT_LABELS = {
    "pedestrian":      "walking route",
    "bicycle":         "cycling route",
    "publicTransport": "public transport route",
    "car":             "car route",
}

TRANSPORT_SPEEDS = {
    "pedestrian":      4.0,
    "bicycle":        13.0,
    "publicTransport": 20.0,
    "car":            30.0,
}

# Haversine geeft hemelsbrede afstand. Echte routes zijn langer door
# straten/obstakels. Detour-factor corrigeert haversine-schattingen
# zodat tuning realistischer is. Geijkt op stedelijke omgeving.
DETOUR_FACTOR = {
    "pedestrian":      1.35,
    "bicycle":         1.30,
    "publicTransport": 1.25,
    "car":             1.20,
}

# ── THEME_TO_QUERY ────────────────────────────────────────────────────────────
# Stuurt de HERE API. Korte, concrete zoektermen die HERE begrijpt.
# Elke term = een API-call, dus houd het beknopt (5-8 per thema).

THEME_TO_QUERY = {
    "Art Culture": ["gallery", "museum", "art", "exhibition"],
    "History": ["castle", "monument", "church", "historic", "mill",
                "heritage", "fortress", "tower", "abbey", "memorial"],
    "Architecture": ["landmark", "architecture", "bridge", "tower", "castle"],
    "Nature": ["park", "forest", "lake", "nature reserve", "beach"],
    "Food Drink": ["restaurant", "bar", "cafe", "market", "brewery"],
    "Special Monuments": ["monument", "memorial", "statue", "landmark", "heritage"],
    "Local Vibes": ["cafe", "bakery", "bar", "market", "library"],
    "Touristic Vibes": ["attraction", "landmark", "sight", "museum", "tour"],
    "Special Moments": ["park", "view", "rooftop", "waterfront", "scenic"],
    "Surprise Me": ["cafe", "museum", "monument", "park", "attraction"],
}
# ── Theme keywords ────────────────────────────────────────────────────────────
# Genest per concept, per taal (NL, EN, DE — FR/ES als bonus)
# Gebruik: filter_by_theme() flattent alle keywords automatisch.

THEME_KEYWORDS = {
    "Art Culture": {
        "museum":       ["museum", "musée", "museo", "museet"],
        "gallery":      ["gallery", "galerie", "galleria", "galería"],
        "art":          ["art", "kunst", "arte", "konst"],
        "culture":      ["culture", "cultuur", "kultur", "cultura"],
        "exhibition":   ["exhibition", "expositie", "ausstellung", "exposition", "exposición"],
    },
    "History": {
        "castle":       ["castle", "kasteel", "schloss", "burg", "château", "castillo"],
        "church":       ["church", "kerk", "kirche", "église", "iglesia", "chiesa"],
        "mill":         ["mill", "molen", "mühle", "moulin", "molino"],
        "townhall":     ["town hall", "stadhuis", "rathaus", "hôtel de ville", "ayuntamiento"],
        "gate":         ["gate", "poort", "tor", "porte"],
        "abbey":        ["abbey", "abdij", "abtei", "abbaye", "abadía"],
        "monastery":    ["monastery", "klooster", "kloster", "monastère", "monasterio"],
        "tower":        ["tower", "toren", "turm", "tour", "torre"],
        "fortress":     ["fortress", "vesting", "festung", "forteresse", "fortaleza", "fort"],
        "warehouse":    ["warehouse", "pakhuis", "speicher", "entrepôt"],
        "almshouse":    ["almshouse", "weeshuis", "armenhaus"],
        "chapel":       ["chapel", "kapel", "kapelle", "chapelle", "capilla"],
        "ruin":         ["ruin", "ruïne", "ruine"],
        "monument":     ["monument", "memorial", "denkmal", "mémorial", "monumento"],
        "heritage":     ["heritage", "erfgoed", "erbe", "patrimoine", "patrimonio"],
        "historic":     ["historic", "historisch", "historique", "histórico"],
        "synagogue":    ["synagogue", "synagoge", "synagoga"],
        "cemetery":     ["cemetery", "begraafplaats", "friedhof", "cimetière", "cementerio"],
        "bunker":       ["bunker"],
        "sluice":       ["sluice", "sluis", "schleuse"],
        "pumping":      ["pumping station", "gemaal"],
        "bridge":       ["bridge", "brug", "brücke", "pont", "puente"],
    },
    "Architecture": {
        "architecture": ["architecture", "architectuur", "architektur", "arquitectura"],
        "building":     ["building", "gebouw", "gebäude", "bâtiment", "edificio"],
        "landmark":     ["landmark", "bouwwerk"],
        "design":       ["design"],
        "bridge":       ["bridge", "brug", "brücke", "pont", "puente"],
        "harbour":      ["harbour", "harbor", "haven", "hafen", "port", "puerto"],
        "wall":         ["wall", "muur", "mauer", "mur", "muralla"],
        "square":       ["square", "plein", "platz", "place", "plaza"],
        "tower":        ["tower", "toren", "turm", "tour", "torre"],
        "castle":       ["castle", "kasteel", "schloss", "burg", "château", "castillo"],
        "church":       ["church", "kerk", "kirche", "église", "iglesia"],
    },
    "Nature": {
        "park":         ["park", "parc", "parque"],
        "forest":       ["forest", "bos", "wald", "forêt", "bosque"],
        "lake":         ["lake", "meer", "see", "lac", "lago"],
        "river":        ["river", "rivier", "fluss", "rivière", "río"],
        "nature":       ["nature", "natuur", "natur", "naturaleza"],
        "dune":         ["dune", "duin", "düne"],
        "heath":        ["heath", "heide", "lande"],
        "beach":        ["beach", "strand", "plage", "playa"],
        "sea":          ["sea", "zee", "mer", "mar"],
        "fen":          ["fen", "ven", "moor", "marais"],
        "wetland":      ["wetland", "moeras", "feuchtgebiet", "zone humide"],
        "waterfall":    ["waterfall", "waterval", "wasserfall", "cascade", "cascada"],
        "canal":        ["canal", "kanaal", "kanal"],
        "polder":       ["polder"],
        "mudflat":      ["mudflat", "wad", "watt"],
    },
    "Food Drink": {
        "restaurant":   ["restaurant", "restaurante"],
        "bar":          ["bar", "pub", "café"],
        "bakery":       ["bakery", "bakkerij", "bäckerei", "boulangerie", "panadería"],
        "market":       ["market", "markt", "marché", "mercado"],
        "brewery":      ["brewery", "brouwerij", "brauerei", "brasserie", "cervecería"],
        "winery":       ["winery", "wijnhuis", "weingut", "bodega"],
        "distillery":   ["distillery", "distilleerderij", "destillerie", "distillerie"],
        "fishmarket":   ["fish market", "vismarkt", "fischmarkt", "marché aux poissons"],
        "tearoom":      ["tearoom", "teestube", "salon de thé"],
        "foodhall":     ["food hall", "markthal"],
    },
    "Special Monuments": {
        "monument":     ["monument", "denkmal", "mémorial", "monumento"],
        "memorial":     ["memorial", "gedenkstätte", "mémorial"],
        "statue":       ["statue", "beeld", "skulptur", "estatua"],
        "landmark":     ["landmark", "bouwwerk"],
        "heritage":     ["heritage", "erfgoed", "erbe", "patrimoine", "patrimonio"],
    },
    "Local Vibes": {
        "cafe":         ["cafe", "café", "kaffee"],
        "bakery":       ["bakery", "bakkerij", "bäckerei", "boulangerie"],
        "bar":          ["bar", "pub"],
        "market":       ["market", "markt", "marché", "mercado"],
        "library":      ["library", "bibliotheek", "bibliothek", "bibliothèque", "biblioteca"],
        "square":       ["square", "plein", "platz", "place", "plaza"],
        "neighbourhood":["neighbourhood", "buurt", "kiez", "quartier", "barrio"],
    },
    "Touristic Vibes": {
        "attraction":   ["attraction", "attractie", "attraktion", "atracción"],
        "landmark":     ["landmark", "bouwwerk"],
        "sight":        ["sight", "bezienswaardigheid", "sehenswürdigkeit", "site touristique"],
        "tourist":      ["tourist", "toerist", "touriste", "turista"],
        "visitor":      ["visitor center", "informatiecentrum", "besucherzentrum"],
        "tour":         ["tour", "rondleiding", "führung"],
    },
    "Special Moments": {
        "park":         ["park", "parc", "parque"],
        "view":         ["view", "uitzicht", "aussicht", "vue", "vista"],
        "scenic":       ["scenic", "schilderachtig", "malerisch", "pittoresque"],
        "romantic":     ["romantic", "romantisch", "romantique", "romántico"],
        "sunset":       ["sunset", "zonsondergang", "sonnenuntergang", "coucher de soleil", "puesta de sol"],
        "rooftop":      ["rooftop", "dakterras"],
        "terrace":      ["terrace", "terras", "terrasse", "terraza"],
        "waterfront":   ["waterfront", "waterkant", "uferpromenade", "front de mer"],
    },
    "Surprise Me":      {},
}

# =====================================================
# HELPERS
# =====================================================

def parse_coords_from_string(s: str) -> Optional[Tuple[float, float]]:
    """Herken '52.75291, 5.12367' of '52.75291,5.12367' direct als coördinaten."""
    s = s.strip()
    match = re.match(r'^(-?\d+\.?\d*)\s*,\s*(-?\d+\.?\d*)$', s)
    if match:
        lat, lng = float(match.group(1)), float(match.group(2))
        if is_valid_coordinate(lat, lng):
            return lat, lng
    return None


def haversine(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    lat1, lon1 = a
    lat2, lon2 = b
    R = 6371.0
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    h = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return 2 * R * atan2(sqrt(h), sqrt(1 - h))

def sort_nearest_neighbor(start_ll: Tuple[float, float],
                          pois: List[dict],
                          end_ll: Tuple[float, float]) -> List[dict]:
    """Sorteert POIs met nearest-neighbor algoritme (haversine).
    Weegt afstand naar eindpunt mee zodat de route geleidelijk die kant op stuurt.
    Geen API calls."""
    if len(pois) <= 2:
        return pois
    remaining = list(pois)
    sorted_pois = []
    current = start_ll
    while remaining:
        nearest = min(remaining, key=lambda p: (
            haversine(current, (p["position"]["lat"], p["position"]["lng"])) +
            haversine((p["position"]["lat"], p["position"]["lng"]), end_ll)
        ))
        sorted_pois.append(nearest)
        remaining.remove(nearest)
        current = (nearest["position"]["lat"], nearest["position"]["lng"])
    return sorted_pois

def is_valid_coordinate(lat, lng) -> bool:
    if lat is None or lng is None:
        return False
    if abs(lat) < 0.0001 and abs(lng) < 0.0001:
        return False
    return -90 <= lat <= 90 and -180 <= lng <= 180


def here_geocode(q: str) -> Optional[Tuple[float, float]]:
    try:
        r = _here_get(
            "https://geocode.search.hereapi.com/v1/geocode",
            params={"q": q, "apikey": HERE_API_KEY},
            timeout=10
        )
        items = r.json().get("items", [])
        if not items:
            print(f"⚠️ Geocode: geen resultaten voor '{q}'")
            return None
        pos = items[0]["position"]
        lat, lng = pos.get("lat"), pos.get("lng")
        if not is_valid_coordinate(lat, lng):
            print(f"⚠️ Geocode gaf ongeldige coördinaat voor '{q}': {lat},{lng}")
            return None
        return lat, lng
    except Exception:
        logger.error("Geocode fout voor '%s'", q, exc_info=True)
        return None


def sanitize_pois(pois: List[dict]) -> List[dict]:
    cleaned = []
    for p in pois:
        pos = p.get("position", {})
        lat = pos.get("lat")
        lng = pos.get("lng")
        if not is_valid_coordinate(lat, lng):
            print(f"❌ Ongeldige coördinaat voor POI: {p.get('title', '?')} ({lat}, {lng})")
            continue
        if not p.get("address"):
            print(f"❌ POI zonder adres: {p.get('title', '?')}")
            continue
        cleaned.append(p)
    print(f"✔️ POI sanity filter: {len(cleaned)}/{len(pois)} POIs behouden")
    return cleaned

# =====================================================
# HERE DISCOVER
# =====================================================

def here_discover_dynamic(lat: float, lng: float, theme: str,
                          limit: int = 20, transport_mode: str = "pedestrian",
                          target_duration_min: int = 60) -> List[dict]:
    """
    Geoptimaliseerde multi-query POI discover.

    Optimalisaties:
    1. Parallelle queries per radius (ThreadPoolExecutor)
    2. Dynamische radii: grote stad = max 2 radii, kleine stad = max 4
    3. Vroeg stoppen zodra threshold gehaald is
    4. Per-query cache op (lat, lng, query, radius) — POI-niveau caching
    """
    queries = THEME_TO_QUERY.get(theme, ["poi"])
    threshold = limit * 3
    collected = {}

    speed = {"pedestrian": 4.0, "bicycle": 13.0, "publicTransport": 20.0, "car": 30.0}.get(transport_mode, 4.0)
    max_km = (target_duration_min / 60.0 * speed) / 2.0
    max_radius = min(int(max_km * 1000), 8000)

    radii_all = [1000, 2500, max(3500, max_radius)]

    print(f"\n→ Thema: {theme} | Queries: {queries} | max_radius={max_radius}m")

    now = time.time()

    def _fetch(query: str, radius: int) -> List[dict]:
        cache_key = (round(lat, 3), round(lng, 3), query, radius)
        if cache_key in _poi_cache:
            ts, cached = _poi_cache[cache_key]
            if now - ts < _POI_CACHE_TTL:
                print(f"[DISCOVER] Cache hit: q='{query}' r={radius}m ({len(cached)} POIs)")
                return cached
        try:
            resp = requests.get(
                "https://discover.search.hereapi.com/v1/discover",
                params={"in": f"circle:{lat},{lng};r={radius}",
                        "limit": limit, "q": query, "apikey": HERE_API_KEY},
                timeout=10
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
            _poi_cache[cache_key] = (now, items)
            return items
        except Exception:
            logger.warning("[DISCOVER] Fout q='%s' r=%s", query, radius, exc_info=True)
            return []

    for idx, radius in enumerate(radii_all):

        if idx == 1 and len(collected) >= threshold // 2:
            print(f"[DISCOVER] Grote stad gedetecteerd ({len(collected)} POIs bij r=1000m) → stop na r=2500m")
            pass
        if idx == 2 and len(collected) >= threshold // 2:
            print(f"[DISCOVER] Genoeg POIs — sla r={radius}m over")
            break

        with ThreadPoolExecutor(max_workers=min(len(queries), 5)) as executor:
            futures = {executor.submit(_fetch, q, radius): q for q in queries}
            for future in futures:
                items = future.result()
                for i in items:
                    poi_lat = i.get("position", {}).get("lat")
                    poi_lng = i.get("position", {}).get("lng")
                    if not is_valid_coordinate(poi_lat, poi_lng):
                        continue
                    key = (round(poi_lat, 5), round(poi_lng, 5))
                    if key not in collected:
                        collected[key] = {
                            "title": i.get("title", ""),
                            "address": i.get("address", {}).get("label", ""),
                            "position": {"lat": poi_lat, "lng": poi_lng},
                            "categories": i.get("categories", []),
                            "openingHours": i.get("openingHours", []),
                            "references": i.get("references", []),
                            "contacts": i.get("contacts", []),
                        }

        print(f"[DISCOVER] r={radius}m → {len(collected)} unieke POIs totaal")

        if len(collected) >= threshold:
            print(f"[DISCOVER] Threshold gehaald — stop")
            break

    if len(collected) == 0:
        raise RuntimeError("Geen POIs gevonden voor dit thema.")

    print(f"[DISCOVER] Totaal unieke POIs: {len(collected)}")
    return list(collected.values())

# =====================================================
# ROUTING
# =====================================================

def apply_micro_offset_if_needed(origin, destination):
    lat_o, lon_o = origin
    lat_d, lon_d = destination
    if abs(lat_o - lat_d) < 1e-7 and abs(lon_o - lon_d) < 1e-7:
        lat_d += 0.00005
    return (lat_d, lon_d)


def here_route(waypoints: List[Tuple[float, float]], mode: str) -> Tuple[dict, float, float]:
    """
    Berekent route via HERE Routing API.
    Returns: (raw_data, distance_km, duration_min)
    """
    if len(waypoints) < 2:
        raise ValueError("Minimaal twee waypoints nodig.")

    mode_map = {
        "publicTransport": "pedestrian",
        "pedestrian":      "pedestrian",
        "bicycle":         "bicycle",
        "bike":            "bicycle",
        "car":             "car",
    }
    transport_mode = mode_map.get(mode, "pedestrian")

    origin      = waypoints[0]
    destination = apply_micro_offset_if_needed(origin, waypoints[-1])

    cleaned = [origin]
    for lat, lng in waypoints[1:-1]:
        if not is_valid_coordinate(lat, lng):
            continue
        if haversine(cleaned[-1], (lat, lng)) < 0.002:
            continue
        cleaned.append((lat, lng))
    cleaned.append(destination)
    waypoints = cleaned

    params = [
        ("transportMode", transport_mode),
        ("routingMode",   "fast"),
        ("apikey",        HERE_API_KEY),
        ("return",        "summary,polyline"),
        ("origin",        f"{waypoints[0][0]},{waypoints[0][1]}"),
        ("destination",   f"{waypoints[-1][0]},{waypoints[-1][1]}"),
    ]
    for lat, lng in waypoints[1:-1]:
        params.append(("via", f"{lat},{lng}"))

    try:
        r      = _here_get("https://router.hereapi.com/v8/routes", params=params, timeout=15)
        data   = r.json()
        routes = data.get("routes", [])
        if not routes or not routes[0].get("sections"):
            raise ValueError("HERE gaf geen routes terug.")
        sections = routes[0]["sections"]
        total_m  = sum(s["summary"]["length"]   for s in sections)
        total_s  = sum(s["summary"]["duration"] for s in sections)

        if total_m == 0 or total_s == 0:
            raise ValueError("Route ongeldig (0m / 0s).")

        dist_km = total_m / 1000.0
        if transport_mode == "pedestrian":
            dur_min = total_s / 60.0 * 0.80
        elif transport_mode == "bicycle":
            dur_min = total_s / 60.0 * 0.90
        else:
            dur_min = total_s / 60.0

        print(f"[ROUTE] {dist_km:.2f}km → {dur_min:.1f}min (mode={transport_mode})")
        return data, dist_km, dur_min

    except Exception:
        logger.warning("[ROUTE] HERE fout — fallback haversine", exc_info=True)
        total_km = sum(haversine(waypoints[i], waypoints[i + 1]) for i in range(len(waypoints) - 1))
        speed    = TRANSPORT_SPEEDS.get(mode, 4.0)
        dur_min  = (total_km / speed) * 60.0
        print(f"[ROUTE] Fallback: {total_km:.2f}km → {dur_min:.1f}min")
        return {}, total_km, dur_min

# =====================================================
# FILTERS & CLUSTERING
# =====================================================

def filter_by_theme(pois: List[dict], theme: str) -> List[dict]:
    concepts = THEME_KEYWORDS.get(theme, {})
    if not concepts:
        return pois

    # Flatten alle keywords uit alle concepten
    all_keywords = [kw for keywords in concepts.values() for kw in keywords]

    def normalize(s: str) -> str:
        return s.lower().replace("-", " ").replace("–", " ")

    filtered = []
    for p in pois:
        text = normalize(p.get("title", "") + " " + p.get("address", ""))
        cats_text = normalize(" ".join(c.get("name", "") for c in p.get("categories", [])))

        for k in all_keywords:
            if normalize(k) in text or normalize(k) in cats_text:
                filtered.append(p)
                break

    min_required = min(4, len(pois) // 2)
    keep = filtered if len(filtered) >= min_required else pois
    print(f"→ Themafilter '{theme}': {len(keep)}/{len(pois)} POIs behouden")
    return keep


# ── 3. cluster_pois ───────────────────────────────────────────────────────────
# Hard cap voor fiets ook verlaagd naar 5 km

def cluster_pois(start_ll: Tuple[float, float],
                 pois: List[dict],
                 min_required: int = 5,
                 transport_mode: str = "pedestrian",
                 target_duration_min: int = 60) -> List[dict]:
    """Selecteer POIs binnen een cluster-radius rond het startpunt.

    Cluster-radius is strenger dan de geo-filter radius: de diameter van
    het POI-gebied moet passen binnen het loop/fiets-budget. Voor 60min
    lopen → diameter ~2.6km → radius ~1.3km.
    """
    if not pois:
        return []

    speeds  = {"pedestrian": 4.5, "bicycle": 13.0,
               "publicTransport": 25.0, "car": 30.0}
    # Strengere divisor dan dynamic_radius_km: cluster moet compacter zijn
    # dan het geo-filter, anders liggen POIs te ver uit elkaar voor de route.
    divisor = {"pedestrian": 3.5, "bicycle": 4.5,
               "publicTransport": 4.0, "car": 3.5}.get(transport_mode, 3.5)
    speed   = speeds.get(transport_mode, 4.5)
    dynamic_radius = (target_duration_min / 60.0 * speed) / divisor

    hard_limits = {"pedestrian": 2.0, "bicycle": 4.0,
                   "publicTransport": 6.0, "car": 10.0}
    radius = min(dynamic_radius, hard_limits.get(transport_mode, 2.0))

    enriched = sorted(
        [(haversine(start_ll,
            (p["position"]["lat"], p["position"]["lng"])), p) for p in pois],
        key=lambda x: x[0]
    )

    cluster = [p for d, p in enriched if d <= radius]

    if len(cluster) < min_required:
        for d, p in enriched:
            if p not in cluster:
                cluster.append(p)
            if len(cluster) >= min_required:
                break

    print(f"[CLUSTER] {len(cluster)}/{len(pois)} POIs "
          f"(radius={radius:.2f}km, mode={transport_mode}, "
          f"target={target_duration_min}min)")
    return cluster


# ── diversify_pois ────────────────────────────────────────────────────────────

def diversify_pois(pois: List[dict], max_per_type: int = 4) -> List[dict]:
    if not pois:
        return []

    # Bij kleine pool: alleen shufflen, niet afsnoeren
    if len(pois) <= 8:
        shuffled = pois[:]
        random.shuffle(shuffled)
        return shuffled

    type_map = {}
    for p in pois:
        cats = p.get("categories", [])
        cat = cats[0].get("name", "unknown") if cats else "unknown"
        type_map.setdefault(cat, []).append(p)

    if len(type_map) == 1:
        shuffled = pois[:]
        random.shuffle(shuffled)
        return shuffled

    result = []
    for items in type_map.values():
        items_shuffled = items[:]
        random.shuffle(items_shuffled)
        result.extend(items_shuffled[:max_per_type])

    # Fallback: als diversificatie te streng knipte, geef originele pool terug
    return result if len(result) >= 4 else pois

def remove_outlier_pois(pois: List[dict], start_ll: Tuple[float, float],
                        max_factor: float = 2.0,
                        transport_mode: str = "pedestrian",
                        target_duration_min: int = 60) -> List[dict]:
    """Verwijder POIs die geografisch ver buiten de groep liggen.
    Combineert twee checks:
    1. Afstand tot startpunt (mediaan-based)
    2. Afstand tot zwaartepunt van de groep (cohesie-check)
       — pakt uitschieters die wel dicht bij start liggen maar ver van de groep.

    Skipt bij kleine sets: outlier-detectie heeft geen statistische zin
    onder de 8 POIs.
    """
    if len(pois) < 8:
        return pois

    # Zwaartepunt van de groep
    center_lat = sum(p["position"]["lat"] for p in pois) / len(pois)
    center_lng = sum(p["position"]["lng"] for p in pois) / len(pois)
    center_ll  = (center_lat, center_lng)

    # Afstand tot startpunt (check 1)
    dist_to_start  = [haversine(start_ll,  (p["position"]["lat"], p["position"]["lng"])) for p in pois]
    median_start   = sorted(dist_to_start)[len(dist_to_start) // 2]

    # Afstand tot zwaartepunt (check 2)
    dist_to_center = [haversine(center_ll, (p["position"]["lat"], p["position"]["lng"])) for p in pois]
    median_center  = sorted(dist_to_center)[len(dist_to_center) // 2]

    # Basis-factor per modus, schaalt op met doelduur (langer = toleranter)
    base_factor = {"pedestrian": 1.8, "bicycle": 2.2,
                   "publicTransport": 2.5, "car": 3.0}.get(transport_mode, 2.0)
    duration_bonus = max(0, (target_duration_min - 60) / 60.0) * 0.5
    mode_factor = base_factor + duration_bonus

    filtered = [
        p for p, ds, dc in zip(pois, dist_to_start, dist_to_center)
        if ds <= median_start * mode_factor
           and dc <= median_center * mode_factor
    ]

    if len(filtered) >= 5:
        removed = len(pois) - len(filtered)
        if removed > 0:
            print(f"[OUTLIER] {removed} POIs verwijderd "
                  f"(start mediaan={median_start:.1f}km, "
                  f"groep mediaan={median_center:.1f}km, "
                  f"factor={mode_factor:.2f})")
        return filtered
    return pois

def dynamic_radius_km(target_duration_min: int,
                      transport_mode: str = "pedestrian") -> float:
    speeds = {"pedestrian": 4.5, "bicycle": 13.0,
              "publicTransport": 25.0, "car": 30.0}
    # Fiets en OV: gebruik /3 zodat stops niet te ver uit elkaar liggen
    # Lopen en auto: /2 is prima
    divisor = {"pedestrian": 2.0, "bicycle": 3.5,
                "publicTransport": 3.0, "car": 2.5}.get(transport_mode, 2.0)

    speed  = speeds.get(transport_mode, 4.5)
    radius = (target_duration_min / 60.0 * speed) / divisor

    limits = {"pedestrian": (1.0, 5.0), "bicycle": (1.5, 5.0),
              "publicTransport": (2.0, 10.0), "car": (3.0, 20.0)}
    lo, hi = limits.get(transport_mode, (1.0, 5.0))
    return round(max(lo, min(radius, hi)), 2)


# ── 2. enforce_hard_geographic_filter ────────────────────────────────────────
# Hard cap fiets: dynamisch op basis van doelduur (max 12km)

def enforce_hard_geographic_filter(start_ll, pois,
                                   target_duration_min, transport_mode) -> List[dict]:
    radius = dynamic_radius_km(target_duration_min, transport_mode)
    bicycle_max = round(min(12.0, (target_duration_min / 60.0 * 13.0) / 2.5), 1)
    max_limits = {"pedestrian": 5.0, "bicycle": bicycle_max,
                  "publicTransport": 10.0, "car": 20.0}
    max_radius = max_limits.get(transport_mode, 5.0)

    print(f"🌐 Geografische filter: start {radius}km (max {max_radius}km)")

    while radius <= max_radius:
        filtered = [p for p in pois
                    if haversine(start_ll,
                        (p["position"]["lat"], p["position"]["lng"])) <= radius]
        print(f"→ Radius {radius:.1f}km → {len(filtered)} POIs")
        if len(filtered) >= 4:
            return filtered
        radius = min(radius * 1.5, max_radius + 0.1)

    print("⚠️ Geografische filter: te weinig POIs — geef alles terug")
    return pois

# =====================================================
# AI SELECTIE
# =====================================================

def ai_select_pois(theme: str, pois: List[dict], creative_request: str,
                   transport_mode: str = "pedestrian") -> List[dict]:
    """
    Laat Mistral de beste POI-combinatie kiezen op basis van thema, creative_request
    en transportmodus. Prompt stuurt op dramaturgie: opening, contrast, hidden gem,
    climax en afsluiting. Fallback: score-based met lichte willekeur.
    """

    def score_based_fallback() -> List[dict]:
        concepts = THEME_KEYWORDS.get(theme, {})
        keywords = [kw for kws in concepts.values() for kw in kws] if isinstance(concepts, dict) else []

        def score(p: dict) -> float:
            text = (p.get("title", "") + " " + p.get("address", "") + " " +
                    " ".join(c.get("name", "") for c in p.get("categories", []))).lower()
            s = sum(3 for k in keywords if k.lower() in text)
            if creative_request:
                s += sum(2 for w in creative_request.lower().split() if w in text)
            if p.get("openingHours"): s += 1
            if p.get("references"):   s += 1
            s += random.uniform(0, 1.5)
            return s

        scored = sorted(pois, key=score, reverse=True)
        return scored[:8]

    # Bouw kandidatenlijst: dedupe op titel vóór prompt (Mistral-tokens besparen),
    # daarna max 20 en shuffle zodat volgorde selectie niet stuurt
    seen_titles: set[str] = set()
    deduped = []
    for p in pois:
        t = p.get("title", "")
        if t and t not in seen_titles:
            seen_titles.add(t)
            deduped.append(p)
    if len(deduped) < len(pois):
        print(f"[MISTRAL POI SELECT] Dedupe: {len(pois)} → {len(deduped)} POIs")
    candidates = deduped[:20] if len(deduped) > 20 else deduped[:]
    random.shuffle(candidates)

    poi_list_text = "\n".join(
        f"- {p['title']} [{p.get('categories', [{}])[0].get('name', '?')}]"
        for p in candidates
    )

    # Correcte transportmodus meegeven (was hardcoded "pedestrian")
    transport_label = TRANSPORT_LABELS.get(transport_mode, "walking route")

    prompt = f"""You are an expert urban explorer who designs memorable city routes.

    City route type: {transport_label}
    Theme: {theme}
    {f'Special user request: {creative_request}' if creative_request else ''}

    From the list below, select 6 to 8 stops that together form a route with clear dramatic structure:
    - STRONG OPENING: a place that immediately sets the mood and pulls you in
    - CONTRAST: alternate between lively/busy and quiet/hidden spots along the way
    - HIDDEN GEM: at least one lesser-known place most tourists or locals would walk past
    - CLIMAX: the most special or surprising stop — place it roughly in the middle or near the end
    - SATISFYING CLOSE: a spot where you naturally want to linger, reflect, or grab a drink

    Do NOT just pick the most obvious or highest-rated places.
    Favour unexpected combinations that tell a coherent story together.
    For a {transport_label}, consider that stops can be further apart than on a walking route.

    Available POIs:
    {poi_list_text}

    Respond ONLY with a JSON array of place names from the list above, in visit order.
    Do NOT include the labels STRONG OPENING, CONTRAST, HIDDEN GEM, CLIMAX or SATISFYING CLOSE in your response.
    Do NOT add categories, annotations or any extra text to the titles.
    Each title must appear EXACTLY ONCE — no duplicates.
    Example: ["Café de Hoek", "City Hall", "Museum Prinsenhof"]"""

    try:
        response = client.chat.complete(
            model="mistral-small-latest",
            temperature=0.9,
            messages=[{"role": "user", "content": prompt}]
        )
        raw = response.choices[0].message.content.strip()
        print(f"[MISTRAL POI SELECT] Raw: {raw[:200]}")

        clean = re.sub(r'^```json\s*|^```\s*|```$', '', raw, flags=re.MULTILINE).strip()
        chosen_titles = json.loads(clean)

        if not isinstance(chosen_titles, list) or len(chosen_titles) < 2:
            raise ValueError("Te weinig POIs gekozen door Mistral")

        # Strip annotaties die Mistral soms toevoegt, bv. "Café X [Historisch]"
        chosen_titles = [re.sub(r'\s*\[.*?\]', '', t).strip() for t in chosen_titles]

        # Dedupliceer — Mistral geeft soms dezelfde titel twee keer
        seen = set()
        chosen_titles = [t for t in chosen_titles if t not in seen and not seen.add(t)]

        title_to_poi = {p["title"]: p for p in candidates}
        selected = [title_to_poi[t] for t in chosen_titles if t in title_to_poi]

        if len(selected) < 3:
            print(f"[MISTRAL POI SELECT] Slechts {len(selected)} matches — fallback")
            return score_based_fallback()

        print(f"[MISTRAL POI SELECT] {len(selected)} POIs: {[p['title'] for p in selected]}")
        return selected

    except Exception:
        logger.warning("[MISTRAL POI SELECT] Fout — fallback naar score-based", exc_info=True)
        return score_based_fallback()


def genereer_poi_beschrijvingen(
    pois: List[dict],
    theme: str,
    city: str,
    lang: str = "en"
) -> tuple[List[dict], dict]:

    language  = LANG_NAMES.get(lang, "English")
    poi_namen = [p["title"] for p in pois]

    prompt = f"""You are a knowledgeable travel guide writing short stop descriptions for a {theme} route in {city}.
For each of the following stops, write exactly ONE sentence (max 25 words) that captures why this place is interesting from a tourist perspective.
Be specific, vivid and informative — mention history, atmosphere, or a unique fact if possible.
Write in {language}.

Stops:
{chr(10).join(f'{i+1}. {name}' for i, name in enumerate(poi_namen))}

Respond ONLY with a valid JSON array of strings, one per stop, in the same order.
IMPORTANT: Do NOT use double quotes inside the descriptions — rephrase to avoid them entirely.
Example: ["Description of stop 1.", "Description of stop 2."]"""

    leeg_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    try:
        response = client.chat.complete(
            model="mistral-small-latest",
            temperature=0.8,
            messages=[{"role": "user", "content": prompt}]
        )
        usage = {
            "prompt_tokens":     response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens":      response.usage.total_tokens,
        }
        raw = response.choices[0].message.content.strip()
        raw = re.sub(r'^```json\s*|^```\s*|```$', '', raw, flags=re.MULTILINE).strip()

        logger.debug("[POI DESC] Raw na cleanup:\n%s", raw)

        # Primaire parse
        try:
            descriptions = json.loads(raw)
        except json.JSONDecodeError:
            # Fallback: trek strings eruit met regex
            logger.warning("[POI DESC] JSON parse mislukt — regex fallback")
            descriptions = re.findall(r'"((?:[^"\\]|\\.)*)"', raw)
            print(f"[POI DESC] Regex fallback: {len(descriptions)} beschrijvingen gevonden")

        if isinstance(descriptions, list) and len(descriptions) >= len(pois):
            for poi, desc in zip(pois, descriptions):
                poi["beschrijving"] = desc
        elif isinstance(descriptions, list) and 0 < len(descriptions) < len(pois):
            # Gedeeltelijk bruikbaar — vul wat we hebben in
            print(f"⚠️ Verwacht {len(pois)} beschrijvingen, kreeg {len(descriptions)} — gedeeltelijk toegepast")
            for poi, desc in zip(pois, descriptions):
                poi["beschrijving"] = desc
        else:
            print(f"⚠️ Geen bruikbare beschrijvingen — POIs zonder beschrijving")

        return pois, usage

    except Exception:
        logger.warning("POI beschrijvingen mislukt", exc_info=True)
        return pois, leeg_usage

# =====================================================
# VALIDATOR & TUNING
# =====================================================

def find_most_expensive_poi(start_ll, selected, end_ll, transport_mode) -> int:
    """Verwijder de POI die de route het meest verlengt — via haversine schatting (geen API calls)."""
    if not selected:
        return -1

    speed  = TRANSPORT_SPEEDS.get(transport_mode, 4.0)
    detour = DETOUR_FACTOR.get(transport_mode, 1.3)

    def route_dur(pois):
        pts = [start_ll] + [(p["position"]["lat"], p["position"]["lng"]) for p in pois] + [end_ll]
        km  = sum(haversine(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) * detour
        return (km / speed) * 60.0

    full_dur = route_dur(selected)
    savings  = [(full_dur - route_dur(selected[:i] + selected[i + 1:]), i) for i in range(len(selected))]
    best_saving, worst_idx = max(savings)

    if worst_idx >= 0:
        print(f"✂️ Duurste POI: '{selected[worst_idx]['title']}' (besparing {best_saving:.0f}min)")
    return worst_idx


def find_extension_poi(selected, remaining, min_extension_km=0.5) -> Optional[dict]:
    last_ll = (selected[-1]["position"]["lat"], selected[-1]["position"]["lng"])
    candidates = [p for p in remaining
                  if haversine(last_ll, (p["position"]["lat"], p["position"]["lng"])) >= min_extension_km]
    if not candidates:
        return remaining[0] if remaining else None
    return min(candidates, key=lambda p: haversine(last_ll, (p["position"]["lat"], p["position"]["lng"])))


def extend_route_with_here(start_ll, end_ll, selected, candidates_pool,
                           current_dur_min, target_duration_min, transport_mode,
                           max_calls=MAX_HERE_EXTENSION_CALLS,
                           candidates_per_round=EXTENSION_CANDIDATES_PER_ROUND):
    """Voegt POIs toe aan een te korte route, gevalideerd met echte HERE-calls.

    Strategie per ronde:
    1. Scoor alle pool-POIs op haversine-afstand tot bestaande route (voorkeur:
       POIs die ~ideale extra afstand toevoegen, niet te dicht/ver)
    2. Pak top-N kandidaten
    3. Voor elke kandidaat: één HERE-call met die POI ingevoegd op beste positie
    4. Kies de kandidaat die het dichtst bij target_duration_min uitkomt
    5. Voeg toe als 'ie binnen tolerantie valt of een verbetering is
    6. Stop bij budget bereikt of binnen tolerantie

    Returns: (selected, final_dur_min, final_dist_km, final_route_data, calls_used)
    """
    speed         = TRANSPORT_SPEEDS.get(transport_mode, 4.0)
    detour        = DETOUR_FACTOR.get(transport_mode, 1.3)
    safe_end      = end_ll if end_ll else start_ll
    calls_used    = 0
    best_dur_min  = current_dur_min
    best_dist_km  = None
    best_data     = None
    last_dur_min  = current_dur_min

    print(f"[HERE-EXT] start: route={current_dur_min:.0f}min, "
          f"target={target_duration_min}min, pool={len(candidates_pool)}")

    # ── Geo-radius: haversine() returnt km (R=6371.0) ──
    # Extensie mag max 1.5x zo ver gaan als de geselecteerde POIs al reiken.
    # Minimum 3km voor kleine/dichte routes.
    _sel_lls = [(p["position"]["lat"], p["position"]["lng"]) for p in selected]
    _sel_spread = max(haversine(start_ll, ll) for ll in _sel_lls) if _sel_lls else 3.0
    _fixed_max_ext_radius = max(_sel_spread * 1.5, 3.0)  # in km
    print(f"[HERE-EXT] geo-radius: sel_spread={_sel_spread:.2f}km max_ext={_fixed_max_ext_radius:.2f}km")

    while calls_used < max_calls:
        diff = target_duration_min - last_dur_min  # positief = nog te kort
        if diff <= HERE_EXTENSION_TOLERANCE_MIN:
            print(f"[HERE-EXT] binnen tolerantie ({last_dur_min:.0f}min, "
                  f"{diff:+.0f} van doel), stop")
            break

        remaining = [p for p in candidates_pool if p not in selected]
        if not remaining:
            print(f"[HERE-EXT] pool leeg, stop")
            break

        # ── Geo-filter op vaste radius t.o.v. startpunt ──
        geo_filtered = []
        for p in remaining:
            p_ll = (p["position"]["lat"], p["position"]["lng"])
            dist_to_start = haversine(start_ll, p_ll)
            if dist_to_start <= _fixed_max_ext_radius:
                geo_filtered.append(p)
            else:
                print(f"[HERE-EXT] skip '{p['title'][:30]}' — te ver van start "
                      f"({dist_to_start:.2f}km > {_fixed_max_ext_radius:.2f}km)")
        remaining = geo_filtered

        if not remaining:
            print(f"[HERE-EXT] alle kandidaten buiten geo-radius, stop")
            break

        # Schat per kandidaat haversine-extensie als 'ie aan de route wordt geplakt
        # (heel ruwe pre-filter — sorteer op haversine-impact, kies top-N)
        last_ll = (selected[-1]["position"]["lat"], selected[-1]["position"]["lng"])
        ideal_extra_km = (diff / 60.0) * speed / detour  # hemelsbreed equivalent

        scored = []
        for p in remaining:
            p_ll = (p["position"]["lat"], p["position"]["lng"])
            # Detour van invoegen: afstand last → POI → terug naar einde
            extra_haversine = (haversine(last_ll, p_ll)
                               + haversine(p_ll, safe_end)
                               - haversine(last_ll, safe_end))
            # Score: hoe dicht bij ideale extra afstand?
            score = abs(extra_haversine - ideal_extra_km)
            scored.append((score, extra_haversine, p))
        scored.sort(key=lambda x: x[0])
        top_candidates = scored[:candidates_per_round]

        # Test elke kandidaat met echte HERE-call
        round_best = None  # (diff, dur_min, dist_km, data, poi, insert_idx)
        for score, extra_h, poi in top_candidates:
            if calls_used >= max_calls:
                break

            # Vind beste invoegpositie (probeer alleen "aan het eind" om calls te sparen;
            # nearest-neighbor sorteert het later toch)
            test_pois = selected + [poi]
            test_pois_sorted = sort_nearest_neighbor(start_ll, test_pois, safe_end)
            wp = ([start_ll]
                  + [(p["position"]["lat"], p["position"]["lng"]) for p in test_pois_sorted]
                  + [safe_end])

            try:
                data, dist_km, dur_min = here_route(wp, transport_mode)
                calls_used += 1
                test_diff = abs(dur_min - target_duration_min)
                print(f"[HERE-EXT] +'{poi['title'][:30]}' → {dur_min:.0f}min "
                      f"(diff={dur_min - target_duration_min:+.0f}, call {calls_used}/{max_calls})")

                if round_best is None or test_diff < round_best[0]:
                    round_best = (test_diff, dur_min, dist_km, data, poi, test_pois_sorted)
            except Exception as e:
                logger.warning("HERE-call mislukt voor kandidaat '%s': %s", poi.get("title"), e)
                calls_used += 1
                continue

        if round_best is None:
            print(f"[HERE-EXT] geen kandidaat slaagde, stop")
            break

        # Beste kandidaat van deze ronde toevoegen — alleen als 'ie écht beter is
        cand_diff, cand_dur, cand_dist, cand_data, cand_poi, cand_sorted = round_best
        current_diff_to_target = abs(last_dur_min - target_duration_min)

        if cand_diff < current_diff_to_target:
            selected[:] = cand_sorted
            last_dur_min = cand_dur
            best_dur_min = cand_dur
            best_dist_km = cand_dist
            best_data    = cand_data
            print(f"[HERE-EXT] toegevoegd: '{cand_poi['title'][:30]}' "
                  f"→ route nu {cand_dur:.0f}min")

            if cand_diff <= HERE_EXTENSION_TOLERANCE_MIN:
                print(f"[HERE-EXT] doel bereikt, stop")
                break
        else:
            print(f"[HERE-EXT] geen kandidaat verbetert route, stop")
            break

    if best_dist_km is None:
        # Geen succesvolle uitbreiding — caller moet originele waardes houden
        return selected, current_dur_min, None, None, calls_used

    return selected, best_dur_min, best_dist_km, best_data, calls_used


def validate_and_tune_route(start_ll, end_ll, all_pois, selected,
                            transport_mode, target_duration_min,
                            extension_pool: Optional[List[dict]] = None):
    """
    Tunt de POI-selectie met haversine-schattingen (geen API-calls in de loop).
    Roept here_route precies één keer aan voor de definitieve waypoints.
    Geeft een 5-tuple terug: (waypoints, selected, dist_km, dur_min, route_data).

    extension_pool: bredere pool om uit te putten bij verlengen. Default = all_pois.
                    Geef hier de pool vóór cluster/outlier filter mee voor
                    betere tuning bij korte routes.
    """
    speed  = TRANSPORT_SPEEDS.get(transport_mode, 4.0)
    detour = DETOUR_FACTOR.get(transport_mode, 1.3)
    safe_end = end_ll if end_ll else start_ll
    pool = extension_pool if extension_pool is not None else all_pois

    def estimate_duration(pois: List[dict]) -> float:
        pts = ([start_ll]
               + [(p["position"]["lat"], p["position"]["lng"]) for p in pois]
               + [safe_end])
        km = sum(haversine(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) * detour
        return (km / speed) * 60.0

    best_selected: Optional[List[dict]] = None
    best_diff = float("inf")

    for attempt in range(MAX_VALIDATOR_RETRIES):
        if len(selected) < 2:
            logger.warning("⚠️ Te weinig POIs voor tuning.")
            break

        dur_min = estimate_duration(selected)
        diff    = dur_min - target_duration_min

        logger.debug("→ Tuning poging %s: %s POIs | ~%.0fmin (doel %s±%smin)",
                     attempt + 1, len(selected), dur_min,
                     target_duration_min, TARGET_TOLERANCE_MIN)

        if abs(diff) < best_diff:
            best_diff     = abs(diff)
            best_selected = list(selected)

        if abs(diff) <= TARGET_TOLERANCE_MIN:
            logger.debug("✅ Binnen tijdsdoel (haversine).")
            break

        if diff > TARGET_TOLERANCE_MIN:
            if len(selected) > 2:
                idx = find_most_expensive_poi(start_ll, selected, safe_end, transport_mode)
                if idx >= 0:
                    logger.debug("✂️ Verwijder: '%s'", selected[idx]["title"])
                    selected.pop(idx)
                else:
                    break
            else:
                break
        else:
            # Put uit de bredere pool, niet alleen uit all_pois
            remaining = [p for p in pool if p not in selected]
            ext = find_extension_poi(selected, remaining)
            if ext:
                logger.debug("➕ Voeg toe: '%s' (pool=%s)", ext["title"], len(pool))
                selected.append(ext)
            else:
                break

    if not best_selected:
        return None

    # ← NIEUW: sorteer POIs geografisch voor logische route
    best_selected = sort_nearest_neighbor(start_ll, best_selected, safe_end)

    # Één HERE Routing API-call voor de definitieve waypoints
    wp = ([start_ll]
          + [(p["position"]["lat"], p["position"]["lng"]) for p in best_selected]
          + [safe_end])
    try:
        route_data, dist_km, dur_min = here_route(wp, transport_mode)
    except Exception:
        logger.warning("HERE routing mislukt — fallback haversine", exc_info=True)
        pts     = [start_ll] + [(p["position"]["lat"], p["position"]["lng"]) for p in best_selected] + [safe_end]
        dist_km = sum(haversine(pts[i], pts[i + 1]) for i in range(len(pts) - 1)) * detour
        dur_min = (dist_km / speed) * 60.0
        route_data = {}

    # ── HERE-gevalideerde extensie bij te korte routes ─────────────
    # Als de echte route te kort is én er zijn POIs over in de pool,
    # voegen we POIs toe met echte HERE-validatie (max 5 calls).
    short_threshold = SHORT_ROUTE_THRESHOLD * target_duration_min
    if dur_min < short_threshold and route_data:
        unused = [p for p in pool if p not in best_selected]
        if unused:
            print(f"[ROUTE] te kort: {dur_min:.0f}min < {short_threshold:.0f}min "
                  f"({len(unused)} POIs in pool over) — extensie starten")
            best_selected, dur_min, new_dist, new_data, calls = extend_route_with_here(
                start_ll, end_ll, best_selected, unused,
                dur_min, target_duration_min, transport_mode
            )
            if new_dist is not None:
                # Update wp, dist_km, route_data alleen als extensie succesvol was
                wp = ([start_ll]
                      + [(p["position"]["lat"], p["position"]["lng"]) for p in best_selected]
                      + [safe_end])
                dist_km    = new_dist
                route_data = new_data
                print(f"[ROUTE] na extensie: {len(best_selected)} POIs | "
                      f"{dist_km:.2f}km | {dur_min:.0f}min ({calls} HERE-calls gebruikt)")

    logger.debug("[ROUTE] definitief: %s POIs | %.2fkm | %.0fmin", len(best_selected), dist_km, dur_min)
    return wp, best_selected, dist_km, dur_min, route_data

# =====================================================
# GOOGLE MAPS URL
# =====================================================

def google_maps_url(origin_ll: Tuple[float, float],
                    dest_ll: Tuple[float, float],
                    waypoints_ll: List[Tuple[float, float]],
                    mode: str) -> str:
    gmode = {"pedestrian": "walking", "bicycle": "bicycling",
             "publicTransport": "transit", "car": "driving"}.get(mode, "walking")

    o = f"{origin_ll[0]},{origin_ll[1]}"
    d = f"{dest_ll[0]},{dest_ll[1]}"

    url = (f"https://www.google.com/maps/dir/?api=1"
           f"&origin={urllib.parse.quote(o)}"
           f"&destination={urllib.parse.quote(d)}"
           f"&travelmode={gmode}")

    if waypoints_ll:
        wps = waypoints_ll[:9]  # Google Maps max ( start + 10 tussenstops + eind = 12)
        # via: prefix forceert volgorde, geen hersortering
        via = "|".join(f"via:{lat},{lng}" for lat, lng in wps)
        url += f"&waypoints={urllib.parse.quote(via)}"

    return url

# =====================================================
# DEELROUTES — gebouwd vanuit HERE sections (geen extra API calls)
# =====================================================

def build_deelroutes(pois: List[dict],
                     start_ll: Tuple[float, float],
                     end_ll: Tuple[float, float],
                     transport_mode: str,
                     sections: List[dict] = None) -> List[dict]:
    """
    Bouwt deelroutes op basis van aparte HERE API calls per segment — parallel uitgevoerd.
    Garandeert correcte polyline per deelsegment.
    """
    all_points = (
        [{"title": "Startpunt", "position": {"lat": start_ll[0], "lng": start_ll[1]}}]
        + pois
        + [{"title": "Eindpunt", "position": {"lat": end_ll[0], "lng": end_ll[1]}}]
    )

    mode_map = {
        "publicTransport": "pedestrian",
        "pedestrian":      "pedestrian",
        "bicycle":         "bicycle",
        "car":             "car",
    }
    here_mode = mode_map.get(transport_mode, "pedestrian")
    speed     = TRANSPORT_SPEEDS.get(transport_mode, 4.0)

    # Bouw lijst van segmenten
    segments = []
    for i in range(len(all_points) - 1):
        a    = all_points[i]
        b    = all_points[i + 1]
        a_ll = (a["position"]["lat"], a["position"]["lng"])
        b_ll = apply_micro_offset_if_needed(
            (a["position"]["lat"], a["position"]["lng"]),
            (b["position"]["lat"], b["position"]["lng"])
        )
        segments.append((i, a, b, a_ll, b_ll))

    def fetch_segment(args):
        i, a, b, a_ll, b_ll = args

        haversine_km = haversine(a_ll, b_ll)
        polyline = ""
        seg_km = haversine_km  # fallback
        seg_min = (seg_km / speed) * 60.0

        def parse_section(s, mode):
            km = s["summary"]["length"] / 1000.0
            sec = s["summary"]["duration"]
            if mode == "pedestrian":
                mn = sec / 60.0 * 0.80
            elif mode == "bicycle":
                mn = sec / 60.0 * 0.90
            else:
                mn = sec / 60.0
            return km, mn, s.get("polyline", "")

        def call_here(mode):
            params = [
                ("transportMode", mode),
                ("routingMode", "fast"),
                ("apikey", HERE_API_KEY),
                ("return", "summary,polyline"),
                ("origin", f"{a_ll[0]},{a_ll[1]}"),
                ("destination", f"{b_ll[0]},{b_ll[1]}"),
            ]
            r = _here_get("https://router.hereapi.com/v8/routes", params=params, timeout=10)
            data = r.json()
            routes = data.get("routes", [])
            if routes and routes[0].get("sections"):
                return routes[0]["sections"][0]
            return None

        try:
            print(f"[DEELROUTE {i}] Stuur naar HERE: {a_ll} → {b_ll}")

            section = call_here(here_mode)

            if section:
                km, mn, pl = parse_section(section, here_mode)

                if km < haversine_km * 0.33 and haversine_km > 0.1:
                    print(
                        f"[DEELROUTE {i}] HERE ongeldig ({km:.3f}km vs haversine {haversine_km:.3f}km) — probeer pedestrian")

                    section2 = call_here("pedestrian")
                    if section2:
                        km2, mn2, pl2 = parse_section(section2, "pedestrian")
                        if km2 >= haversine_km * 0.1:
                            # Gebruik de afstand van de pedestrian-route (betrouwbaar),
                            # maar herbereken de tijd op basis van de originele modus.
                            # Pedestrian-snelheid is ~4 km/h — voor fiets geeft dat een
                            # veel te lange tijd.
                            actual_speed = TRANSPORT_SPEEDS.get(here_mode, 4.0)
                            seg_km  = km2
                            seg_min = (km2 / actual_speed) * 60.0
                            polyline = pl2
                            print(f"[DEELROUTE {i}] Pedestrian fallback OK (tijd herberekend @ {actual_speed}km/h): {seg_km:.2f}km {seg_min:.1f}min")
                        else:
                            print(f"[DEELROUTE {i}] Pedestrian ook ongeldig — haversine fallback")
                    else:
                        print(f"[DEELROUTE {i}] Pedestrian geen resultaat — haversine fallback")
                else:
                    seg_km, seg_min, polyline = km, mn, pl
                    print(f"[DEELROUTE {i}] {a['title']} → {b['title']}: {seg_km:.2f}km {seg_min:.1f}min")
            else:
                print(f"[DEELROUTE {i}] Geen HERE data — haversine fallback")

        except Exception:
            logger.warning("[DEELROUTE %s] HERE fout — haversine fallback", i, exc_info=True)

        maps_url = google_maps_url(a_ll, b_ll, [], transport_mode)

        return i, {
            "from": a["title"],
            "to": b["title"],
            "google_maps_url": maps_url,
            "duration_min": round(seg_min, 1),
            "distance_km": round(seg_km, 2),
            "start_ll": list(a_ll),
            "end_ll": list(b_ll),
            "polyline": polyline,
        }

    # Parallel uitvoeren — max 5 gelijktijdige HERE calls
    with ThreadPoolExecutor(max_workers=5) as executor:
        results = list(executor.map(fetch_segment, segments))

    # Sorteer op index zodat volgorde gegarandeerd correct is
    results.sort(key=lambda x: x[0])
    return [r for _, r in results]

def genereer_route_beschrijving(
    pois: List[dict],
    theme: str,
    city: str,
    transport_mode: str,
    creative_request: str,
    lang: str = "en"
) -> tuple[str, dict]:
    """Genereert een sfeervolle routebeschrijving via Mistral op basis van de geselecteerde POIs."""

    transport_labels = {
        "pedestrian":      "walking route",
        "bicycle":         "cycling route",
        "publicTransport": "public transport route",
        "car":             "driving route",
    }
    transport_label = transport_labels.get(transport_mode, "route")

    LANG_NAMES = {
        "en": "English", "nl": "Dutch", "de": "German",
        "fr": "French",  "es": "Spanish", "it": "Italian"
    }
    language = LANG_NAMES.get(lang, "English")

    poi_namen = ", ".join(p["title"] for p in pois)

    prompt = f"""You are an enthusiastic travel writer describing adventurous city routes.
Write a short, atmospheric description (max 3 sentences) for a {transport_label} through {city}
with theme '{theme}'. The route passes: {poi_namen}.
{f'Special user request: {creative_request}' if creative_request else ''}
Write in {language}. Be vivid and inviting — make the reader curious to go."""

    leeg_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    try:
        response = client.chat.complete(
            model="mistral-small-latest",
            temperature=0.8,
            messages=[{"role": "user", "content": prompt}]
        )
        usage = {
            "prompt_tokens":     response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens":      response.usage.total_tokens,
        }
        tekst = response.choices[0].message.content.strip()
        print(f"[MISTRAL BESCHRIJVING] {tekst[:100]}...")
        return tekst, usage

    except Exception:
        logger.warning("[MISTRAL BESCHRIJVING] Mislukt — fallback", exc_info=True)
        return f"A {transport_label} past {len(pois)} special places in {city}.", leeg_usage

# =====================================================
# MAIN: GENERATE ROUTE
# =====================================================

def generate_route(
    country: str,
    city: str,
    theme: str,
    transport_mode: str,
    target_duration_min: int,
    start_location: str,
    end_strategy: str,
    creative_request: str = "",
    lang: str = "en",
    _retry: int = 0
) -> dict:

    if _retry > MAX_ROUTE_RETRIES:
        raise RuntimeError("Kon geen geschikte route vinden na meerdere pogingen.")

    print(f"\n{'='*52}")
    print(f"ROUTE — poging {_retry + 1} | {city} | {theme} | {transport_mode}")
    print(f"Doel: {target_duration_min}min | Start: {start_location} | End: {end_strategy}")
    print(f"{'='*52}\n")

    # ── Startlocatie ──────────────────────────────────────
    start_ll = parse_coords_from_string(start_location)
    if start_ll:
        print(f"✅ Start via coördinaten: {start_ll}")
    else:
        start_ll = here_geocode(f"{start_location}, {city}, {country}")
        if not start_ll:
            start_ll = here_geocode(start_location)
        if not start_ll:
            raise ValueError(f"Start location not found: {start_location}")

    print(f"✅ Start: {start_ll}")

    # ── City/country fallback via reverse geocode ─────────
    if not city and start_ll:
        try:
            r = _here_get(
                "https://revgeocode.search.hereapi.com/v1/revgeocode",
                params={"at": f"{start_ll[0]},{start_ll[1]}", "lang": "en", "apiKey": HERE_API_KEY},
                timeout=8
            )
            items = r.json().get("items", [])
            if items:
                addr = items[0].get("address", {})
                city = addr.get("city") or addr.get("county") or addr.get("district") or ""
                country = country or addr.get("countryName", "")
                print(f"✅ City via reverse geocode: {city}, {country}")
        except Exception:
            logger.warning("Reverse geocode voor city mislukt", exc_info=True)

    # ── Eindpunt strategie ────────────────────────────────

    end_ll    = None

    _end_labels = {
        "nl": {"start": "Startpunt", "surprise": "Verrassing", "no_ov": "Startpunt (geen OV gevonden)"},
        "de": {"start": "Startpunkt", "surprise": "Überraschung", "no_ov": "Startpunkt (kein ÖPNV gefunden)"},
        "en": {"start": "Starting point", "surprise": "Surprise", "no_ov": "Starting point (no transit found)"},
    }
    _lbl = _end_labels.get(lang, _end_labels["en"])

    end_label = _lbl["start"]

    if end_strategy == "The starting point":
        end_ll    = start_ll
        end_label = _lbl["start"]

    elif end_strategy == "A location with public transport":
        max_km_to_end = max((target_duration_min / 60.0 * 4.0) * 0.5, 3.5)

        for q in ["train station", "metro station", "bus station", "tram stop", "ferry terminal"]:
            try:
                r = _here_get(
                    "https://discover.search.hereapi.com/v1/discover",
                    params={
                        "in": f"circle:{start_ll[0]},{start_ll[1]};r={int(max_km_to_end * 1000)}",
                        "q": q,
                        "limit": 3,
                        "apikey": HERE_API_KEY
                    },
                    timeout=10
                )
                stations = r.json().get("items", [])
                for s in stations:
                    candidate = (s["position"]["lat"], s["position"]["lng"])
                    dist = haversine(start_ll, candidate)
                    if dist <= max_km_to_end:
                        end_ll = candidate
                        end_label = s.get("title", q)
                        print(f"✅ OV eindpunt ({q}): {end_label} ({dist:.1f}km)")
                        break
                if end_ll:
                    break
            except Exception:
                logger.warning("Station discover mislukt voor '%s'", q, exc_info=True)

        # Fallback: geocode op stadsnaam
        if not end_ll:
            for q in [f"train station {city} {country}", f"station {city} {country}"]:
                candidate = here_geocode(q)
                if candidate and haversine(start_ll, candidate) <= max_km_to_end:
                    end_ll = candidate
                    end_label = q
                    print(f"✅ OV eindpunt via geocode: {q} → {end_ll}")
                    break

        if not end_ll:
            end_ll = start_ll
            end_label = _lbl["no_ov"]
            print("⚠️ Geen geldig OV eindpunt — fallback naar startpunt")

    elif end_strategy == "A surprise location":
        end_ll    = None
        end_label = _lbl["surprise"]

    else:
        end_ll    = start_ll
        end_label = _lbl["start"]
    try:
        all_pois = here_discover_dynamic(start_ll[0], start_ll[1], theme,
                                         limit=20,
                                         transport_mode=transport_mode,
                                         target_duration_min=target_duration_min)
    except Exception as e:
        raise RuntimeError(f"Geen POIs gevonden: {e}")

    all_pois = sanitize_pois(all_pois)
    if len(all_pois) == 0:
        raise RuntimeError("Geen geldige POIs na sanity filter.")

    # ── Filtering pipeline ────────────────────────────────
    all_pois = enforce_hard_geographic_filter(start_ll, all_pois, target_duration_min, transport_mode)
    print(f"[PIPE] Na geo-filter: {len(all_pois)}")

    all_pois = filter_by_theme(all_pois, theme)
    print(f"[PIPE] Na themafilter: {len(all_pois)}")

    # Bredere pool voor tuning — vóór cluster/outlier
    extension_pool = list(all_pois)

    all_pois = cluster_pois(start_ll, all_pois, min_required=4,
                            transport_mode=transport_mode,
                            target_duration_min=target_duration_min)
    print(f"[PIPE] Na clustering: {len(all_pois)}")

    all_pois = diversify_pois(all_pois, max_per_type=4)
    print(f"[PIPE] Na diversiteit: {len(all_pois)}")

    all_pois = remove_outlier_pois(all_pois, start_ll,
                                   transport_mode=transport_mode,
                                   target_duration_min=target_duration_min)
    print(f"[PIPE] Na outlier filter: {len(all_pois)}")

    # ── Minimale POI check met retry ─────────────────────
    min_pois = max(2, int(target_duration_min / 20 * 0.5))
    if len(all_pois) < min_pois:
        print(f"⚠️ Te weinig POIs ({len(all_pois)} < {min_pois}) — retry")
        return generate_route(country, city, theme, transport_mode, target_duration_min,
                              start_location, end_strategy, creative_request, lang, _retry + 1)

    # ── Surprise eindpunt ─────────────────────────────────
    if end_strategy == "A surprise location":
        end_poi   = max(all_pois, key=lambda p: haversine(start_ll, (p["position"]["lat"], p["position"]["lng"])))
        end_ll    = (end_poi["position"]["lat"], end_poi["position"]["lng"])
        end_label = end_poi["title"]
        print(f"🎉 Surprise eindpunt: {end_label} → {end_ll}")

    # ── AI selectie ───────────────────────────────────────
    selected = ai_select_pois(theme, all_pois, creative_request, transport_mode)
    print(f"[AI] Geselecteerd: {len(selected)} POIs")
    selected = sort_nearest_neighbor(start_ll, selected, end_ll or start_ll)
    print(f"[AI] sort_nearest_neighbor: {len(selected)} POIs")

    # ── Validatie & tuning ────────────────────────────────
    best = validate_and_tune_route(start_ll, end_ll, all_pois, selected,
                                   transport_mode, target_duration_min,
                                   extension_pool=extension_pool)

    if not best:
        print("⚠️ Geen geldige route — retry")
        return generate_route(country, city, theme, transport_mode, target_duration_min,
                              start_location, end_strategy, creative_request, lang, _retry + 1)

    waypoints, final_pois, total_dist_km, total_dur_min, route_data = best

    # ── Mistral calls parallel ────────────────────────────
    with ThreadPoolExecutor(max_workers=2) as executor:
        f_beschrijving = executor.submit(
            genereer_route_beschrijving,
            final_pois, theme, city, transport_mode, creative_request, lang
        )
        f_pois = executor.submit(
            genereer_poi_beschrijvingen,
            final_pois, theme, city, lang
        )
        beschrijving, usage1 = f_beschrijving.result()
        final_pois, usage2 = f_pois.result()

    # ── Token totalen optellen ────────────────────────────
    total_usage = {
        "prompt_tokens":     usage1["prompt_tokens"]     + usage2["prompt_tokens"],
        "completion_tokens": usage1["completion_tokens"] + usage2["completion_tokens"],
        "total_tokens":      usage1["total_tokens"]      + usage2["total_tokens"],
    }
    logger.debug("[MISTRAL] Tokens: %s", total_usage)

    # ── Deelroutes bouwen vanuit HERE route data ──────────
    # route_data komt rechtstreeks uit validate_and_tune_route — geen extra HERE-call nodig.
    via_points_ll = [(p["position"]["lat"], p["position"]["lng"]) for p in final_pois]
    sections = route_data.get("routes", [{}])[0].get("sections", []) if route_data else None

    deelroutes = build_deelroutes(final_pois, start_ll, end_ll, transport_mode, sections=sections)

    # ── Google Maps volledige route ───────────────────────
    full_maps_url = google_maps_url(start_ll, end_ll, via_points_ll, transport_mode)

    print(f"[ROUTE DONE] {city} | {theme} | {transport_mode} | {len(final_pois)} POIs | {round(total_dist_km,2)}km | {round(total_dur_min,1)}min")
    print(f"====================================================\n")

    # Waarschuwing als route significant afwijkt van gevraagde duur.
    # Drempels losser dan extensie-trigger (75%) zodat melding niet bij
    # elke kleine afwijking opduikt. Frontend bouwt de tekst uit i18n keys.
    duration_warning_type = None
    if target_duration_min:
        ratio = total_dur_min / target_duration_min
        TRANSPORT_MAX = {"pedestrian": 180, "bicycle": 240, "publicTransport": 360}
        TRANSPORT_MIN = {"pedestrian": 30, "bicycle": 30, "publicTransport": 30}
        is_at_max = target_duration_min >= TRANSPORT_MAX.get(transport_mode, 180)
        is_at_min = target_duration_min <= TRANSPORT_MIN.get(transport_mode, 30)
        if ratio < 0.80 and not is_at_max:
            duration_warning_type = "shorter"
        elif ratio > 1.20:
            duration_warning_type = "longer_min" if is_at_min else "longer"

    return {
        "pois":                  final_pois,
        "beschrijving":          beschrijving,
        "total_distance_km":     round(total_dist_km, 2),
        "total_duration_min":    round(total_dur_min, 1),
        "deelroutes":            deelroutes,
        "end_label":             end_label,
        "google_maps_url":       full_maps_url,
        "start_ll":              list(start_ll),
        "end_ll":                list(end_ll),
        "prompt_tokens":         total_usage["prompt_tokens"],
        "completion_tokens":     total_usage["completion_tokens"],
        "total_tokens":          total_usage["total_tokens"],
        "duration_warning_type": duration_warning_type,
    }