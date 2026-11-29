"""
Monitorización del servidor de Gress.

- /estado: resumen del servidor (encendido, carga, RAM, disco, servicio, copias, Fail2ban).
- Cada 10 minutos comprueba los umbrales y avisa SOLO cuando algo cambia de estado
  (de bien a mal, y de mal a bien), para no repetir el mismo aviso cada 10 minutos.
- Al arrancar, avisa si el servidor se ha reiniciado o si Gress se ha reiniciado tras un fallo.
- Opcional: "dead man's switch" con healthchecks.io, para enterarte también si Gress está caído
  (un bot caído no puede avisar de que está caído).

Todo se lee sin permisos de root: /proc, el disco, `systemctl show` y un archivo JSON que deja
cada 10 minutos un servicio aparte de root (gress-estado) con los datos de Fail2ban.
"""
import asyncio
import datetime
import json
import logging
import os
import shutil
import subprocess
from contextlib import closing
from zoneinfo import ZoneInfo

import requests
from telegram import Update
from telegram.ext import ContextTypes

from gress.config import CHAT_ID
from gress.memoria import conectar

log = logging.getLogger("gress")
MADRID = ZoneInfo("Europe/Madrid")

# Umbrales
DISCO_AVISO_PCT = 80
DISCO_CRITICO_PCT = 90
RAM_LIBRE_MIN_PCT = 15
CARGA_POR_CPU_MAX = 2.0          # carga media de 15 min por núcleo
COPIA_MAX_HORAS = 26             # la copia es diaria; damos 2 h de margen

DIR_COPIAS = "/opt/gress/backups"
ESTADO_ROOT = "/var/lib/gress-estado/fail2ban.json"   # lo escribe gress-estado.service (root)
HEALTHCHECK_URL = os.getenv("HEALTHCHECK_URL")         # opcional, en el .env


def iniciar():
    with closing(conectar()) as con, con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS estado_checks (
                nombre TEXT PRIMARY KEY,
                ok INTEGER NOT NULL,
                desde TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS estado_valores (
                clave TEXT PRIMARY KEY,
                valor TEXT NOT NULL
            )
        """)


# ---------------------------------------------------------------------------
# Lectura de datos del sistema
# ---------------------------------------------------------------------------

def _meminfo():
    datos = {}
    with open("/proc/meminfo") as f:
        for linea in f:
            clave, valor = linea.split(":", 1)
            datos[clave] = int(valor.strip().split()[0])  # en kB
    return datos


def ram():
    m = _meminfo()
    total, libre = m["MemTotal"], m.get("MemAvailable", m["MemFree"])
    swap_total, swap_libre = m.get("SwapTotal", 0), m.get("SwapFree", 0)
    return {
        "total_mb": total / 1024,
        "usada_mb": (total - libre) / 1024,
        "libre_pct": libre / total * 100,
        "swap_usada_mb": (swap_total - swap_libre) / 1024,
        "swap_total_mb": swap_total / 1024,
    }


def disco(ruta="/"):
    u = shutil.disk_usage(ruta)
    return {"total_gb": u.total / 1e9, "usado_gb": u.used / 1e9, "usado_pct": u.used / u.total * 100}


def carga():
    with open("/proc/loadavg") as f:
        c1, c5, c15 = (float(x) for x in f.read().split()[:3])
    return {"1": c1, "5": c5, "15": c15, "cpus": os.cpu_count() or 1}


def encendido_horas():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0]) / 3600


def servicio(nombre):
    """Propiedades de un servicio con `systemctl show` (no necesita root)."""
    salida = subprocess.run(
        ["systemctl", "show", nombre, "-p",
         "ActiveState,SubState,NRestarts,ActiveEnterTimestamp,Result"],
        capture_output=True, text=True, timeout=10,
    ).stdout
    return dict(linea.split("=", 1) for linea in salida.strip().splitlines() if "=" in linea)


def ultima_copia():
    """(nombre, antigüedad en horas) de la copia más reciente, o (None, None)."""
    try:
        copias = [
            os.path.join(DIR_COPIAS, n) for n in os.listdir(DIR_COPIAS) if n.endswith(".db.gz")
        ]
    except FileNotFoundError:
        return None, None
    if not copias:
        return None, None
    reciente = max(copias, key=os.path.getmtime)
    horas = (datetime.datetime.now().timestamp() - os.path.getmtime(reciente)) / 3600
    return os.path.basename(reciente), horas


def fail2ban():
    """Datos de Fail2ban que deja el servicio de root, o None si no hay."""
    try:
        with open(ESTADO_ROOT) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


# ---------------------------------------------------------------------------
# /estado
# ---------------------------------------------------------------------------

def _duracion(horas):
    if horas < 1:
        return f"{horas * 60:.0f} min"
    if horas < 48:
        return f"{horas:.0f} h"
    return f"{horas / 24:.0f} días"


def texto_estado():
    r, d, c = ram(), disco(), carga()
    svc = servicio("gress.service")
    copia, horas_copia = ultima_copia()
    f2b = fail2ban()

    lineas = [
        "Estado del servidor",
        "",
        f"• Encendido desde hace {_duracion(encendido_horas())}",
        f"• Carga (1/5/15 min): {c['1']:.2f} / {c['5']:.2f} / {c['15']:.2f} con {c['cpus']} núcleos",
        f"• RAM: {r['usada_mb']:.0f} de {r['total_mb']:.0f} MB usados ({r['libre_pct']:.0f} % libre)",
    ]
    if r["swap_total_mb"]:
        lineas.append(f"• Swap: {r['swap_usada_mb']:.0f} de {r['swap_total_mb']:.0f} MB")
    lineas += [
        f"• Disco: {d['usado_gb']:.1f} de {d['total_gb']:.1f} GB ({d['usado_pct']:.0f} %)",
        "",
        f"• Gress: {svc.get('ActiveState', '?')} ({svc.get('SubState', '?')}), "
        f"reinicios por fallo: {svc.get('NRestarts', '?')}",
    ]
    if copia:
        lineas.append(f"• Última copia: hace {_duracion(horas_copia)} ({copia})")
    else:
        lineas.append("• Última copia: no encuentro ninguna")
    if f2b:
        lineas.append(
            f"• Fail2ban: {f2b.get('baneadas_ahora', '?')} IPs bloqueadas ahora, "
            f"{f2b.get('baneadas_total', '?')} desde que arrancó"
        )
    else:
        lineas.append("• Fail2ban: sin datos (¿está activo gress-estado.timer?)")
    return "\n".join(lineas)


async def estado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        texto = await asyncio.to_thread(texto_estado)
    except Exception:
        log.exception("Error en /estado")
        texto = "No he podido leer el estado del servidor. Mira los logs."
    await update.message.reply_text(texto)


# ---------------------------------------------------------------------------
# Comprobaciones periódicas
# ---------------------------------------------------------------------------

def _evaluar():
    """Lista de (nombre, ok, texto_si_mal, texto_si_vuelve_a_bien)."""
    checks = []

    d = disco()
    checks.append((
        "disco_aviso", d["usado_pct"] < DISCO_AVISO_PCT,
        f"Disco al {d['usado_pct']:.0f} % ({d['usado_gb']:.1f} de {d['total_gb']:.1f} GB).",
        f"Disco por debajo del {DISCO_AVISO_PCT} % otra vez ({d['usado_pct']:.0f} %).",
    ))
    checks.append((
        "disco_critico", d["usado_pct"] < DISCO_CRITICO_PCT,
        f"URGENTE: disco al {d['usado_pct']:.0f} %. Si se llena, la base de datos y las copias fallarán.",
        "El disco ya no está en nivel crítico.",
    ))

    r = ram()
    checks.append((
        "ram", r["libre_pct"] >= RAM_LIBRE_MIN_PCT,
        f"Queda poca RAM libre: {r['libre_pct']:.0f} % ({r['total_mb'] - r['usada_mb']:.0f} MB).",
        f"La RAM vuelve a estar bien ({r['libre_pct']:.0f} % libre).",
    ))

    c = carga()
    checks.append((
        "carga", c["15"] <= CARGA_POR_CPU_MAX * c["cpus"],
        f"Carga alta sostenida: {c['15']:.2f} de media en 15 min con {c['cpus']} núcleos.",
        f"La carga ha vuelto a la normalidad ({c['15']:.2f}).",
    ))

    copia, horas = ultima_copia()
    checks.append((
        "copia", copia is not None and horas <= COPIA_MAX_HORAS,
        ("No hay ninguna copia de seguridad de la base de datos." if copia is None else
         f"La última copia de seguridad es de hace {_duracion(horas)}. Revisa gress-backup."),
        "Las copias de seguridad vuelven a estar al día.",
    ))

    svc_copia = servicio("gress-backup.service")
    checks.append((
        "copia_fallida", svc_copia.get("Result", "success") == "success",
        "La última ejecución de gress-backup ha fallado. Mira: journalctl -u gress-backup",
        "gress-backup vuelve a funcionar.",
    ))
    return checks


def _ciclo_checks():
    """Compara con el estado guardado y devuelve los avisos de los cambios."""
    ahora = datetime.datetime.now(datetime.timezone.utc).isoformat()
    avisos = []
    with closing(conectar()) as con, con:
        for nombre, ok, texto_mal, texto_bien in _evaluar():
            fila = con.execute("SELECT ok FROM estado_checks WHERE nombre = ?", (nombre,)).fetchone()
            antes_ok = bool(fila["ok"]) if fila else True
            if ok != antes_ok:
                avisos.append(("Resuelto: " + texto_bien) if ok else ("Aviso: " + texto_mal))
            if fila is None or ok != antes_ok:
                con.execute(
                    """INSERT INTO estado_checks (nombre, ok, desde) VALUES (?, ?, ?)
                       ON CONFLICT (nombre) DO UPDATE SET ok = excluded.ok, desde = excluded.desde""",
                    (nombre, int(ok), ahora),
                )
    return avisos


def _ping_healthcheck():
    if HEALTHCHECK_URL:
        try:
            requests.get(HEALTHCHECK_URL, timeout=10)
        except requests.RequestException:
            log.warning("No se pudo avisar a healthchecks.io")


async def comprobar(context: ContextTypes.DEFAULT_TYPE):
    try:
        avisos = await asyncio.to_thread(_ciclo_checks)
    except Exception:
        log.exception("Error en las comprobaciones del servidor")
        return
    for a in avisos:
        await context.bot.send_message(chat_id=CHAT_ID, text=a)
    # Solo se hace ping si el ciclo ha ido bien: si Gress se cuelga, los pings paran.
    await asyncio.to_thread(_ping_healthcheck)


# ---------------------------------------------------------------------------
# Aviso al arrancar
# ---------------------------------------------------------------------------

def _texto_arranque():
    svc = servicio("gress.service")
    reinicios = int(svc.get("NRestarts", "0") or 0)
    with closing(conectar()) as con, con:
        fila = con.execute(
            "SELECT valor FROM estado_valores WHERE clave = 'nrestarts'"
        ).fetchone()
        antes = int(fila["valor"]) if fila else 0
        con.execute(
            """INSERT INTO estado_valores (clave, valor) VALUES ('nrestarts', ?)
               ON CONFLICT (clave) DO UPDATE SET valor = excluded.valor""",
            (str(reinicios),),
        )

    if reinicios > antes:
        return ("Me he reiniciado solo tras un fallo. "
                "Mira qué pasó con: journalctl -u gress --since '1 hour ago'")
    if encendido_horas() < 0.25:
        return "El servidor se ha reiniciado y Gress ha vuelto a arrancar con normalidad."
    return None


async def aviso_arranque(context: ContextTypes.DEFAULT_TYPE):
    try:
        texto = await asyncio.to_thread(_texto_arranque)
    except Exception:
        log.exception("Error en el aviso de arranque")
        return
    if texto:
        await context.bot.send_message(chat_id=CHAT_ID, text=texto)
