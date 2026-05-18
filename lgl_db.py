# lgl_db.py
import os
import pymysql
import pymysql.cursors
import random
import string
from datetime import datetime, timedelta, timezone
import uuid
import json
from config import products

# ── Constanten ────────────────────────────────────────────────────────────────

# ROUTES_PER_UUR verwijderd — gebruik products[tier]["routes_per_uur"] uit config.py

TIER_NAMEN = {tier: p["naam"] for tier, p in products.items()}

# ── Connection pool (productie) ───────────────────────────────────────────────
_pool = None

def get_pool():
    global _pool
    if _pool is None:
        from dbutils.pooled_db import PooledDB
        _pool = PooledDB(
            creator=pymysql,
            maxconnections=5,
            mincached=1,
            blocking=True,
            host=os.getenv("DB_HOST"),
            port=3306,
            user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASS"),
            database=os.getenv("DB_NAME"),
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            charset="utf8mb4",
        )
    return _pool


def get_db():
    """Geeft een connectie terug — via SSH tunnel (lokaal) of pool (productie)."""
    if os.getenv("USE_SSH_TUNNEL", "false").lower() == "true":
        import time
        from sshtunnel import SSHTunnelForwarder

        last_err = None
        for poging in range(3):
            try:
                tunnel = SSHTunnelForwarder(
                    ('ssh.eu.pythonanywhere.com', 22),  # was 22
                    ssh_username=os.getenv("SSH_USER"),
                    ssh_password=os.getenv("SSH_PASS"),
                    remote_bind_address=("lend.mysql.eu.pythonanywhere-services.com", 3306)
                )
                tunnel.start()
                return pymysql.connect(
                    host="127.0.0.1",
                    port=tunnel.local_bind_port,
                    user=os.getenv("DB_USER"),
                    password=os.getenv("DB_PASS"),
                    database=os.getenv("DB_NAME"),
                    cursorclass=pymysql.cursors.DictCursor,
                    autocommit=True,
                    charset="utf8mb4",
                    connect_timeout=10,
                )
            except Exception as e:
                last_err = e
                if poging < 2:
                    time.sleep(2 * (poging + 1))  # 2s, 4s
        raise last_err

    return get_pool().connection()


def db_execute(sql, params=(), fetchone=False, fetchall=False):
    """
    Hulpfunctie: voert een query uit en geeft de connectie terug aan de pool.
    - fetchone=True  → geeft één rij terug (dict of None)
    - fetchall=True  → geeft lijst van rijen terug
    - anders         → geeft niets terug (INSERT / UPDATE / DELETE)
    """
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
            if fetchone:
                return cursor.fetchone()
            if fetchall:
                return cursor.fetchall()
    finally:
        conn.close()


# ── Routes ────────────────────────────────────────────────────────────────────

def sla_route_op(country, city, postal_code, theme, transport_mode, target_duration_min,
                 start_location, start_label, end_strategy, lang, route_result):

    route_uuid = uuid.uuid4().hex[:8]
    route_data = json.dumps(route_result)

    db_execute("""
        INSERT INTO route_cache 
            (uuid, country, city, postal_code, theme, transport_mode, target_duration_min,
             start_location, start_label, end_strategy, lang, route_data)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (route_uuid, country, city, postal_code, theme, transport_mode, target_duration_min,
          start_location, start_label, end_strategy, lang, route_data))

    return route_uuid


def haal_route_op(route_uuid):
    """Haal een route op via UUID."""
    rij = db_execute(
        "SELECT * FROM route_cache WHERE uuid = %s",
        (route_uuid,), fetchone=True
    )
    if not rij:
        return None
    rij["route_data"] = json.loads(rij["route_data"])
    return rij


# ── Gebruikers & abonnementen ─────────────────────────────────────────────────

def get_actief_plan(email_hash: str) -> dict | None:
    rij = db_execute(
        "SELECT geldig_tot, plan FROM users WHERE email_hash = %s",
        (email_hash,), fetchone=True
    )
    if not rij or not rij["geldig_tot"]:
        return None

    nu = datetime.now(timezone.utc)
    geldig_tot = rij["geldig_tot"]
    if geldig_tot.tzinfo is None:
        geldig_tot = geldig_tot.replace(tzinfo=timezone.utc)

    if geldig_tot < nu:
        return None

    tier = rij["plan"] or "tier1"

    # Tier1: ook verlopen als max_routes al bereikt is binnen het uur
    if tier == "tier1":
        limiet = products["tier1"]["max_routes"]
        routes_rij = db_execute(
            """SELECT COUNT(*) AS aantal FROM route_requests
               WHERE email_hash = %s
               AND requested_at > NOW() - INTERVAL 1 HOUR""",
            (email_hash,), fetchone=True
        )
        if (routes_rij["aantal"] if routes_rij else 0) >= limiet:
            return None

    naam = TIER_NAMEN.get(tier, "Actief abonnement")
    return {"tier": tier, "naam": naam, "geldig_tot": geldig_tot}


# ── Opgeslagen routes ─────────────────────────────────────────────────────────

MAX_OPGESLAGEN_ROUTES = 4


def sla_opgeslagen_route(email_hash: str, route_uuid: str, stad: str, thema: str, route_data: dict) -> dict:
    """
    Slaat een route op voor de gebruiker (max MAX_OPGESLAGEN_ROUTES).
    Als het maximum bereikt is, wordt de oudste route overschreven.
    Geeft {'status': 'ok', 'replaced': True/False, 'id': <nieuw_id>} terug.
    """
    bestaande = db_execute(
        "SELECT id FROM stored_routes WHERE email_hash = %s ORDER BY opgeslagen_op ASC",
        (email_hash,), fetchall=True
    )

    replaced = False
    if len(bestaande) >= MAX_OPGESLAGEN_ROUTES:
        oudste_id = bestaande[0]["id"]
        db_execute(
            "DELETE FROM stored_routes WHERE id = %s",
            (oudste_id,)
        )
        replaced = True

    db_execute(
        """INSERT INTO stored_routes (email_hash, route_uuid, stad, thema, route_data, opgeslagen_op)
           VALUES (%s, %s, %s, %s, %s, NOW())""",
        (email_hash, route_uuid, stad[:128], thema[:128], json.dumps(route_data))
    )

    nieuw = db_execute(
        "SELECT id FROM stored_routes WHERE email_hash = %s ORDER BY opgeslagen_op DESC LIMIT 1",
        (email_hash,), fetchone=True
    )

    return {"status": "ok", "replaced": replaced, "id": nieuw["id"] if nieuw else None}


def haal_opgeslagen_routes_op(email_hash: str) -> list:
    """
    Geeft lijst van opgeslagen routes terug voor 'Mijn routes' nav,
    gesorteerd op nieuwste eerst. Zonder volledige route_data (te zwaar voor nav).
    """
    rijen = db_execute(
        """SELECT id, route_uuid, stad, thema, opgeslagen_op, route_data
           FROM stored_routes
           WHERE email_hash = %s
           ORDER BY opgeslagen_op DESC""",
        (email_hash,), fetchall=True
    )
    if not rijen:
        return []
    return [
        {
            "id":            r["id"],
            "route_uuid":    r["route_uuid"],
            "stad":          r["stad"],
            "thema":         r["thema"],
            "opgeslagen_op": r["opgeslagen_op"].strftime("%d %b %Y") if r["opgeslagen_op"] else "",
            "transport_mode": _parse_transport_mode(r["route_data"]),
        }
        for r in rijen
    ]


def _parse_transport_mode(route_data_str: str) -> str:
    try:
        return json.loads(route_data_str).get("transport_mode", "pedestrian")
    except Exception:
        return "pedestrian"


def haal_opgeslagen_route_op(email_hash: str, route_id: int) -> dict | None:
    """Haal één volledige opgeslagen route op (voor openen)."""
    rij = db_execute(
        "SELECT route_data FROM stored_routes WHERE id = %s AND email_hash = %s",
        (route_id, email_hash), fetchone=True
    )
    if not rij:
        return None
    try:
        return json.loads(rij["route_data"])
    except Exception:
        return None


def verwijder_opgeslagen_route(email_hash: str, route_id: int) -> bool:
    """
    Verwijdert een opgeslagen route. Ownership-check via email_hash.
    Geeft True terug als een rij verwijderd is, anders False.
    """
    result = db_execute(
        "DELETE FROM stored_routes WHERE id = %s AND email_hash = %s",
        (route_id, email_hash)
    )
    return bool(result)


def haal_gebruikers_voor_verloop_warning(dagen: int = 3) -> list:
    """
    Geeft gebruikers terug waarvan het abonnement over `dagen` dagen verloopt,
    die tier3 of tier4 hebben en minstens 1 opgeslagen route.
    Gebruikt voor de Brevo-verloopwaarschuwing via scheduled task.
    """
    rijen = db_execute(
        """SELECT u.email_hash, u.email_versleuteld, u.plan, u.geldig_tot
           FROM users u
           WHERE u.plan IN ('tier3', 'tier4')
             AND u.geldig_tot IS NOT NULL
             AND DATE(u.geldig_tot) = DATE(NOW() + INTERVAL %s DAY)
             AND EXISTS (
                 SELECT 1 FROM stored_routes sr WHERE sr.email_hash = u.email_hash
             )""",
        (dagen,), fetchall=True
    )
    return rijen if rijen else []


# ── Rate limiting ─────────────────────────────────────────────────────────────

def check_route_rate_limit(email_hash: str, plan: str = "tier1") -> dict:
    """
    Controleert of de gebruiker nog een route mag maken.
    - Tier1: totaallimiet (max_routes) over het afgelopen uur
    - Tier2/3/4: frequentielimiet (routes_per_uur) per uur
    Limieten komen uit config.py — niet hardcoded.
    """
    product = products.get(plan, products["tier1"])

    # Bepaal limiet op basis van tier-type
    if product["max_routes"] is not None:
        limiet = product["max_routes"]       # tier1: totaallimiet
    else:
        limiet = product["routes_per_uur"]   # tier2/3/4: per uur

    rij = db_execute(
        """SELECT COUNT(*) AS aantal, MIN(requested_at) AS oudste
           FROM route_requests
           WHERE email_hash = %s
           AND requested_at > NOW() - INTERVAL 1 HOUR""",
        (email_hash,), fetchone=True
    )
    aantal = rij["aantal"] if rij else 0

    # Haal alle timestamps op voor de timer
    rijen_ts = db_execute(
        """SELECT requested_at FROM route_requests
           WHERE email_hash = %s
           AND requested_at > NOW() - INTERVAL 1 HOUR
           ORDER BY requested_at ASC""",
        (email_hash,), fetchall=True
    ) or []
    timestamps = [r["requested_at"].replace(tzinfo=timezone.utc).isoformat() for r in rijen_ts]

    if aantal < limiet:
        return {"allowed": True, "wacht_minuten": 0, "gebruikt": aantal, "max": limiet, "timestamps": timestamps, "window_seconds": 3600}

    nu = datetime.now(timezone.utc)
    oudste_utc = rij["oudste"].replace(tzinfo=timezone.utc)
    wacht_seconden = 3600 - int((nu - oudste_utc).total_seconds())
    wacht_minuten = max(1, (wacht_seconden + 59) // 60)
    return {"allowed": False, "wacht_minuten": wacht_minuten, "gebruikt": aantal, "max": limiet, "timestamps": timestamps, "window_seconds": 3600}


def log_route_request(ehash):
    db_execute(
        "INSERT INTO route_requests (email_hash, requested_at) VALUES (%s, NOW())",
        (ehash,)
    )


def check_code_rate_limit(email_hash, max_requests=3, window_minutes=15):
    """Controleer of email_hash niet te veel codes heeft aangevraagd."""
    result = db_execute(
        """SELECT COUNT(*) as count FROM login_code_requests 
           WHERE email_hash = %s AND requested_at > NOW() - INTERVAL %s MINUTE""",
        (email_hash, window_minutes),
        fetchone=True
    )
    return result['count'] < max_requests

def log_code_request(email_hash, ip_address=None):
    db_execute(
        "INSERT INTO login_code_requests (email_hash, requested_at, ip_address) VALUES (%s, NOW(), %s)",
        (email_hash, ip_address)
    )

def check_ip_login_rate_limit(ip: str, max_pogingen: int = 5, venster_minuten: int = 10) -> bool:
    """Geeft False als dit IP te veel login-aanvragen heeft gedaan."""
    rij = db_execute(
        """SELECT COUNT(*) as aantal
           FROM login_code_requests
           WHERE ip_address = %s
             AND requested_at >= NOW() - INTERVAL %s MINUTE""",
        (ip, venster_minuten), fetchone=True
    )
    return (rij['aantal'] if rij else 0) < max_pogingen

# ── Login codes ───────────────────────────────────────────────────────────────

def create_login_code(email_hash):
    """Genereer en sla een 6-cijferige logincode op."""
    code = ''.join(random.choices(string.digits, k=6))
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)

    db_execute("DELETE FROM login_codes WHERE email_hash = %s", (email_hash,))
    db_execute(
        "INSERT INTO login_codes (email_hash, code, expires_at) VALUES (%s, %s, %s)",
        (email_hash, code, expires_at)
    )
    return code


def check_and_log_verify(email_hash, max_attempts=5, window_minutes=15):
    """Check rate limit én log poging in één connectie."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT COUNT(*) as count FROM login_code_attempts
                   WHERE email_hash = %s AND attempted_at > NOW() - INTERVAL %s MINUTE""",
                (email_hash, window_minutes)
            )
            result = cursor.fetchone()
            if result['count'] >= max_attempts:
                return False
            cursor.execute(
                "INSERT INTO login_code_attempts (email_hash, attempted_at) VALUES (%s, NOW())",
                (email_hash,)
            )
            return True
    finally:
        conn.close()


def verify_login_code(email_hash, code):
    """Controleer code én verwijder in één connectie."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM login_codes WHERE email_hash = %s AND code = %s AND expires_at > NOW()",
                (email_hash, code)
            )
            result = cursor.fetchone()
            if result:
                cursor.execute("DELETE FROM login_codes WHERE email_hash = %s", (email_hash,))
                return True
        return False
    finally:
        conn.close()

# ── Statistieken ──────────────────────────────────────────────────────────────

def insert_lglstat(date, country, city, t_start, app_versie=None):
    """Voeg een nieuwe stat-rij in en geef het nieuwe id terug."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "INSERT INTO lglstat (date, country, city, t_start, app_versie) VALUES (%s, %s, %s, %s, %s)",
                (date, country, city, t_start, app_versie)
            )
            return cursor.lastrowid
    finally:
        conn.close()


def update_lglstat(record_id, t_end, prompt_tokens, completion_tokens, total_tokens):
    """Vul t_end en token-gebruik in na de Mistral query."""
    db_execute(
        """UPDATE lglstat
           SET t_end = %s,
               prompt_tokens = %s,
               completion_tokens = %s,
               total_tokens = %s
           WHERE id = %s""",
        (t_end, prompt_tokens, completion_tokens, total_tokens, record_id)
    )

# ── Toe te voegen aan lgl_db.py ──────────────────────────────────────────────
# Plak deze functies onderaan lgl_db.py, vóór init_db()

import ipaddress as _ipaddress

def get_subnet_24(ip: str) -> str | None:
    """Geeft het /24-subnet terug als string, bijv. '192.210.150.0/24'."""
    try:
        net = _ipaddress.ip_network(f"{ip}/24", strict=False)
        return str(net)
    except ValueError:
        return None


def is_subnet_geblokkeerd(ip: str) -> bool:
    """Geeft True als het /24-subnet van dit IP momenteel geblokkeerd is."""
    subnet = get_subnet_24(ip)
    if not subnet:
        return False
    rij = db_execute(
        """SELECT id FROM blocked_subnets
           WHERE subnet = %s AND geblokkeerd_tot > NOW()""",
        (subnet,), fetchone=True
    )
    return rij is not None


def check_and_log_code_request(email_hash: str, ip_address: str = None,
                                max_requests: int = 3, window_minutes: int = 15) -> bool:
    """
    Atomaire check + log in één connectie — voorkomt race condition
    bij gelijktijdige requests van dezelfde bot.
    Geeft True terug als de request toegestaan is.
    """
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """SELECT COUNT(*) as count FROM login_code_requests
                   WHERE email_hash = %s
                     AND requested_at > NOW() - INTERVAL %s MINUTE""",
                (email_hash, window_minutes)
            )
            result = cursor.fetchone()
            if result['count'] >= max_requests:
                return False
            cursor.execute(
                """INSERT INTO login_code_requests (email_hash, ip_address, requested_at)
                   VALUES (%s, %s, NOW())""",
                (email_hash, ip_address)
            )
            return True
    finally:
        conn.close()

def blokkeer_subnet_indien_nodig(ip: str, drempel_ips: int = 1, drempel_pogingen: int = 5) -> bool:
    """
    Blokkeert het /24-subnet voor 24 uur als:
    - 1+ uniek IP uit dat subnet de afgelopen 24 uur ≥ 5 login-aanvragen deed, OF
    - dit IP alleen al ≥ 8 pogingen de afgelopen 24 uur deed.

    Geeft True terug als een blokkering is aangemaakt.
    """
    subnet = get_subnet_24(ip)
    if not subnet:
        return False

    prefix = ".".join(ip.split(".")[:3]) + "."

    rij = db_execute(
        """SELECT
               COUNT(DISTINCT ip_address) AS unieke_ips,
               COUNT(*) AS totaal_pogingen
           FROM login_code_requests
           WHERE ip_address LIKE %s
             AND requested_at >= NOW() - INTERVAL 24 HOUR""",
        (prefix + "%",), fetchone=True
    )
    if not rij:
        return False

    unieke_ips = rij["unieke_ips"] or 0
    totaal     = rij["totaal_pogingen"] or 0

    moet_blokkeren = (
        (unieke_ips >= drempel_ips and totaal >= drempel_pogingen)
        or totaal >= 8
    )
    if not moet_blokkeren:
        return False

    al_geblokkeerd = db_execute(
        "SELECT id FROM blocked_subnets WHERE subnet = %s AND geblokkeerd_tot > NOW()",
        (subnet,), fetchone=True
    )
    if al_geblokkeerd:
        return False

    db_execute(
        """INSERT INTO blocked_subnets (subnet, reden, geblokkeerd_tot)
           VALUES (%s, %s, NOW() + INTERVAL 24 HOUR)
           ON DUPLICATE KEY UPDATE
               geblokkeerd_tot = NOW() + INTERVAL 24 HOUR,
               reden = VALUES(reden)""",
        (subnet, f"{unieke_ips} IPs / {totaal} pogingen (24u)")
    )
    return True


def honeypot_subnet_blokkeer(ip: str) -> None:
    """
    Directe blokkering van /24 via honeypot-trigger (bot gevangen).
    24 uur geblokkeerd, geen drempelcheck.
    """
    subnet = get_subnet_24(ip)
    if not subnet:
        return
    db_execute(
        """INSERT INTO blocked_subnets (subnet, reden, geblokkeerd_tot)
           VALUES (%s, 'honeypot', NOW() + INTERVAL 24 HOUR)
           ON DUPLICATE KEY UPDATE
               geblokkeerd_tot = NOW() + INTERVAL 24 HOUR,
               reden = 'honeypot'""",
        (subnet,)
    )

# ── Database initialisatie ────────────────────────────────────────────────────

def init_db():
    """Maakt de tabellen aan als ze nog niet bestaan."""
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id                    INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash            VARCHAR(64)  UNIQUE NOT NULL,
                    email_versleuteld     TEXT         NOT NULL,
                    geldig_tot            DATETIME     DEFAULT NULL,
                    plan                  VARCHAR(10)  DEFAULT NULL,
                    aangemaakt_op         DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    herinnering_verstuurd TINYINT(1)   DEFAULT 0
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS payments (
                    id            INT AUTO_INCREMENT PRIMARY KEY,
                    mollie_id     VARCHAR(32)  UNIQUE NOT NULL,
                    email_hash    VARCHAR(64)  NOT NULL,
                    plan          VARCHAR(16)  DEFAULT 'tier1',
                    status        VARCHAR(16)  DEFAULT 'open',
                    aangemaakt_op DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_bet_email_hash (email_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS route_requests (
                    id            INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash    VARCHAR(64)  NOT NULL,
                    requested_at  DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_rr_email_hash (email_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS login_codes (
                    id         INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash VARCHAR(64)  NOT NULL,
                    code       VARCHAR(6)   NOT NULL,
                    expires_at DATETIME     NOT NULL,
                    INDEX idx_lc_email_hash (email_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS login_code_requests (
                    id           INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash   VARCHAR(64)  NOT NULL,
                    requested_at DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_lcr_email_hash (email_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS login_code_attempts (
                    id           INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash   VARCHAR(64)  NOT NULL,
                    attempted_at DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_lca_email_hash (email_hash)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS route_cache (
                    uuid                VARCHAR(8)   PRIMARY KEY,
                    country             VARCHAR(100) DEFAULT '',
                    city                VARCHAR(100) DEFAULT '',
                    postal_code         VARCHAR(20)  DEFAULT '',
                    theme               VARCHAR(50)  DEFAULT '',
                    transport_mode      VARCHAR(20)  DEFAULT '',
                    target_duration_min INT          DEFAULT 0,
                    start_location      VARCHAR(255) DEFAULT '',
                    start_label         VARCHAR(255) DEFAULT '',
                    end_strategy        VARCHAR(100) DEFAULT '',
                    lang                VARCHAR(5)   DEFAULT 'en',
                    route_data          LONGTEXT     NOT NULL,
                    aangemaakt_op       DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_routes_aangemaakt (aangemaakt_op)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS stored_routes (
                    id            INT AUTO_INCREMENT PRIMARY KEY,
                    email_hash    VARCHAR(64)  NOT NULL,
                    route_uuid    VARCHAR(64)  NOT NULL,
                    stad          VARCHAR(128) NOT NULL DEFAULT '',
                    thema         VARCHAR(128) NOT NULL DEFAULT '',
                    route_data    LONGTEXT     NOT NULL,
                    opgeslagen_op DATETIME     DEFAULT CURRENT_TIMESTAMP,
                    INDEX idx_sr_user_datum (email_hash, opgeslagen_op)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS lglstat (
                    id                INT AUTO_INCREMENT PRIMARY KEY,
                    date              DATE        DEFAULT NULL,
                    country           VARCHAR(100) DEFAULT '',
                    city              VARCHAR(100) DEFAULT '',
                    t_start           TIME        DEFAULT NULL,
                    t_end             TIME        DEFAULT NULL,
                    app_versie        VARCHAR(10) DEFAULT NULL,
                    prompt_tokens     INT         DEFAULT 0,
                    completion_tokens INT         DEFAULT 0,
                    total_tokens      INT         DEFAULT 0
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS analytics_dagelijks (
                    id                      INT AUTO_INCREMENT PRIMARY KEY,
                    dag                     DATE         NOT NULL,

                    routes_gegenereerd      INT          DEFAULT 0,
                    unieke_users            INT          DEFAULT 0,
                    nieuwe_registraties     INT          DEFAULT 0,
                    login_pogingen          INT          DEFAULT 0,

                    routes_wandelen         INT          DEFAULT 0,
                    routes_fietsen          INT          DEFAULT 0,
                    gem_duur_min            DECIMAL(6,1) DEFAULT 0,

                    routes_nl               INT          DEFAULT 0,
                    routes_en               INT          DEFAULT 0,
                    routes_de               INT          DEFAULT 0,

                    top_stad                VARCHAR(100) DEFAULT '',
                    top_thema               VARCHAR(100) DEFAULT '',
                    top_land                VARCHAR(100) DEFAULT '',

                    betalingen_totaal       INT          DEFAULT 0,
                    omzet_cent              INT          DEFAULT 0,
                    tier1_verkopen          INT          DEFAULT 0,
                    tier2_verkopen          INT          DEFAULT 0,
                    tier3_verkopen          INT          DEFAULT 0,
                    tier4_verkopen          INT          DEFAULT 0,

                    mistral_calls           INT          DEFAULT 0,
                    mistral_fouten          INT          DEFAULT 0,
                    mistral_tokens_totaal   INT          DEFAULT 0,
                    gem_generatietijd_sec   DECIMAL(6,1) DEFAULT 0,

                    aangemaakt_op           DATETIME     DEFAULT CURRENT_TIMESTAMP,

                    UNIQUE KEY uq_dag (dag)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
            """)

            cursor.execute("""
                            CREATE TABLE IF NOT EXISTS blocked_subnets (
                                id              INT AUTO_INCREMENT PRIMARY KEY,
                                subnet          VARCHAR(20)  NOT NULL,
                                reden           VARCHAR(255) DEFAULT '',
                                geblokkeerd_op  DATETIME     DEFAULT CURRENT_TIMESTAMP,
                                geblokkeerd_tot DATETIME     NOT NULL,
                                UNIQUE KEY uq_subnet (subnet),
                                INDEX idx_bs_tot (geblokkeerd_tot)
                            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
                        """)

        conn.commit()
        print("✅ Database tabellen klaar.")
    finally:
        conn.close()