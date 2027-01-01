"""SCR-020 — Situación de los embalses que riegan Tierra de Campos (SAIH Duero).

En una comarca cerealista de secano, el agua embalsada no es un dato ambiental
abstracto: marca la campaña de riego del año y es conversación de bar en verano.
La Confederación Hidrográfica del Duero publica los datos semanales de todos sus
embalses; aquí se filtran los sistemas que de verdad riegan la comarca.

Fuente: SIRCA Duero (sirca.chduero.es), la web que sustituyó a saihduero.es a
finales de 2026. La tabla la pinta JavaScript, así que se lee la misma API
pública en JSON que usa esa página. No tiene robots.txt (da 404). Los datos son
provisionales y sujetos a revisión (lo advierte la propia CHD), así que se cita
siempre la fecha y se enlaza al original.

Qué sistemas se miran y por qué (verificado el 2026-07-24):
  · LEÓN (SISTEMA ESLA Y ÓRBIGO) — riega la Tierra de Campos leonesa: Sahagún,
    Valderas, El Burgo Ranero, y por el Esla llega hasta Villalpando (Zamora).
  · PALENCIA (SISTEMA CARRIÓN) — Carrión de los Condes, Villada, Paredes de
    Nava, Becerril, Fuentes de Nava.
  · PALENCIA (SISTEMA PISUERGA) — alimenta el Canal de Castilla y el Canal de
    Campos, de los que bebe buena parte de la comarca vallisoletana.
Se descartan a propósito Arlanza (Burgos), Alto Duero (Soria), los de Segovia y
Ávila, y los de Salamanca: están en la misma cuenca pero no riegan aquí.

Uso:
    python -m scrapers.embalses --dry-run
"""

from __future__ import annotations

import argparse
import json
from datetime import date

from scrapers.common import ERR_STRUCTURE, ScraperError, fetch

URL = "https://sirca.chduero.es/tablas-estaciones/embalses"  # la página, para enlazar
API_URL = "https://sirca.chduero.es/api/reservoir-status"     # los datos que pinta esa página

SISTEMAS_COMARCA = {
    "León (Sistema Esla y Órbigo)": "Esla y Órbigo",
    "Palencia (Sistema Carrión)": "Carrión",
    "Palencia (Sistema Pisuerga)": "Pisuerga",
}


def _valor(x) -> float | None:
    """{'value': 7.2, 'units': 'hm3'} -> 7.2. None si falta o no es un número."""
    v = x.get("value") if isinstance(x, dict) else x
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _fila(nombre: str, d: dict) -> dict | None:
    vol = d.get("volume") or {}
    actual, pct = _valor(vol.get("current")), _valor(vol.get("currentPercentage"))
    if actual is None or pct is None:
        return None  # sin dato de esa semana: se omite, no se pone un cero
    return {
        "nombre": nombre,
        "capacidad_hm3": _valor(d.get("capacity")),
        "actual_hm3": actual,
        "actual_pct": pct,
        "anio_anterior_hm3": _valor(vol.get("previousYear")),
        "media_10_anios_hm3": _valor(vol.get("previous10YearsAverage")),
    }


def situacion() -> dict:
    """{'fecha': 'YYYY-MM-DD', 'sistemas': [...]} con los sistemas de la comarca.

    Cada sistema trae sus embalses y su total, con el volumen actual, el del año
    pasado y la media de los diez años anteriores — que es lo que permite decir
    si el año va bien o mal, en vez de soltar un hm3 sin contexto."""
    try:
        datos = json.loads(fetch(API_URL))
        fecha = date.fromisoformat(datos["date"]).isoformat()
        grupos = datos["systemProvinces"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ScraperError(ERR_STRUCTURE, f"Respuesta inesperada de SIRCA Duero: {exc}") from exc

    sistemas: list[dict] = []
    for g in grupos:
        nombre = f"{g.get('province', '')} ({g.get('system', '')})"
        if nombre not in SISTEMAS_COMARCA:
            continue
        filas = [_fila(e.get("name", ""), e) for e in g.get("reservoirs") or []]
        sistemas.append({
            "sistema": SISTEMAS_COMARCA[nombre], "nombre_oficial": nombre,
            "embalses": [f for f in filas if f],
            "total": _fila("Total", g.get("total") or {}),
        })
    if len(sistemas) != len(SISTEMAS_COMARCA):
        # Con un sistema de menos, la cifra comarcal sería falsa sin parecerlo.
        raise ScraperError(ERR_STRUCTURE, f"Solo se reconocieron {len(sistemas)} de "
                                          f"{len(SISTEMAS_COMARCA)} sistemas de la comarca")
    return {"fecha": fecha, "sistemas": sistemas, "url": URL}


def resumen(datos: dict) -> dict | None:
    """Agrega los tres sistemas en una cifra comarcal: cuánta agua hay y cómo va
    frente al año pasado y a la media de diez años."""
    totales = [s["total"] for s in datos["sistemas"] if s.get("total")]
    if not totales:
        return None
    cap = sum(t["capacidad_hm3"] or 0 for t in totales)
    act = sum(t["actual_hm3"] or 0 for t in totales)
    ant = sum(t["anio_anterior_hm3"] or 0 for t in totales)
    med = sum(t["media_10_anios_hm3"] or 0 for t in totales)
    return {
        "capacidad_hm3": round(cap, 1),
        "actual_hm3": round(act, 1),
        "actual_pct": round(act / cap * 100, 1) if cap else None,
        "vs_anio_anterior_pct": round((act - ant) / ant * 100, 1) if ant else None,
        "vs_media_pct": round((act - med) / med * 100, 1) if med else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="SCR-020 — Embalses que riegan Tierra de Campos")
    ap.add_argument("--dry-run", action="store_true", help="solo imprime")
    ap.parse_args()

    datos = situacion()
    print(f"Datos del {datos['fecha']}")
    for s in datos["sistemas"]:
        print(f"\n== {s['sistema']} ==")
        for e in s["embalses"]:
            print(f"  {e['nombre']:20} {e['actual_hm3']:>8.1f} hm3  ({e['actual_pct']:>5.1f}%)"
                  f"   año ant.: {e['anio_anterior_hm3']}")
        if s["total"]:
            t = s["total"]
            print(f"  {'TOTAL':20} {t['actual_hm3']:>8.1f} hm3  ({t['actual_pct']:>5.1f}%)")

    r = resumen(datos)
    if r:
        print(f"\nComarca: {r['actual_hm3']} hm3 de {r['capacidad_hm3']} ({r['actual_pct']}%)")
        print(f"  frente al año pasado: {r['vs_anio_anterior_pct']:+}%")
        print(f"  frente a la media de 10 años: {r['vs_media_pct']:+}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
