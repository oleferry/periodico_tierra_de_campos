"""SCR-010 (variante MVP) — Tiempo por municipio vía Open-Meteo.

Open-Meteo es gratis y sin API key, con datos reales por coordenadas. Se usa como
fuente del MVP mientras no esté la clave de AEMET (fuente oficial, futura).

Genera, además de los datos, un texto "en modo artículo" (tiempo humano) de forma
determinista y basada en reglas — no inventa nada, solo redacta los números reales.
No es asesoramiento: es orientación, en la línea de prompts/05_tiempo_humano.md.
"""

from __future__ import annotations

import time
from datetime import date

import requests

from scrapers.common import ERR_NETWORK, REQUEST_TIMEOUT, USER_AGENT, ScraperError, strip_accents

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"

# Códigos WMO → (descripción corta, ¿es lluvia/nieve/tormenta?)
WMO = {
    0: "despejado", 1: "casi despejado", 2: "nubes y claros", 3: "nublado",
    45: "niebla", 48: "niebla helada",
    51: "llovizna débil", 53: "llovizna", 55: "llovizna intensa",
    61: "lluvia débil", 63: "lluvia", 65: "lluvia fuerte",
    66: "lluvia helada", 67: "lluvia helada fuerte",
    71: "nieve débil", 73: "nieve", 75: "nieve intensa",
    77: "aguanieve", 80: "chubascos", 81: "chubascos", 82: "chubascos fuertes",
    85: "chubascos de nieve", 86: "chubascos de nieve",
    95: "tormenta", 96: "tormenta con granizo", 99: "tormenta fuerte con granizo",
}

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


# Reintentos ante fallos pasajeros de red. SIN ESTO, UN SOLO TIMEOUT DEJABA A UN
# PUEBLO SIN PARTE DEL TIEMPO TODO EL DÍA: entre el 2026-07-28 y el 2026-08-03,
# ~10 de los 27 municipios se quedaban sin tiempo en cada build diario por
# ReadTimeout de Open-Meteo, y como el build degrada con gracia no avisaba nadie.
# El tiempo es lo más visitado del sitio, así que compensa insistir un poco.
INTENTOS = 3
ESPERA_ENTRE_INTENTOS = 2.0  # segundos, se duplica en cada reintento


def _get(url: str, params: dict) -> dict:
    ultimo: Exception | None = None
    for intento in range(INTENTOS):
        try:
            r = requests.get(url, params=params, headers={"User-Agent": USER_AGENT},
                             timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            ultimo = exc
        else:
            if r.status_code < 400:
                return r.json()
            # 4xx que no sea 429 es culpa nuestra (municipio inexistente, parámetro
            # mal): reintentar no lo va a arreglar y solo retrasa el build.
            if 400 <= r.status_code < 500 and r.status_code != 429:
                raise ScraperError(ERR_NETWORK, f"HTTP {r.status_code} en {url}")
            ultimo = ScraperError(ERR_NETWORK, f"HTTP {r.status_code} en {url}")
        if intento < INTENTOS - 1:
            time.sleep(ESPERA_ENTRE_INTENTOS * (2 ** intento))
    raise ScraperError(ERR_NETWORK, f"tras {INTENTOS} intentos: {type(ultimo).__name__}: {ultimo}")


def geocode(name: str, province: str | None = None) -> tuple[float, float] | None:
    """(lat, lon) del municipio, o None si no se identifica SIN AMBIGÜEDAD.
    Para municipios sin coordenadas en el CSV.

    Pasa siempre `province`: hay homónimos en España y el primero de la lista no
    tiene por qué ser el nuestro — 'Cea' devuelve antes el de Ourense que el de
    León, a 300 km. Ante la duda devuelve None: mejor una ficha sin tiempo que
    con el tiempo de otro pueblo.

    Ojo: al buscador NO se le puede pasar 'Nombre, Provincia' (devuelve cero
    resultados). Se busca por nombre y se filtra aquí.
    """
    data = _get(GEOCODE_URL, {"name": name, "count": 10, "language": "es", "country": "ES"})
    objetivo = strip_accents(name).lower()
    cands = [r for r in data.get("results", [])
             if r.get("country_code") == "ES"
             and strip_accents(r.get("name") or "").lower() == objetivo]  # 'Villada' != 'Villadangos'
    if province:
        prov = strip_accents(province).lower()
        cands = [r for r in cands if prov in strip_accents(r.get("admin2") or "").lower()]
    if not cands:
        return None
    return round(cands[0]["latitude"], 6), round(cands[0]["longitude"], 6)


_PARAMS = {
    "current": "temperature_2m,weather_code,wind_speed_10m",
    "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,"
             "precipitation_probability_max,wind_speed_10m_max,weather_code",
    "timezone": "Europe/Madrid", "forecast_days": 4,
}

# Pueblos por petición. Open-Meteo admite muchas coordenadas en una sola
# llamada: ~60 peticiones por build pasan a 3, y con ellas desaparecen los
# ReadTimeout sueltos que dejaban cada día a 4-9 pueblos sin tiempo.
POR_LOTE = 25


def fetch_forecasts(coords: list[tuple[float, float]]) -> list[dict | None]:
    """Previsión de varios puntos, en el mismo orden. None donde no se pudo."""
    out: list[dict | None] = []
    for i in range(0, len(coords), POR_LOTE):
        lote = coords[i:i + POR_LOTE]
        try:
            data = _get(FORECAST_URL, {"latitude": ",".join(str(a) for a, _ in lote),
                                       "longitude": ",".join(str(b) for _, b in lote), **_PARAMS})
        except ScraperError:
            out.extend([None] * len(lote))
            continue
        datos = data if isinstance(data, list) else [data]  # con un solo punto no viene en lista
        if len(datos) != len(lote):
            out.extend([None] * len(lote))  # no se sabe cuál es cuál: mejor nada que el de otro pueblo
            continue
        out.extend(d if "current" in d and "daily" in d else None for d in datos)
    return out


def fetch_forecast(lat: float, lon: float) -> dict:
    data = _get(FORECAST_URL, {"latitude": lat, "longitude": lon, **_PARAMS})
    if "current" not in data or "daily" not in data:
        raise ScraperError(ERR_NETWORK, "Respuesta de Open-Meteo sin 'current'/'daily'")
    return data


def _viento(kmh: float) -> str:
    if kmh < 12:
        return "viento flojo"
    if kmh < 25:
        return "viento moderado"
    if kmh < 40:
        return "viento fuerte"
    return "viento muy fuerte"


def _titular_dia(dia_nombre: str, d: dict, prev_max: int | None) -> str:
    """Titular corto con gancho para un día, al estilo 'El tiempo de Javimo'
    ('Finde en seco', 'Puente pasado por agua'): describe el rasgo del día, no el pueblo."""
    nombre = dia_nombre.capitalize()
    if d["prob_lluvia"] >= 50 and d["mm"] >= 1:
        return f"{nombre} pasado por agua"
    if d["prob_lluvia"] >= 40:
        return f"{nombre} con opciones de lluvia"
    if "tormenta" in d["desc"]:
        return f"{nombre} con riesgo de tormenta"
    if prev_max is not None and d["max"] - prev_max >= 4:
        return f"{nombre}, sube el calor"
    if prev_max is not None and prev_max - d["max"] >= 4:
        return f"{nombre}, refresca"
    if d["desc"] in ("despejado", "casi despejado"):
        return f"{nombre} de sol"
    return f"{nombre}, tiempo tranquilo"


def _texto_dia(d: dict) -> str:
    frases = [f"Máxima de {d['max']}° y mínima de {d['min']}°, con {d['desc']}."]
    if d["mm"] and d["mm"] >= 1.0 and d["prob_lluvia"] >= 40:
        frases.append(f"Puede llover (hasta {d['mm']} mm), con un {d['prob_lluvia']}% de probabilidad.")
    elif d["prob_lluvia"] and d["prob_lluvia"] >= 40:
        frases.append(f"Hay un {d['prob_lluvia']}% de probabilidad de lluvia, aunque poca cosa.")
    if d["viento_kmh"] >= 25:
        frases.append(f"Sopla {_viento(d['viento_kmh'])}.")
    return " ".join(frases)


def build_article(municipio: str, fc: dict) -> dict:
    """Redacta el parte del tiempo desde los datos reales. Determinista, sin invenciones."""
    cur = fc["current"]
    d = fc["daily"]
    code = cur["weather_code"]
    desc = WMO.get(code, "tiempo variable")
    desc_hoy = WMO.get(d["weather_code"][0], "tiempo variable")
    t_now = round(cur["temperature_2m"])
    tmax = round(d["temperature_2m_max"][0])
    tmin = round(d["temperature_2m_min"][0])
    viento = _viento(cur["wind_speed_10m"])
    prob = d["precipitation_probability_max"][0]
    mm = d["precipitation_sum"][0]

    # Sin "ahora mismo": este texto se escribe una vez al día y la ficha enseña
    # al lado la temperatura en vivo. Con las dos, la página se contradecía sola
    # ("7 grados y despejado" junto a "5° nublado").
    frases = [f"Hoy en {municipio}, {desc_hoy}: la máxima ronda los {tmax} y la mínima baja hasta {tmin}."]

    if mm and mm >= 1.0 and prob >= 40:
        frases.append(f"Se espera lluvia (hasta {mm} mm), con un {prob}% de probabilidad.")
    elif prob and prob >= 40:
        frases.append(f"Hay un {prob}% de probabilidad de lluvia, aunque de poca cantidad.")
    elif d["weather_code"][0] >= 51:
        # El código del día dice llovizna o lluvia: "no se espera" se contradiría.
        frases.append(f"Puede caer algo, pero la probabilidad es baja ({prob or 0}%).")
    else:
        frases.append("No se espera lluvia.")

    frases.append(f"Sopla {viento}.")

    # Aviso propio de la meseta, solo si el dato lo justifica (no se generaliza a la comarca).
    if tmax >= 34:
        frases.append("Con este calor, riega la huerta a primera hora o al anochecer, nunca al mediodía.")
    elif tmin <= 1:
        frases.append("Riesgo de helada de madrugada: protege los semilleros y las plantas delicadas.")

    # Mañana
    dmax = round(d["temperature_2m_max"][1])
    dcode = d["weather_code"][1]
    frases.append(f"Mañana, {WMO.get(dcode, 'tiempo variable')} y hasta {dmax} grados.")

    dias = []
    prev_max = None
    for i, iso in enumerate(d["time"]):
        y, mo, dd = (int(x) for x in iso.split("-"))
        dia_nombre = DIAS[date(y, mo, dd).weekday()]
        item = {
            "fecha": iso,
            "dia": dia_nombre,
            "max": round(d["temperature_2m_max"][i]),
            "min": round(d["temperature_2m_min"][i]),
            "desc": WMO.get(d["weather_code"][i], "tiempo variable"),
            "prob_lluvia": d["precipitation_probability_max"][i],
            "mm": d["precipitation_sum"][i],
            "viento_kmh": round(d["wind_speed_10m_max"][i]),
        }
        item["titular"] = _titular_dia(dia_nombre, item, prev_max)
        item["texto"] = _texto_dia(item)
        prev_max = item["max"]
        dias.append(item)

    return {
        "municipio": municipio,
        "ahora": {"temp": t_now, "desc": desc, "code": code},
        "hoy": {"max": tmax, "min": tmin, "prob_lluvia": prob, "mm": mm, "viento_kmh": round(cur["wind_speed_10m"])},
        "manana": {"max": dmax, "desc": WMO.get(dcode, "tiempo variable")},
        "dias": dias,
        "articulo": " ".join(frases),
        "fuente": "Open-Meteo",
    }


def weather_for(name: str, lat: float, lon: float) -> dict:
    return build_article(name, fetch_forecast(lat, lon))
