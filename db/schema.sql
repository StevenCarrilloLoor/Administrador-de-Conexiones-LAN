-- ============================================================================
-- Administrador de Conexiones LAN — Esquema de base de datos (SQLite)
-- Fase 1: descubrimiento e inventario.
--
-- Fiel al modelo de datos sugerido en la especificacion (seccion 5), con dos
-- extensiones documentadas y compatibles:
--   * devices.device_type  -> requerido por "inferir tipo de dispositivo" (Fase 1)
--   * devices.is_random_mac -> marca MAC localmente administrada / aleatoria
-- Ademas se agregan indices y claves foraneas para integridad y rendimiento.
-- El script es idempotente (CREATE TABLE IF NOT EXISTS): se puede re-ejecutar.
-- ============================================================================

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Inventario de dispositivos (uno por MAC, identificador estable en la LAN)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS devices (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    mac                   TEXT UNIQUE NOT NULL,          -- normalizada AA:BB:CC:DD:EE:FF
    ip                    TEXT,                          -- ultima IPv4 vista
    hostname              TEXT,                          -- si resuelve por DNS/NetBIOS
    vendor                TEXT,                          -- fabricante por OUI (IEEE)
    device_type           TEXT,                          -- tipo inferido (heuristico)
    custom_name           TEXT,                          -- etiqueta manual del usuario
    device_group          TEXT,                          -- agrupacion manual (IoT, familia...)
    is_random_mac         INTEGER NOT NULL DEFAULT 0,    -- 1 = MAC localmente administrada
    first_seen            DATETIME,                      -- primera vez visto (UTC ISO-8601)
    last_seen             DATETIME,                      -- ultima vez visto (UTC ISO-8601)
    is_blocked            INTEGER NOT NULL DEFAULT 0,    -- estado de bloqueo (enforce: Fase 2)
    bandwidth_limit_kbps  INTEGER,                       -- limite de ancho de banda (Fase 2)
    is_watched            INTEGER NOT NULL DEFAULT 0,    -- alerta si deja de responder
    notes                 TEXT NOT NULL DEFAULT '',      -- notas libres del usuario (v6)
    custom_type           TEXT,                          -- tipo elegido por el usuario (v7)
    owner                 TEXT,                          -- de quien es el equipo (v7)
    trust                 TEXT                           -- NULL=sin revisar; mio/casa/visita/desconocido (v7)
);

CREATE INDEX IF NOT EXISTS idx_devices_ip        ON devices(ip);
CREATE INDEX IF NOT EXISTS idx_devices_last_seen ON devices(last_seen);
CREATE INDEX IF NOT EXISTS idx_devices_group     ON devices(device_group);

-- ---------------------------------------------------------------------------
-- Historial de eventos de conexion (altas, bajas, cambios de IP)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS connection_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    event_type  TEXT NOT NULL,   -- 'connected' | 'disconnected' | 'ip_changed'
    detail      TEXT,            -- info opcional (p. ej. "192.168.0.10 -> 192.168.0.22")
    timestamp   DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_device ON connection_events(device_id);
CREATE INDEX IF NOT EXISTS idx_events_time   ON connection_events(timestamp);
-- Indice compuesto para "ultimos eventos de este dispositivo", que es la consulta
-- que ejecuta el panel en cada refresco.
CREATE INDEX IF NOT EXISTS idx_events_device_time
    ON connection_events(device_id, timestamp DESC, id DESC);

-- ---------------------------------------------------------------------------
-- Reglas (bloqueos, limites, horarios). Enforcement activo: Fase 2.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS rules (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id      INTEGER REFERENCES devices(id) ON DELETE CASCADE,
    device_group   TEXT,            -- regla por grupo (alternativa a device_id)
    rule_type      TEXT NOT NULL,   -- 'block' | 'bandwidth_limit' | 'schedule'
    limit_kbps     INTEGER,         -- para 'bandwidth_limit'
    schedule_start TEXT,            -- 'HH:MM', nullable
    schedule_end   TEXT,            -- 'HH:MM', nullable
    days_of_week   TEXT,            -- CSV '0..6' (0=lunes), nullable = todos los dias
    active         INTEGER NOT NULL DEFAULT 1,
    created_at     DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rules_device ON rules(device_id);
CREATE INDEX IF NOT EXISTS idx_rules_active ON rules(active);

-- ---------------------------------------------------------------------------
-- Alertas (dispositivo nuevo, caida inesperada, deteccion de spoofing)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS alerts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_type    TEXT NOT NULL,   -- 'new_device' | 'device_down' | 'arp_spoof_detected'
    device_id     INTEGER REFERENCES devices(id) ON DELETE SET NULL,
    message       TEXT NOT NULL,
    severity      TEXT NOT NULL DEFAULT 'info',   -- 'info' | 'warning' | 'critical'
    timestamp     DATETIME NOT NULL,
    acknowledged  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(timestamp);
CREATE INDEX IF NOT EXISTS idx_alerts_ack  ON alerts(acknowledged);
CREATE INDEX IF NOT EXISTS idx_alerts_ack_time ON alerts(acknowledged, timestamp DESC);

-- ---------------------------------------------------------------------------
-- Configuracion clave/valor (persistencia de ajustes)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

-- ---------------------------------------------------------------------------
-- Identidad enriquecida: datos anunciados por el propio equipo y evidencias.
-- Se separa del inventario ARP para no confundir inferencias con datos firmes.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS device_profiles (
    device_id          INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    detected_name      TEXT,
    manufacturer       TEXT,
    model              TEXT,
    detected_type      TEXT,
    confidence         INTEGER NOT NULL DEFAULT 0,
    evidence_json      TEXT NOT NULL DEFAULT '[]',
    services_json      TEXT NOT NULL DEFAULT '[]',
    open_ports_json    TEXT NOT NULL DEFAULT '[]',
    last_identified    DATETIME
);

-- ---------------------------------------------------------------------------
-- Historial de salud por equipo. No representa ancho de banda: latencia,
-- perdida y disponibilidad se mantienen separadas de los contadores de trafico.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS device_metrics (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id         INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    timestamp         DATETIME NOT NULL,
    reachable         INTEGER NOT NULL,
    latency_ms        REAL,
    packet_loss_pct   REAL,
    source            TEXT NOT NULL DEFAULT 'icmp'
);

CREATE INDEX IF NOT EXISTS idx_metrics_device_time
    ON device_metrics(device_id, timestamp DESC);
-- La purga por antiguedad barre por fecha: sin este indice recorre la tabla entera.
CREATE INDEX IF NOT EXISTS idx_metrics_time ON device_metrics(timestamp);

-- Contadores agregados que eventualmente entregue el router (UPnP/API/SNMP).
CREATE TABLE IF NOT EXISTS router_traffic_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   DATETIME NOT NULL,
    rx_bytes    INTEGER,
    tx_bytes    INTEGER,
    source      TEXT NOT NULL,
    router_ip   TEXT,
    model       TEXT
);

CREATE INDEX IF NOT EXISTS idx_router_traffic_time
    ON router_traffic_samples(timestamp DESC);

-- ---------------------------------------------------------------------------
-- Presencia y salud agregadas POR DIA LOCAL de la PC (barra de 30/90 dias).
-- La escribe el escaner en cada ciclo confirmado (online/observed/blocked/
-- connections) y un trabajo idempotente que resume device_metrics (samples...).
-- Todos los contadores que se suman son NOT NULL DEFAULT 0: sin eso,
-- `col + excluded.col` da NULL cuando la otra parte creo la fila antes.
-- La clave empieza por el dia: las filas de hoy quedan contiguas para la
-- escritura de cada ciclo, y el detalle de un equipo se lee con
-- `day IN (...) AND device_id = ?`.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS device_daily (
    day             TEXT NOT NULL,               -- AAAA-MM-DD en hora LOCAL de la PC
    device_id       INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    online_ms       INTEGER NOT NULL DEFAULT 0,  -- en linea segun el escaner
    observed_ms     INTEGER NOT NULL DEFAULT 0,  -- tiempo en que se pudo saber si estaba
    blocked_ms      INTEGER NOT NULL DEFAULT 0,  -- en linea y con el bloqueo aplicado
    connections     INTEGER NOT NULL DEFAULT 0,  -- altas y reconexiones observadas
    estimated       INTEGER NOT NULL DEFAULT 0,  -- 1 = reconstruido del historial, cobertura desconocida
    samples         INTEGER NOT NULL DEFAULT 0,  -- muestras de salud del dia
    icmp_ok         INTEGER NOT NULL DEFAULT 0,
    tcp_ok          INTEGER NOT NULL DEFAULT 0,
    silent          INTEGER NOT NULL DEFAULT 0,  -- presente pero sin responder a nada
    latency_p50_ms  REAL,
    latency_p95_ms  REAL,
    latency_max_ms  REAL,
    PRIMARY KEY (day, device_id)
) WITHOUT ROWID;

-- Tramos en que la aplicacion estuvo escaneando de verdad. Su complemento son
-- las horas "sin datos" (app cerrada, PC suspendida), que no son ausencias.
-- `networks` son las redes LOCALES observadas con fiabilidad durante el tramo
-- ("cidr@MAC-del-gateway", separadas por comas; sin "@" si la red no tiene un
-- gateway identificable). Un tramo solo prueba la ausencia de los equipos de
-- esas redes: cuando el conjunto cambia se abre un tramo nuevo.
CREATE TABLE IF NOT EXISTS scan_runs (
    id             INTEGER PRIMARY KEY,
    started_at     DATETIME NOT NULL,
    last_cycle_at  DATETIME NOT NULL,
    networks       TEXT NOT NULL DEFAULT ''
);

-- Red fisica en la que se vio por ultima vez a cada equipo por ARP, identificada
-- por la MAC de su gateway. Dos redes distintas pueden usar el mismo rango
-- (192.168.0.0/24 es el de fabrica de medio mundo): sin esto, al conectar la PC
-- a otra red con el mismo rango todos los equipos de casa figurarian ausentes.
CREATE TABLE IF NOT EXISTS device_networks (
    device_id    INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    gateway_mac  TEXT NOT NULL
);

-- Identificadores ESTABLES que cada equipo anuncia (nombre DHCP, UUID de UPnP,
-- id de Cast/HAP, DUID de DHCPv6...), por MAC. Sirven para no perder la
-- identidad cuando un movil rota su MAC privada (v7).
CREATE TABLE IF NOT EXISTS device_anchors (
    device_id  INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    source     TEXT NOT NULL,
    first_seen DATETIME NOT NULL,
    last_seen  DATETIME NOT NULL,
    count      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (device_id, kind, value)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_anchors_kind_value ON device_anchors(kind, value);

-- ---------------------------------------------------------------------------
-- v8: la conexion a internet, el Wi-Fi y los cambios de cada equipo.
-- ---------------------------------------------------------------------------
-- Una medicion por capas cada 30 s (agent/internet_monitor.py). `status` es el
-- veredicto; NULL en una columna = no se pudo saber, nunca "fallo".
CREATE TABLE IF NOT EXISTS internet_samples (
    id           INTEGER PRIMARY KEY,
    timestamp    DATETIME NOT NULL,
    network      TEXT NOT NULL DEFAULT '',   -- "cidr@MAC-del-router" (como scan_runs)
    status       TEXT NOT NULL,
    router_ok    INTEGER,
    router_ms    REAL,
    internet_ok  INTEGER,
    internet_ms  REAL,
    loss_pct     REAL,
    dns_ok       INTEGER,
    dns_ms       REAL,
    medium       TEXT,                       -- 'wifi' | 'cable' | 'vpn'
    signal_pct   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_internet_time ON internet_samples(timestamp);

-- Cortes confirmados. `last_ok_at` acota el comienzo por debajo (empezo entre
-- ese momento y started_at). `unknown_end` = 1: la PC se apago o cambio de red
-- con el corte abierto, asi que no se sabe cuando volvio.
CREATE TABLE IF NOT EXISTS internet_outages (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    network      TEXT NOT NULL DEFAULT '',
    cause        TEXT NOT NULL,
    last_ok_at   DATETIME,
    started_at   DATETIME NOT NULL,
    last_bad_at  DATETIME NOT NULL,
    ended_at     DATETIME,
    unknown_end  INTEGER NOT NULL DEFAULT 0,
    -- Por que no se sabe el final: 'sin_red', 'otra_red', 'reloj', 'apagada' o
    -- NULL (la app o la PC se detuvo). back_by: primera medicion buena despues.
    end_reason   TEXT,
    back_by      DATETIME,
    alert_id     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_outages_start ON internet_outages(started_at DESC);

-- Resumen por dia local y red: se conserva mucho mas que las muestras.
CREATE TABLE IF NOT EXISTS internet_daily (
    day             TEXT NOT NULL,
    network         TEXT NOT NULL,
    observed_ms     INTEGER NOT NULL DEFAULT 0,
    down_ms         INTEGER NOT NULL DEFAULT 0,
    outages         INTEGER NOT NULL DEFAULT 0,
    samples         INTEGER NOT NULL DEFAULT 0,
    latency_p50_ms  REAL,
    latency_p95_ms  REAL,
    loss_avg_pct    REAL,
    PRIMARY KEY (day, network)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS speed_tests (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp          DATETIME NOT NULL,
    network            TEXT NOT NULL DEFAULT '',
    medium             TEXT,
    signal_pct         INTEGER,
    download_mbps      REAL,
    upload_mbps        REAL,
    latency_ms         REAL,
    jitter_ms          REAL,
    loaded_latency_ms  REAL,
    truncated          INTEGER NOT NULL DEFAULT 0,
    server             TEXT
);
CREATE INDEX IF NOT EXISTS idx_speed_time ON speed_tests(timestamp DESC);

-- Medidor de cobertura: lo que dio el Wi-Fi en cada sitio de la casa.
CREATE TABLE IF NOT EXISTS wifi_spots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   DATETIME NOT NULL,
    place       TEXT NOT NULL,
    ssid        TEXT,
    bssid       TEXT,
    band        TEXT,
    channel     INTEGER,
    signal_pct  INTEGER,
    rssi_dbm    INTEGER,
    rx_mbps     REAL,
    tx_mbps     REAL,
    router_ms   REAL,
    loss_pct    REAL
);

-- Que cambio en cada equipo (puerto nuevo, fabricante, tipo, dos MAC en su IP).
CREATE TABLE IF NOT EXISTS device_changes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id  INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    timestamp  DATETIME NOT NULL,
    kind       TEXT NOT NULL,
    before     TEXT,
    after      TEXT
);
CREATE INDEX IF NOT EXISTS idx_changes_device_time
    ON device_changes(device_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_changes_time ON device_changes(timestamp);

-- Incidencias de los equipos vigilados (agent/watch_guard.py). Abierta =
-- ended_at NULL. Es estado, no historial: reiniciar la app no repite el aviso.
CREATE TABLE IF NOT EXISTS watch_incidents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id    INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,              -- 'caida' | 'inestable'
    since        DATETIME NOT NULL,          -- ultima vez que se vio bien
    detected_at  DATETIME NOT NULL,
    alert_id     INTEGER,                    -- NULL = no se aviso (ya faltaba al vigilarlo)
    ended_at     DATETIME
);
CREATE INDEX IF NOT EXISTS idx_incidents_device ON watch_incidents(device_id, kind, ended_at);

-- Puertos de cada equipo (agent/port_review.py). state: 'abierto' | 'cerrado' (lo
-- rechaza) | 'mudo' (el equipo contesta, ese puerto no). closed_at = arreglado.
CREATE TABLE IF NOT EXISTS device_ports (
    device_id     INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    port          INTEGER NOT NULL,
    state         TEXT NOT NULL,
    first_seen    DATETIME NOT NULL,
    last_open     DATETIME NOT NULL,
    last_checked  DATETIME NOT NULL,
    closed_at     DATETIME,
    banner        TEXT,                      -- lo que dice al conectarse, sin pedirselo
    PRIMARY KEY (device_id, port)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS port_reviews (
    device_id    INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    level        TEXT NOT NULL,              -- 'rapida' | 'completa'
    reviewed_at  DATETIME NOT NULL,
    checked      INTEGER NOT NULL,
    answered     INTEGER NOT NULL,           -- 0: no contesto a nada, no se sabe
    answered_at  DATETIME,                   -- la ultima que si contesto: con ella se compara
    complete     INTEGER NOT NULL
);

-- Puntos debiles que el dueno ya reviso y acepta (clave estable del hallazgo).
CREATE TABLE IF NOT EXISTS security_accepted (
    key          TEXT PRIMARY KEY,
    accepted_at  DATETIME NOT NULL,
    note         TEXT NOT NULL DEFAULT ''
) WITHOUT ROWID;

-- ---------------------------------------------------------------------------
-- v9: lo que la revision de puertos recuerda ademas del resultado.
-- ---------------------------------------------------------------------------
-- Redes ("cidr@MAC-del-router") donde alguien hizo una revision A MANO. Lo que se
-- hace solo no entra en ninguna otra: el portatil tambien va a la de un cafe.
CREATE TABLE IF NOT EXISTS port_networks (
    network      TEXT PRIMARY KEY,
    reviewed_at  DATETIME NOT NULL
) WITHOUT ROWID;
-- Equipos que alguien reviso A MANO: el repaso los sigue comprobando aunque no esten
-- registrados. A los que solo miro la automatica, no: dejan de mirarse al quitarles el nombre.
CREATE TABLE IF NOT EXISTS port_by_hand (
    device_id    INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    reviewed_at  DATETIME NOT NULL
);
-- Cuando le toca otra vez a cada equipo la revision automatica.
CREATE TABLE IF NOT EXISTS port_schedule (
    device_id  INTEGER PRIMARY KEY REFERENCES devices(id) ON DELETE CASCADE,
    next_at    DATETIME NOT NULL
);
-- Puertos recien abiertos cuyo aviso aun no ha salido. Se borra al avisar o al cerrarse.
CREATE TABLE IF NOT EXISTS port_alerts (
    device_id  INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    port       INTEGER NOT NULL,
    PRIMARY KEY (device_id, port)
) WITHOUT ROWID;
