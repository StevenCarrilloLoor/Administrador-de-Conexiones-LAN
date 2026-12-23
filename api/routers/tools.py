"""Endpoints de utilidades y seguridad (Fase 3):
exportacion CSV/JSON, Wake-on-LAN, notificaciones y defensa anti-spoofing."""
from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import io
import ipaddress
import json as _json
import re
from typing import Iterable, Iterator, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from agent.en_palabras import varios
from db.repositories import iso, parse_iso, utcnow

from ..logging_setup import audit

router = APIRouter(tags=["tools"])


# --------------------------------------------------------------------------- #
# Exportacion CSV / JSON
# --------------------------------------------------------------------------- #
# Primer caracter con el que una hoja de calculo trata la celda como formula.
# Los nombres los publica cada equipo (mDNS, titulo HTTP, alias del router): un
# movil ajeno llamado "=HYPERLINK(...)" no debe ejecutar nada al abrir la
# exportacion. Se antepone un apostrofo, que Excel muestra como texto.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# Tambien se protege lo que YA empieza por apostrofo: si no, el nombre "'=x"
# salia igual que la proteccion de "=x" y al reimportarlo perdia el apostrofo.
# La importacion quita exactamente un apostrofo delante de cualquiera de estos.
_PROTEGIDO = _FORMULA_START + ("'",)


def _celda(value, *, excel: bool):
    if isinstance(value, str):
        return "'" + value if value.startswith(_PROTEGIDO) else value
    if excel and isinstance(value, float):
        # Excel en espanol lee "12.5" como 125 o como una fecha.
        return str(value).replace(".", ",")
    return value


def _ip_excel(value):
    """IPv4 como formula de texto ="192.168.1.10" para la variante Excel.

    Excel en espanol toma el punto como separador de miles: 192.168.100.157 se
    abria como el numero 192168100157 y la celda salia como "##########". La
    formula ="..." la deja como texto. Lo que no es una IPv4 valida va como
    cualquier otra celda (con su proteccion contra formulas).
    """
    if isinstance(value, str):
        try:
            ipaddress.IPv4Address(value)
        except ValueError:
            pass
        else:
            return f'="{value}"'
    return _celda(value, excel=True)


def _fila_csv(r: dict, fields: list[str], *, excel: bool) -> dict:
    return {k: _ip_excel(r.get(k)) if excel and k == "ip" else _celda(r.get(k), excel=excel)
            for k in fields}


def _csv(rows: list[dict], fields: list[str], *, excel: bool = False) -> str:
    """CSV estandar (coma, UTF-8) o para Excel en espanol.

    La variante Excel usa punto y coma (el separador de listas de Windows en
    espanol: con comas, Excel lo abre todo en una sola columna), coma decimal y
    BOM UTF-8 (sin el, Excel lee las tildes como Windows-1252 y salen rotas).
    La columna `ip` va como texto (ver _ip_excel).
    """
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore",
                       delimiter=";" if excel else ",")
    w.writeheader()
    for r in rows:
        w.writerow(_fila_csv(r, fields, excel=excel))
    texto = buf.getvalue()
    return "\ufeff" + texto if excel else texto


# ?excel=1: la variante para abrir con doble clic en Excel (ver _csv).
_EXCEL = Query(default=False)


def _csv_name(base: str, excel: bool) -> str:
    return f"{base}_excel.csv" if excel else f"{base}.csv"


def _attachment(content: str, filename: str, media: str) -> Response:
    return Response(content, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _enriched_devices(request: Request) -> list[dict]:
    # La misma lista que GET /api/devices. Antes se montaba aparte y sin la
    # peticion, asi que los equipos de una red enrutada se exportaban como
    # "Red anterior" aunque el panel los mostrara bien.
    from .devices import build_device_list
    return build_device_list(request.app.state, request)


@router.get("/api/export/devices.json")
def export_devices_json(request: Request):
    data = _enriched_devices(request)
    return _attachment(_json.dumps(data, ensure_ascii=False, indent=2),
                       "dispositivos.json", "application/json")


@router.get("/api/export/devices.csv")
def export_devices_csv(request: Request, excel: bool = _EXCEL):
    rows = _enriched_devices(request)
    # En la variante Excel la coma es el decimal: "22,80" se abria como el
    # numero 22,8 y "5000,7000" como 5000,7 (puertos que no existen).
    sep_puertos = " / " if excel else ","
    for row in rows:
        row["services"] = _json.dumps(row.get("services") or [], ensure_ascii=False)
        row["open_ports"] = sep_puertos.join(str(value) for value in row.get("open_ports") or [])
    fields = ["id", "mac", "ip", "network_label", "network_cidr", "network_active",
              "hostname", "vendor", "device_type", "custom_name",
              "device_group", "is_random_mac", "first_seen", "last_seen",
              "is_blocked", "detected_name", "detected_manufacturer", "detected_model",
              "detected_type", "identity_confidence", "services", "open_ports",
              "reachable", "latency_ms", "packet_loss_pct", "metric_at",
              "connected_since", "last_disconnected", "current_session_seconds",
              "last_session_seconds", "connection_count", "connections_24h",
              "connections_7d", "recently_connected", "long_connection",
              "is_new_device",
              # Al final para no mover las columnas que ya usaba quien importe el CSV.
              "display_name", "is_self", "notes",
              # Identidad del usuario y explicacion (v7).
              "custom_type", "owner", "trust", "effective_type", "name_source",
              "identity_summary", "unknown_reason"]
    return _attachment(_csv(rows, fields, excel=excel),
                       _csv_name("dispositivos", excel), "text/csv")


# Un `limit` negativo llegaba tal cual al LIMIT de SQLite, que lo interpreta como
# "sin limite": `?limit=-1` volcaba el historial entero en memoria de una vez.
_EXPORT_LIMIT = Query(default=5000, ge=1, le=100000)


@router.get("/api/export/events.json")
def export_events_json(request: Request, limit: int = _EXPORT_LIMIT):
    data = request.app.state.event_repo.recent(limit=limit)
    return _attachment(_json.dumps(data, ensure_ascii=False, indent=2),
                       "eventos.json", "application/json")


_SUCESOS = {"connected": "Se conectó", "disconnected": "Se desconectó", "ip_changed": "Cambió de IP"}


@router.get("/api/export/events.csv")
def export_events_csv(request: Request, limit: int = _EXPORT_LIMIT,
                      excel: bool = _EXCEL, legible: bool = Query(default=False)):
    """``legible``: nombre del equipo, hora local y el suceso en palabras, para leerlo
    en Excel. Sin el, las columnas en bruto de siempre (UTC), para otros programas."""
    st = request.app.state
    rows = st.event_repo.recent(limit=limit)
    if legible:
        from .devices import _local_tz, visible_name
        tz, perfiles = _local_tz(st), st.profile_repo.map_all()
        equipos = {int(d["id"]): d for d in st.device_repo.all()}
        filas = []
        for r in rows:
            equipo = equipos.get(int(r["device_id"])) or {}
            cuando = parse_iso(r["timestamp"])
            filas.append({
                "fecha": cuando.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S") if cuando else "",
                "equipo": visible_name(equipo, perfiles.get(int(r["device_id"]))) if equipo
                else f"Equipo olvidado #{r['device_id']}",
                "dueño": equipo.get("owner") or "", "mac": equipo.get("mac") or "",
                "suceso": _SUCESOS.get(r["event_type"], r["event_type"]), "detalle": r.get("detail") or ""})
        return _attachment(_csv(filas, ["fecha", "equipo", "dueño", "mac", "suceso", "detalle"], excel=excel),
                           _csv_name("eventos_legible", excel), "text/csv")
    fields = ["id", "device_id", "event_type", "detail", "timestamp"]
    return _attachment(_csv(rows, fields, excel=excel),
                       _csv_name("eventos", excel), "text/csv")


# Presencia por dia: los mismos numeros que la tira de 30/90 dias del panel.
_PRESENCE_DAYS = Query(default=30, ge=1, le=366)
_PRESENCE_FIELDS = [
    "device_id", "name", "mac", "ip", "basis", "day", "state",
    "online_seconds", "absent_seconds", "observed_seconds", "blocked_seconds",
    "presence_pct", "connections", "samples", "icmp_response_pct",
    "tcp_confirmed_pct", "silent_present_pct",
    "latency_p50_ms", "latency_p95_ms", "latency_max_ms",
]


def _presence_export(request: Request, days: int) -> tuple[dict, Iterator[dict]]:
    """Presencia de todos los equipos en los ultimos `days` dias.

    Devuelve la cabecera (dias, hoy, desde cuando se registra, hora) y un
    generador con un equipo cada vez: su resumen de la ventana y sus dias
    conocidos (los anteriores a su primera deteccion se omiten: no son datos
    de nadie). El calculo es el de GET /api/devices/{id}/presence.

    Va equipo a equipo para poder responder en streaming: con 2000 equipos y
    366 dias, montarlo todo en memoria (y luego el JSON con sangria) llegaba a
    2 GB en el servidor y dejaba la portada hasta 20 s sin responder. Los
    datos de cada equipo se leen con su propia consulta (por clave primaria),
    asi que no se retiene la ventana entera ni una transaccion abierta
    mientras dura la descarga. Lo que puede fallar al empezar (la lista de
    equipos, el estado) se lee antes de devolver nada.
    """
    from datetime import datetime, timezone

    from agent.presence_daily import last_days, local_day, presence_report
    from .devices import _local_tz, _presence_basis, visible_name

    st = request.app.state
    tz = _local_tz(st)
    now = datetime.now(timezone.utc)
    ventana = last_days(local_day(now, tz), days)
    perfiles = st.profile_repo.map_all()
    since = st.daily_repo.state()["since"]
    filas = st.device_repo.all()
    cabecera = {"days": days, "today": local_day(now, tz), "tracking_since": since,
                "generated_at": now.isoformat()}

    def equipos() -> Iterator[dict]:
        for row in filas:
            device_id = int(row["id"])
            informe = presence_report(
                row, st.daily_repo.for_device(device_id, ventana), days=days, now=now,
                tz=tz, tracking_since=since, basis=_presence_basis(st, row.get("ip")),
            )
            conocidos = [d for d in informe["series"] if d["state"] != "antes_de_conocerse"]
            if not conocidos:
                continue
            yield {
                "device_id": device_id,
                "name": visible_name(row, perfiles.get(device_id)),
                "mac": row.get("mac"),
                "ip": row.get("ip"),
                "basis": informe["basis"],
                "summary": informe["summaries"][str(days)],
                "series": conocidos,
            }
    return cabecera, equipos()


# Tamano minimo de cada trozo de una descarga en streaming: muchos trozos
# pequenos (un equipo con un solo dia) serian muchos envios por la red.
_TROZO = 256 * 1024


def _en_trozos(textos: Iterable[str]) -> Iterator[str]:
    pendiente, tamano = [], 0
    for texto in textos:
        pendiente.append(texto)
        tamano += len(texto)
        if tamano >= _TROZO:
            yield "".join(pendiente)
            pendiente, tamano = [], 0
    if pendiente:
        yield "".join(pendiente)


def _descarga(trozos: Iterable[str], filename: str, media: str) -> StreamingResponse:
    return StreamingResponse(_en_trozos(trozos), media_type=media,
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _presence_json(cabecera: dict, equipos: Iterable[dict]) -> Iterator[str]:
    """El mismo objeto de siempre, con "devices" al final, escrito por partes.

    JSON compacto: con sangria ocupaba 480 MB para 2000 equipos x 366 dias,
    5 veces el CSV con los mismos datos.
    """
    compacto = {"ensure_ascii": False, "separators": (",", ":")}
    yield _json.dumps(cabecera, **compacto)[:-1] + ',"devices":['
    for n, equipo in enumerate(equipos):
        yield ("," if n else "") + _json.dumps(equipo, **compacto)
    yield "]}"


def _presence_csv(equipos: Iterable[dict], *, excel: bool) -> Iterator[str]:
    """Las mismas filas y bytes que _csv(), una fila por equipo y dia, por partes."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=_PRESENCE_FIELDS, extrasaction="ignore",
                       delimiter=";" if excel else ",")
    if excel:
        buf.write("\ufeff")
    w.writeheader()
    for equipo in equipos:
        comun = {k: equipo[k] for k in ("device_id", "name", "mac", "ip", "basis")}
        for dia in equipo["series"]:
            w.writerow(_fila_csv({**comun, **dia}, _PRESENCE_FIELDS, excel=excel))
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate()
    resto = buf.getvalue()
    if resto:
        yield resto


@router.get("/api/export/presence.json")
def export_presence_json(request: Request, days: int = _PRESENCE_DAYS):
    cabecera, equipos = _presence_export(request, days)
    return _descarga(_presence_json(cabecera, equipos),
                     f"presencia_{days}d.json", "application/json")


@router.get("/api/export/presence.csv")
def export_presence_csv(request: Request, days: int = _PRESENCE_DAYS,
                        excel: bool = _EXCEL):
    _, equipos = _presence_export(request, days)
    return _descarga(_presence_csv(equipos, excel=excel),
                     _csv_name(f"presencia_{days}d", excel), "text/csv")


# --------------------------------------------------------------------------- #
# Importacion de nombres, grupos y notas desde CSV
# --------------------------------------------------------------------------- #
# El archivo viaja en base64 dentro de un JSON y no como cuerpo text/csv: un
# POST text/plain o text/csv es una peticion "simple" que cualquier web abierta
# en el navegador podria lanzar contra la app; application/json exige permiso
# previo (CORS) y la app no lo concede a nadie.
_IMPORT_MAX_BYTES = 1_000_000
_IMPORT_MAX_ROWS = 5000

# Cabecera (en minusculas) -> campo. Valen las columnas de la exportacion de
# dispositivos y sus equivalentes en espanol para un CSV escrito a mano.
_IMPORT_HEADERS = {
    "mac": "mac", "dirección mac": "mac", "direccion mac": "mac",
    "id": "id",
    "custom_name": "custom_name", "nombre": "custom_name",
    "device_group": "device_group", "grupo": "device_group",
    "notes": "notes", "notas": "notes",
    "custom_type": "custom_type", "tipo": "custom_type",
    "owner": "owner", "dueño": "owner", "dueno": "owner",
    "trust": "trust", "confianza": "trust",
}
_IMPORT_FIELDS = ("custom_name", "device_group", "notes", "custom_type", "owner", "trust")
# Los mismos limites que PATCH /api/devices/{id} (DeviceUpdateIn).
_IMPORT_LIMITS = {"custom_name": 120, "device_group": 60, "notes": 2000,
                  "custom_type": 60, "owner": 60, "trust": 20}
# Lo que alguien escribiria en Excel. Antes, «es mío» se guardaba como «sin
# revisar» aunque la vista previa dijera «Quedará: es mío».
_IMPORT_TRUST = {"": "", "mio": "mio", "mío": "mio", "es mío": "mio", "es mio": "mio", "tuyo": "mio",
                 "casa": "casa", "de casa": "casa", "es de casa": "casa",
                 "visita": "visita", "una visita": "visita", "es una visita": "visita",
                 "desconocido": "desconocido", "no lo conozco": "desconocido", "sin revisar": "", "por revisar": ""}
_IMPORT_LABELS = {"custom_name": "nombre", "device_group": "grupo", "notes": "notas",
                  "custom_type": "tipo", "owner": "dueño", "trust": "confianza"}
# Longitud del base64 de un archivo de _IMPORT_MAX_BYTES (sin espacios: el
# decodificador estricto no los admite). Uno mas largo siempre pasa del limite.
_IMPORT_MAX_B64 = -(-_IMPORT_MAX_BYTES // 3) * 4


def _demasiado_grande() -> HTTPException:
    return HTTPException(status_code=413, detail=(
        f"El archivo supera {_IMPORT_MAX_BYTES // 1_000_000} MB."))


class LabelsImportIn(BaseModel):
    # Sin max_length: Pydantic respondia con un 422 en ingles que copiaba el
    # archivo entero en "input" (1,8 MB de respuesta) a partir de 1.000.006
    # bytes, y con el 413 propio por debajo. El tamano se comprueba a mano en
    # la ruta, antes de decodificar, con el mismo 413 para todo lo que pase.
    content_b64: str = Field(min_length=1)
    apply: bool = False
    # `preview_id` de la vista previa que vio el usuario. Si se da, solo se
    # aplica cuando los cambios siguen siendo exactamente esos.
    expected: Optional[str] = Field(default=None, max_length=64)


def _decode_import(raw: bytes) -> tuple[str, str]:
    """Texto del archivo y su codificacion.

    Excel guarda "CSV (delimitado por comas)" en Windows-1252 y "CSV UTF-8" con
    BOM; "Texto Unicode" es UTF-16. Se prueba en ese orden de certeza.
    """
    if raw.startswith(b"PK\x03\x04"):
        raise HTTPException(status_code=422, detail=(
            "Es un libro de Excel (.xlsx), no un CSV. En Excel: Archivo › Guardar "
            "como › «CSV UTF-8 (delimitado por comas)» y carga ese archivo."))
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        pass
    if b"\x00" not in raw:
        try:
            return raw.decode("cp1252"), "windows-1252"
        except UnicodeDecodeError:
            pass
    raise HTTPException(status_code=422, detail=(
        "El archivo no parece un CSV de texto (UTF-8 o Windows-1252)."))


def _linea_en_blanco(linea: str) -> bool:
    """Sin nada mas que espacios, separadores y comillas (Excel deja filas ';;;')."""
    return not linea.strip(" \t;,\"\ufeff\u00a0\v\f")


def _delimiter(texto: str) -> str:
    """Separador de la cabecera: Excel en espanol usa ';', el estandar ','."""
    cabecera = next((linea for linea in texto.splitlines() if not _linea_en_blanco(linea)), "")
    cuentas = {sep: cabecera.count(sep) for sep in (";", ",", "\t")}
    mejor = max(cuentas, key=lambda sep: cuentas[sep])
    return mejor if cuentas[mejor] else ","


# Lo que hace Excel en espanol (comprobado con el de esta PC, es-EC) al abrir un
# CSV con doble clic y volver a guardarlo: 0991234567 -> 991234567 (un celular
# pierde el 0), 123456789012 -> 1,23457E+11, 1e5 -> 1,00E+05, 12/05 y 12-5 ->
# 12-may, 12/05/2026 -> 12/5/2026, 2026-10-06 -> 6/10/2026. En cambio 1.5, 3,14,
# 10:30, 50% y cualquier texto con letras se conservan. Ese cambio no lo hizo el
# usuario: se senala en la vista previa y no se aplica.
_NUMERICO = re.compile(r"^[+-]?\d[\d.,]*(?:e[+-]?\d+)?$", re.IGNORECASE)
_CIENTIFICO = re.compile(r"^[+-]?\d+(?:,\d+)?E[+-]\d+$")
_FECHA_TEXTO = re.compile(r"^\d{1,4}[/-]\d{1,2}(?:[/-]\d{1,4})?$")
_FECHA_EXCEL = re.compile(r"^(?:\d{1,2}-[^\W\d_]{3,4}\.?(?:-\d{2,4})?|\d{1,2}/\d{1,2}/\d{2,4})$")


def _cabe_en_cp1252(caracter: str) -> bool:
    try:
        caracter.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def _sustituido_por_ansi(antes: str, despues: str) -> bool:
    """Si `despues` es `antes` guardado en Windows-1252 por Excel.

    "CSV (delimitado por comas)" guarda en ANSI y cambia por '?' lo que no
    cabe: 'Ñandú ☕ 日本 😀' quedaba 'Ñandú ? ?? ??' (comprobado con el Excel
    de esta PC). Un caracter fuera del plano basico (emoji) son dos unidades
    UTF-16 y puede salir como uno o dos '?'. Solo cuenta si algo se sustituyo.

    Se recorre `antes` una sola vez llevando las posiciones de `despues` a las
    que se puede haber llegado. Con una expresion regular ('\\?\\??' por emoji),
    una fila con 30 emojis seguidos y una racha de '?' que no encajaba probaba
    2^30 combinaciones y paraba el servidor entero.

    Esas posiciones forman siempre un intervalo [lo, hi] y todo lo que hay entre
    lo y hi-1 son '?' (solo se ensancha al consumir '?'); por eso basta llevar
    los dos extremos y el coste es lineal.
    """
    # Cada caracter da uno ('?' o el mismo) y un emoji como mucho dos.
    largos = sum(1 for c in antes if ord(c) > 0xFFFF)
    if not len(antes) <= len(despues) <= len(antes) + largos:
        return False
    lo = hi = 0
    sustituye = False
    n = len(despues)
    for caracter in antes:
        cabe = _cabe_en_cp1252(caracter)
        if cabe and caracter != "?":
            # Solo la posicion hi puede tener este caracter: las de antes son '?'.
            if hi < n and despues[hi] == caracter:
                lo = hi = hi + 1
                continue
            return False
        # Un '?' literal, o un caracter que Excel cambio por uno o dos '?'.
        sustituye = sustituye or not cabe
        hay_en_hi = hi < n and despues[hi] == "?"
        if lo == hi and not hay_en_hi:
            return False
        nuevo_hi = hi + 1 if hay_en_hi else hi
        if (not cabe and ord(caracter) > 0xFFFF and hay_en_hi
                and hi + 1 < n and despues[hi + 1] == "?"):
            nuevo_hi = hi + 2
        lo, hi = lo + 1, nuevo_hi
    return sustituye and lo <= n <= hi


def _excel_lo_altero(antes: str, despues: str, codificacion: str = "") -> bool:
    """Si `despues` es lo que Excel hace con `antes` al guardar un CSV."""
    if not antes or antes == despues:
        return False
    if antes.isdigit() and antes.startswith("0") and despues == (antes.lstrip("0") or "0"):
        return True
    if _NUMERICO.match(antes) and _CIENTIFICO.match(despues):
        return True
    if codificacion == "windows-1252" and _sustituido_por_ansi(antes, despues):
        return True
    return bool(_FECHA_TEXTO.match(antes) and _FECHA_EXCEL.match(despues))


# Lo que la exportacion protege con un apostrofo delante (ver _PROTEGIDO). El
# retorno de carro ya llega aqui convertido en salto de linea.
_DESPROTEGER = "".join(_PROTEGIDO) + "\n"


def _import_value(texto: str) -> str:
    valor = texto.replace("\r\n", "\n").replace("\r", "\n").strip()
    # Deshace la proteccion de la exportacion ('=algo -> =algo, ''x -> 'x,
    # '<tab>x -> <tab>x): quita UN apostrofo, el que puso la exportacion.
    if valor.startswith("'") and valor[1:2] and valor[1] in _DESPROTEGER:
        valor = valor[1:]
    return valor


def _labels_import(st, raw: bytes) -> dict:
    """Cruza el CSV con el inventario y calcula los cambios (sin guardarlos)."""
    if len(raw) > _IMPORT_MAX_BYTES:
        raise _demasiado_grande()
    texto, codificacion = _decode_import(raw)
    separador = _delimiter(texto)
    # strict: una comilla sin cerrar al final del archivo es un error. Sin el,
    # el modulo csv se tragaba en silencio las filas siguientes dentro de una
    # sola celda (el nombre del primer equipo pasaba a ser "abc\nA4:16:...,x"
    # y el segundo equipo desaparecia del informe sin error).
    lector = csv.reader(io.StringIO(texto, newline=""), delimiter=separador, strict=True)
    try:
        return _labels_from_rows(st, lector, separador, codificacion)
    except csv.Error as exc:
        # Una comilla sin cerrar se traga el resto del archivo como una sola
        # celda hasta pasar el limite del modulo csv (131072 caracteres) o
        # hasta el final del archivo.
        raise HTTPException(status_code=422, detail=(
            f"No se puede leer el archivo cerca de la línea {lector.line_num}: "
            "una celda es demasiado larga o tiene una comilla sin cerrar "
            "(o mal puesta).")) from exc


# Nombre legible de cada campo para los mensajes de la cabecera.
_IMPORT_CAMPO = {"mac": "MAC", "id": "id", **_IMPORT_LABELS}


def _labels_from_rows(st, lector, separador: str, codificacion: str) -> dict:
    from .devices import normalize_mac, visible_name

    # Las filas en blanco (o solo con separadores) antes de la cabecera se
    # saltan, como hace _delimiter; antes la primera, vacia, se tomaba por
    # cabecera y se respondia "El archivo está vacío." Los numeros de fila
    # siguen siendo los del archivo (los de Excel): cuentan las saltadas.
    cabecera, linea_cabecera = None, 0
    for linea_cabecera, celdas in enumerate(lector, start=1):
        if not all(_linea_en_blanco(celda) for celda in celdas):
            cabecera = celdas
            break
    if not cabecera:
        raise HTTPException(status_code=422, detail="El archivo está vacío.")
    columnas: dict[str, int] = {}
    titulos: dict[str, str] = {}
    for posicion, nombre in enumerate(cabecera):
        titulo = nombre.strip().strip("\ufeff").strip()
        campo = _IMPORT_HEADERS.get(titulo.lower())
        if not campo:
            continue
        if campo in columnas:
            # Antes se usaba la primera sin avisar: "mac,custom_name,nombre"
            # decia que el archivo coincidia aunque «nombre» traia otro valor.
            raise HTTPException(status_code=422, detail=(
                f"Las columnas «{titulos[campo]}» (columna {columnas[campo] + 1}) y "
                f"«{titulo}» (columna {posicion + 1}) van al mismo campo "
                f"({_IMPORT_CAMPO[campo]}): deja solo una."))
        columnas[campo], titulos[campo] = posicion, titulo
    if "mac" not in columnas and "id" not in columnas:
        raise HTTPException(status_code=422, detail=(
            "Falta la columna «mac» (o «id») para saber a qué equipo va cada fila."))
    editables = [campo for campo in _IMPORT_FIELDS if campo in columnas]
    if not editables:
        raise HTTPException(status_code=422, detail=(
            "No hay nada que importar: faltan las columnas «custom_name», "
            "«device_group» o «notes» (o «nombre», «grupo», «notas»)."))

    equipos = st.device_repo.all()
    por_mac = {}
    for row in equipos:
        mac = normalize_mac(row.get("mac"))
        if mac:
            por_mac.setdefault(mac, row)
    por_id = {int(row["id"]): row for row in equipos}
    perfiles = st.profile_repo.map_all()

    cambios, sin_cambio, no_encontrados, errores, alterados = [], 0, [], [], []
    vistos: dict[int, int] = {}
    filas = 0
    for numero, celdas in enumerate(lector, start=linea_cabecera + 1):
        if not any(celda.strip() for celda in celdas):
            continue
        filas += 1
        if filas > _IMPORT_MAX_ROWS:
            raise HTTPException(status_code=413, detail=(
                f"El archivo tiene más de {_IMPORT_MAX_ROWS} filas."))

        def celda(campo: str) -> Optional[str]:
            """None si la fila no llega a esa columna (no es lo mismo que vacia)."""
            posicion = columnas.get(campo)
            return celdas[posicion] if posicion is not None and posicion < len(celdas) else None

        # La MAC manda: el id de otra instalacion no es el mismo equipo.
        mac_texto = (celda("mac") or "").strip()
        row, clave = None, ""
        if mac_texto:
            mac = normalize_mac(mac_texto)
            if not mac:
                errores.append({"row": numero, "reason": f"MAC no válida: {mac_texto[:40]}"})
                continue
            clave, row = mac, por_mac.get(mac)
        elif (celda("id") or "").strip():
            clave = celda("id").strip()
            try:
                row = por_id.get(int(clave))
            except ValueError:
                errores.append({"row": numero, "reason": f"id no válido: {clave[:40]}"})
                continue
        else:
            errores.append({"row": numero, "reason": "Sin MAC ni id."})
            continue
        if row is None:
            no_encontrados.append({"row": numero, "key": clave[:40]})
            continue
        device_id = int(row["id"])
        if device_id in vistos:
            errores.append({"row": numero, "reason": (
                f"El equipo ya aparece en la fila {vistos[device_id]}; se usa esa.")})
            continue

        nuevos, de_excel, demasiado_largo = {}, [], None
        for campo in editables:
            crudo = celda(campo)
            if crudo is None:            # fila mas corta que la cabecera: no se toca
                continue
            valor = _import_value(crudo)
            if len(valor) > _IMPORT_LIMITS[campo]:
                demasiado_largo = (f"El campo {_IMPORT_LABELS[campo]} supera "
                                   f"{_IMPORT_LIMITS[campo]} caracteres.")
                break
            if campo == "trust":
                conocida = _IMPORT_TRUST.get(" ".join(valor.lower().split()))
                if conocida is None:
                    demasiado_largo = (f"No se entiende la confianza «{valor}»: escribe mio, casa, visita "
                                       "o desconocido, o déjala vacía.")
                    break
                valor = conocida
            antes = str(row.get(campo) or "")
            if valor == antes:
                continue
            if _excel_lo_altero(antes, valor, codificacion):
                de_excel.append({"row": numero, "device_id": device_id,
                                 "field": campo, "before": antes, "after": valor})
                continue
            nuevos[campo] = {"before": antes, "after": valor}
        if demasiado_largo:
            # Una fila rechazada no "usa" el equipo: otra fila suya puede valer.
            errores.append({"row": numero, "reason": demasiado_largo})
            continue
        vistos[device_id] = numero
        alterados.extend(de_excel)
        if not nuevos:
            sin_cambio += 1
            continue
        cambios.append({
            "row": numero, "device_id": device_id, "mac": row.get("mac"),
            "name": visible_name(row, perfiles.get(device_id)), "fields": nuevos,
        })

    return {
        "rows": filas, "columns": editables,
        "key": "mac" if "mac" in columnas else "id",
        "delimiter": separador, "encoding": codificacion,
        "changes": cambios, "unchanged": sin_cambio,
        "not_found": no_encontrados, "errors": errores,
        "excel_altered": alterados,
        "preview_id": _huella(cambios),
    }


def _huella(cambios: list[dict]) -> str:
    """Identifica un conjunto de cambios: equipo, campo, antes y despues."""
    clave = sorted((c["device_id"], campo, v["before"], v["after"])
                   for c in cambios for campo, v in c["fields"].items())
    return hashlib.blake2b(_json.dumps(clave, ensure_ascii=False).encode("utf-8"),
                           digest_size=16).hexdigest()


@router.post("/api/import/labels")
def import_labels(body: LabelsImportIn, request: Request):
    """Nombres, grupos y notas desde un CSV (el de la exportacion, editado).

    Con `apply=false` solo describe los cambios; con `apply=true` los guarda
    todos en una transaccion. Las filas se cruzan por MAC (o por id si el archivo
    no trae MAC) y solo se tocan las columnas que trae el archivo: una celda
    vacia en una de esas columnas quita el valor (una fila mas corta que la
    cabecera no toca las columnas a las que no llega). Lo que Excel altera al
    guardar (ceros a la izquierda, numeros largos, fechas, los '?' de un CSV
    guardado en ANSI) no se aplica: va en `excel_altered`. Con `expected` (el
    `preview_id` de la vista previa) solo se aplica si los cambios siguen
    siendo esos; si no, 409 con la vista nueva.
    """
    if len(body.content_b64) > _IMPORT_MAX_B64:
        raise _demasiado_grande()
    try:
        raw = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail="El contenido no es base64 válido.")
    st = request.app.state
    informe = _labels_import(st, raw)
    if body.apply and body.expected and body.expected != informe["preview_id"]:
        # Entre la vista previa y "Aplicar" cambio el inventario (otra pestana,
        # una edicion, otra importacion): aplicar ahora guardaria cambios que el
        # usuario no vio. Se devuelve la vista previa nueva para revisarla.
        raise HTTPException(status_code=409, detail={
            "message": ("El inventario cambió desde la vista previa: revisa los "
                        "cambios de nuevo antes de aplicarlos."),
            "report": {**informe, "applied": False, "updated": 0},
        })
    aplicados = 0
    if body.apply and informe["changes"]:
        aplicados = st.device_repo.update_meta_many([
            (cambio["device_id"], {campo: valor["after"]
                                   for campo, valor in cambio["fields"].items()})
            for cambio in informe["changes"]
        ])
        # Como en PATCH: se anota cuanto cambio, no el texto (las notas pueden
        # llevar datos personales).
        audit("labels_import", rows=informe["rows"], changed=aplicados,
              columns=",".join(informe["columns"]))
    n = len(informe["changes"])
    if body.apply:
        mensaje = (f"{varios(aplicados, 'equipo actualizado', 'equipos actualizados')}." if n
                   else "No había nada que cambiar.")
    else:
        mensaje = _mensaje_previa(informe)
    return {**informe, "applied": bool(body.apply), "updated": aplicados,
            "message": mensaje}


def _mensaje_previa(informe: dict) -> str:
    """Resumen de la vista previa construido con los recuentos.

    Antes decia "El archivo coincide con el inventario" siempre que no hubiera
    cambios, tambien con 50 MAC desconocidas, con solo la cabecera o con todas
    las filas rechazadas. El panel compone su propio resumen; este lo leen los
    demas clientes de la API.
    """
    n, iguales = len(informe["changes"]), informe["unchanged"]
    aparte = []
    if informe["not_found"]:
        aparte.append(f"{varios(len(informe['not_found']), 'fila', 'filas')} sin equipo en el inventario")
    if informe["errors"]:
        aparte.append(f"{varios(len(informe['errors']), 'fila que no se puede', 'filas que no se pueden')} usar")
    if informe["excel_altered"]:
        aparte.append(f"{varios(len(informe['excel_altered']), 'valor que Excel alteró y no se importa', 'valores que Excel alteró y no se importan')}")
    cola = f" Aparte: {', '.join(aparte)}." if aparte else ""
    if n:
        return f"{varios(n, 'equipo cambiaría', 'equipos cambiarían')}.{cola}"
    if not informe["rows"]:
        return "El archivo no tiene filas de datos: no hay nada que importar."
    if not iguales:
        motivo = ("Ninguna fila coincide con un equipo del inventario"
                  if informe["not_found"] and not informe["errors"]
                  else "Ninguna fila se pudo usar")
        return f"{motivo}: no hay cambios.{cola}"
    if aparte:
        return f"No hay cambios: {varios(iguales, 'fila coincide', 'filas coinciden')} con el inventario.{cola}"
    return "El archivo coincide con el inventario: no hay cambios."


# --------------------------------------------------------------------------- #
# Copias de seguridad de la base (ver db/backup.py)
# --------------------------------------------------------------------------- #
@router.get("/api/backup")
def backup_status(request: Request):
    return request.app.state.backup.status()


@router.post("/api/backup")
def backup_now(request: Request):
    """Rehace AHORA la copia de hoy (p. ej. antes de una importacion grande)."""
    import sqlite3

    from db.backup import BackupDisabled, VueltaPendiente
    try:
        estado = request.app.state.backup.backup_now()
    except (BackupDisabled, VueltaPendiente) as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo hacer la copia: {exc}")
    audit("backup_now", file=(estado.get("last") or {}).get("file"))
    return estado


class CopiaIn(BaseModel):
    file: str = Field(min_length=1, max_length=200)


@router.get("/api/backup/copies")
def backup_copies(request: Request):
    """Todas las copias que hay, con cuantos equipos, nombres y reglas lleva cada una,
    y lo que hay ahora, para comparar antes de volver a una."""
    st = request.app.state
    return {"copies": st.backup.listar(), "now": st.backup.ahora(), "schema_version": st.db.schema_version()}


@router.post("/api/backup/restore")
def backup_restore(body: CopiaIn, request: Request):
    """Vuelve a una copia. Se aplica al cerrar y abrir la aplicacion; lo de hoy se
    guarda antes y la contraseña sigue siendo la actual."""
    from db.backup import CopiaNoValida

    from .settings import _solo_local
    _solo_local(request)
    try:
        estado = request.app.state.backup.preparar_vuelta(body.file)
    except CopiaNoValida as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo preparar: {exc}") from exc
    audit("backup_restore_requested", file=body.file)
    return estado


@router.delete("/api/backup/restore")
def backup_restore_cancel(request: Request):
    from .settings import _solo_local
    _solo_local(request)
    audit("backup_restore_cancelled")
    return request.app.state.backup.cancelar_vuelta()


# --------------------------------------------------------------------------- #
# Estado de la base de datos
# --------------------------------------------------------------------------- #
@router.get("/api/maintenance/database")
def database_status(request: Request):
    """Tamano, version del esquema, filas por tabla y copias de seguridad."""
    from pathlib import Path
    st = request.app.state
    ruta = Path(st.db.path)

    def tamano(p: Path) -> int:
        try:
            return p.stat().st_size
        except OSError:
            return 0
    return {
        "path": str(ruta),
        "size": tamano(ruta),
        "wal_size": tamano(ruta.with_name(ruta.name + "-wal")),
        "schema_version": st.db.schema_version(),
        "tables": st.db.table_counts(),
        "backup": st.backup.status(),
    }


@router.post("/api/maintenance/database/check")
def database_check(request: Request):
    """Comprobacion de integridad (`quick_check`) a demanda."""
    import time
    inicio = time.perf_counter()
    mensajes = request.app.state.db.integrity_report()
    segundos = round(time.perf_counter() - inicio, 3)
    ok = mensajes == ["ok"]
    audit("database_check", ok=ok, seconds=segundos)
    return {"ok": ok, "messages": [] if ok else mensajes, "seconds": segundos}


# --------------------------------------------------------------------------- #
# Wake-on-LAN
# --------------------------------------------------------------------------- #
@router.post("/api/devices/{device_id}/wake")
def wake_device(device_id: int, request: Request):
    dev = request.app.state.device_repo.get(device_id)
    if not dev:
        raise HTTPException(status_code=404, detail="Dispositivo no encontrado")
    from agent.wol import wake
    result = wake(dev["mac"])
    audit("wake_on_lan", device_id=device_id, mac=dev["mac"], ok=result.get("ok"))
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("error", "fallo WoL"))
    return result


# --------------------------------------------------------------------------- #
# Notificaciones
# --------------------------------------------------------------------------- #
class NotifConfig(BaseModel):
    telegram_enabled: Optional[bool] = None
    telegram_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    ntfy_enabled: Optional[bool] = None
    ntfy_server: Optional[str] = None
    ntfy_topic: Optional[str] = None
    smtp_enabled: Optional[bool] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[str] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None
    smtp_to: Optional[str] = None
    smtp_tls: Optional[bool] = None

    @field_validator("smtp_port")
    @classmethod
    def _validar_smtp_port(cls, value):
        # Un puerto no numerico o fuera de 1..65535 se rechaza con 422 en vez de
        # guardarse crudo y dejar /api/notifications respondiendo 500 para
        # siempre. [control-CO4 / contrato-CO6]
        if value is None or value == "":
            return value
        try:
            numero = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("smtp_port debe ser un numero entre 1 y 65535.")
        if not (1 <= numero <= 65535):
            raise ValueError("smtp_port debe estar entre 1 y 65535.")
        return str(numero)


@router.get("/api/notifications")
def get_notifications(request: Request):
    nm = request.app.state.notifier
    return {"enabled": nm.enabled, "config": nm.public_config(), "missing": nm.missing(), "saved": nm.saved_secrets()}


@router.put("/api/notifications")
def set_notifications(body: NotifConfig, request: Request):
    settings = request.app.state.settings_repo
    nm = request.app.state.notifier
    for key, value in body.model_dump(exclude_none=True).items():
        # El token del bot y la contraseña SMTP se guardan cifrados en reposo.
        if key in nm.SECRETS:
            settings.set_secret(f"notif_{key}", str(value))
            continue
        settings.set(f"notif_{key}", "true" if value is True else
                     ("false" if value is False else str(value)))
    audit("notifications_config_updated")
    return {"enabled": nm.enabled, "config": nm.public_config(), "missing": nm.missing(), "saved": nm.saved_secrets()}


@router.post("/api/notifications/test")
def test_notifications(request: Request):
    nm = request.app.state.notifier
    if not nm.enabled:
        falta = nm.missing()
        raise HTTPException(status_code=400, detail=(
            "; ".join(f"{canal}: {texto}" for canal, texto in falta.items())
            or "No hay ningún canal de avisos activado."))
    # force: probar dos veces seguidas es normal y no es un aviso repetido.
    enviado = iso(utcnow())
    results = nm.notify("Administrador LAN", "Aviso de prueba: los avisos funcionan.", force=True)
    # sent_at: cuando se envio, si alguno llego; con todos fallidos no hay aviso que esperar.
    return {"results": results, "tried_at": enviado,
            "sent_at": enviado if any(r.get("ok") for r in results) else None}


# --------------------------------------------------------------------------- #
# Defensa anti-spoofing (propio equipo)
# --------------------------------------------------------------------------- #
def _primary_gateway() -> Optional[str]:
    try:
        from agent.interfaces import list_active_subnets
        for s in list_active_subnets():
            if s.gateway:
                return s.gateway
    except Exception:
        pass
    return None


@router.get("/api/defense")
def defense_status(request: Request):
    from agent.arp_defense import pinned_mac
    gw = _primary_gateway()
    if not gw:
        return {"gateway": None, "spoofed": False, "detail": "No se detecto gateway.",
                "pinned": False, "pinned_mac": None}
    # observe=False: una consulta del panel no debe avanzar el contador de
    # confirmacion de la defensa (solo lo hacen las rondas del escaner). [contrato-CO7]
    result = request.app.state.defense.check(gw, observe=False)
    pinned = pinned_mac(gw)
    result["pinned"] = pinned is not None
    result["pinned_mac"] = pinned
    return result


class BaselineIn(BaseModel):
    gateway: Optional[str] = None


@router.post("/api/defense/baseline")
def defense_reset_baseline(request: Request, body: Optional[BaselineIn] = None):
    """Da por bueno el router que contesta ahora: el de `gateway`, o el principal."""
    from agent.interfaces import list_active_subnets
    pedido = body.gateway if body else None
    # La direccion que da Windows, no la que llega en la peticion.
    gw = next((s.gateway for s in list_active_subnets() if s.gateway == pedido), None) if pedido else _primary_gateway()
    if not gw and pedido:
        raise HTTPException(status_code=409, detail=f"Esta PC ya no está en la red del router {pedido}.")
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    mac = request.app.state.defense.set_baseline(gw)
    if mac is None:
        # Antes contestaba 200 y el panel decia «Router nuevo reconocido».
        raise HTTPException(status_code=409, detail=f"El router {gw} no contestó, así que no se guardó nada. "
                                                    "Prueba otra vez en unos segundos.")
    audit("defense_baseline_set", gateway=gw, mac=mac)
    return {"gateway": gw, "baseline": mac}


@router.post("/api/defense/pin")
def defense_pin(request: Request):
    gw = _primary_gateway()
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    from agent.arp_defense import gateway_mac, pin_gateway
    defense = request.app.state.defense
    # [control-CO2] Nunca fijar la MAC que hay AHORA en la tabla: bajo un ataque
    # de suplantacion seria la del atacante, y 'fijar' cementaria el man-in-the-
    # middle justo cuando el usuario intenta defenderse. Si se sospecha
    # suplantacion, negarse; si no, fijar la MAC de REFERENCIA (arp_baseline_<ip>).
    status = defense.check(gw, observe=False)
    if status.get("spoofed"):
        raise HTTPException(
            status_code=409,
            detail=("Se sospecha una suplantación ARP del gateway: no se fija la MAC "
                    "actual (sería la del atacante). Verifica la red y restablece la "
                    "referencia desde una conexión de confianza antes de fijar."),
        )
    mac = status.get("baseline") or gateway_mac(gw)
    if not mac:
        raise HTTPException(status_code=400,
                            detail="No se pudo determinar la MAC de referencia del gateway.")
    ok, detail = pin_gateway(gw, mac)
    audit("defense_pin", gateway=gw, mac=mac, ok=ok)
    if not ok:
        raise HTTPException(status_code=500, detail=f"No se pudo fijar la ARP (¿admin?): {detail}")
    return {"gateway": gw, "mac": mac, "detail": detail}


@router.post("/api/defense/unpin")
def defense_unpin(request: Request):
    # [CI2] Retira la entrada ARP estatica fijada antes (arp -d), el unico camino
    # de reversion desde la app. Una entrada estatica que apunta a una MAC vieja
    # deja a este equipo sin salida si el gateway cambia de MAC.
    gw = _primary_gateway()
    if not gw:
        raise HTTPException(status_code=400, detail="No se detecto gateway.")
    from agent.arp_defense import pinned_mac, unpin_gateway
    if pinned_mac(gw) is None:
        audit("defense_unpin", gateway=gw, ok=True, note="no_fijada")
        return {"ok": True, "gateway": gw,
                "message": "La entrada ARP del gateway no estaba fijada."}
    ok, detail = unpin_gateway(gw)
    audit("defense_unpin", gateway=gw, ok=ok)
    if not ok:
        raise HTTPException(status_code=500,
                            detail=f"No se pudo desfijar la ARP (¿admin?): {detail}")
    return {"ok": True, "gateway": gw, "message": detail}
