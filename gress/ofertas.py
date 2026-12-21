"""/ofertas: mejores ofertas del cazador de Wallapop.

El cazador (wallapop-watcher) corre en el PC de casa, porque Wallapop bloquea la IP del VPS.
Despues de cada pasada sube por SSH un JSON con su historial de ofertas a OFERTAS_PATH.
Este modulo solo lee ese fichero: no consulta Wallapop.

Formato del JSON:
  {"generated": <epoch>, "offers": [{"watch", "id", "first_seen", "last_seen",
                                     "status", "score", "top_line"}, ...]}
`score` es precio / referencia (mediana o tope): mas bajo, mejor oferta.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import time
from pathlib import Path

from telegram import Update
from telegram.ext import ContextTypes

from gress.calendario import MADRID

log = logging.getLogger("gress")

OFERTAS_PATH = Path(os.getenv("OFERTAS_PATH", "/srv/wallapop/ofertas.json"))
HORAS_POR_DEFECTO = 48
MAXIMO = 10
AVISO_DESACTUALIZADO = 2 * 3600  # el cazador pasa cada 20 min; mas de 2 h sin datos = PC apagado o fallo


def leer(path: Path = OFERTAS_PATH) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("offers"), list):
        raise ValueError("formato de ofertas.json inesperado")
    return data


def _hace(segundos: float) -> str:
    minutos = int(segundos // 60)
    if minutos < 60:
        return f"hace {minutos} min"
    horas = minutos // 60
    if horas < 48:
        return f"hace {horas} h"
    return f"hace {horas // 24} días"


def texto_ofertas(data: dict | None, horas: float, ahora: float | None = None) -> str:
    ahora = ahora or time.time()
    if data is None:
        return "Todavía no he recibido ofertas del cazador de Wallapop."

    desde = ahora - horas * 3600
    ofertas = [o for o in data["offers"]
               if isinstance(o, dict) and o.get("last_seen", 0) >= desde and o.get("top_line")]
    ofertas.sort(key=lambda o: o.get("score", float("inf")))
    ofertas = ofertas[:MAXIMO]

    edad = ahora - float(data.get("generated", 0))
    pie = f"Datos del cazador: {_hace(edad)}."
    if edad > AVISO_DESACTUALIZADO:
        pie += " Ojo: no se actualiza desde entonces (¿PC apagado?)."

    if not ofertas:
        return f"No hay ofertas de las últimas {horas:g} horas.\n\n{pie}"

    lineas = [f"Mejores ofertas de las últimas {horas:g} horas (de mejor a peor):"]
    for i, o in enumerate(ofertas, 1):
        visto = datetime.datetime.fromtimestamp(o.get("first_seen", 0), MADRID).strftime("%d/%m %H:%M")
        lineas.append(f"\n{i}. {o['top_line']}\nVisto: {visto}")
    lineas.append(f"\n{pie}")
    return "\n".join(lineas)


async def ofertas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    horas = HORAS_POR_DEFECTO
    if context.args:
        try:
            horas = max(1.0, min(float(context.args[0].replace(",", ".")), 24 * 30))
        except ValueError:
            await update.message.reply_text("Uso: /ofertas [horas]. Por ejemplo: /ofertas 24")
            return
    try:
        texto = texto_ofertas(leer(), horas)
    except Exception:
        log.exception("Error en /ofertas")
        texto = "No he podido leer las ofertas. Mira los logs."
    await update.message.reply_text(texto[:4000], disable_web_page_preview=True)
