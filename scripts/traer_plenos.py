"""Trae las actas de pleno desde una conexión doméstica y deja escritas las crónicas.

Desde el 2026-12-13 sedelectronica.es no responde a los servidores de GitHub
(igual que el BOP de Valladolid), así que el build diario se quedaba sin plenos.
Desde casa contesta en segundos. Este script se ejecuta en local, lee las actas
de los ayuntamientos que lo han autorizado (ver scrapers/plenos_sedelectronica.py),
redacta las que falten y guarda el resultado en data/plenos.json, que sí se
versiona: lleva NUESTRO texto y el enlace al acta, nunca el texto del acta.

    python -m scripts.traer_plenos            # redacta las nuevas
    python -m scripts.traer_plenos --dry-run  # solo dice cuáles son nuevas

Después hay que hacer commit y push de data/plenos.json. Cada acta cuesta unos
0,05-0,20 $ y se paga una sola vez.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from scrapers.common import ScraperError  # noqa: E402
from scrapers.plenos_sedelectronica import SITIOS, fetch_plenos  # noqa: E402
from sitegen import ia  # noqa: E402

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)

RUTA = Path(__file__).resolve().parents[1] / "data" / "plenos.json"


def main() -> int:
    ap = argparse.ArgumentParser(description="Trae y redacta las actas de pleno desde local")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    guardados = json.loads(RUTA.read_text(encoding="utf-8")) if RUTA.exists() else {}
    nuevas = []
    for slug in SITIOS:
        try:
            docs = fetch_plenos(slug)
        except ScraperError as exc:
            print(f"aviso: {slug}: {exc}", file=sys.stderr)
            continue
        ya = {d["hash"] for d in guardados.get(slug, [])}
        faltan = [d for d in docs if d["hash"] not in ya and d.get("acta_texto")]
        print(f"· {SITIOS[slug]['nombre']}: {len(docs)} actas, {len(faltan)} nuevas")
        nuevas += faltan
    if args.dry_run or not nuevas:
        return 0
    if not ia.disponible():
        print("ERROR: falta ANTHROPIC_API_KEY", file=sys.stderr)
        return 1

    def redactar(d: dict) -> dict | None:
        try:
            r = ia.redactar_pleno(d)
        except Exception as exc:  # noqa: BLE001 — la que falle se reintenta otro día
            print(f"aviso: no se pudo redactar {d['title']} ({exc})", file=sys.stderr)
            return None
        print(f"  {d['municipality_name']}: {r['titular']}")
        return {k: v for k, v in d.items() if k != "acta_texto"} | {"redaccion": r}

    with ThreadPoolExecutor(max_workers=4) as ej:
        for d in filter(None, ej.map(redactar, nuevas)):
            guardados.setdefault(d["municipality_slug"], []).append(d)
    for docs in guardados.values():
        docs.sort(key=lambda d: (d["published_at"], d["hash"]), reverse=True)
    RUTA.write_text(json.dumps(guardados, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"Guardado en {RUTA.name}. Falta hacer commit y push.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
