"""Trae las actas de pleno desde una conexión doméstica y deja escritas las crónicas.

Desde el 2026-12-13 sedelectronica.es no responde a los servidores de GitHub
(igual que el BOP de Valladolid), así que el build diario se quedaba sin plenos.
Desde casa contesta en segundos. Este script se ejecuta en local, lee las actas
de los ayuntamientos que lo han autorizado (ver scrapers/plenos_sedelectronica.py),
redacta las que falten y guarda el resultado en data/plenos.json, que sí se
versiona: lleva NUESTRO texto y el enlace al acta, nunca el texto del acta.

    python -m scripts.traer_plenos            # redacta las nuevas
    python -m scripts.traer_plenos --dry-run  # solo dice cuáles son nuevas
    python -m scripts.traer_plenos --publicar # además, commit y push de data/plenos.json

Cada acta cuesta unos 0,05-0,20 $ y se paga una sola vez.

`--publicar` es lo que lanza cada semana el Programador de tareas de Windows
(tarea "El Terracampino - plenos semanal"; se crea con
scripts/programar_plenos.ps1). Publica desde una copia temporal del repo, así que
no toca la carpeta de trabajo aunque haya cambios a medias o esté en otra rama.
Anota también la fecha de la revisión ("_comprobado"): si pasan más de tres
semanas sin ninguna, scripts/salud.py avisa.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from scrapers.common import ScraperError  # noqa: E402
from scrapers.plenos_sedelectronica import SITIOS, fetch_plenos  # noqa: E402
from sitegen import ia  # noqa: E402

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)

ROOT = Path(__file__).resolve().parents[1]
RUTA = ROOT / "data" / "plenos.json"
COMPROBADO = "_comprobado"


def _git(*args: str, cwd: Path = ROOT) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=180)
    if r.returncode:
        raise RuntimeError(f"git {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def serializar(guardados: dict) -> str:
    for clave, docs in guardados.items():
        if clave != COMPROBADO:
            docs.sort(key=lambda d: (d["published_at"], d["hash"]), reverse=True)
    return json.dumps(guardados, ensure_ascii=False, indent=1) + "\n"


def publicar(guardados: dict, nuevas: int) -> None:
    """Commit y push de data/plenos.json, y de nada más, sobre el último main."""
    mensaje = f"Plenos: {nuevas} crónica(s) nueva(s)" if nuevas else "Plenos: revisados, sin actas nuevas"
    for intento in (1, 2, 3):
        with tempfile.TemporaryDirectory(prefix="tc-plenos-", ignore_cleanup_errors=True) as tmp:
            copia = Path(tmp) / "repo"
            _git("fetch", "origin", "main")
            _git("worktree", "add", "--detach", str(copia), "origin/main")
            try:
                (copia / "data" / "plenos.json").write_text(serializar(guardados), encoding="utf-8", newline="\n")
                _git("add", "data/plenos.json", cwd=copia)
                if not _git("diff", "--cached", "--name-only", cwd=copia).strip():
                    print("Nada que publicar.")
                    return
                _git("commit", "-m", mensaje, cwd=copia)
                _git("push", "origin", "HEAD:main", cwd=copia)
                print(f"Publicado: {mensaje}")
                return
            except RuntimeError as exc:
                # Lo normal: el build ha empujado entre el fetch y el push.
                if intento == 3:
                    raise
                print(f"aviso: {exc}; se reintenta", file=sys.stderr)
            finally:
                _git("worktree", "remove", "--force", str(copia))


def main() -> int:
    ap = argparse.ArgumentParser(description="Trae y redacta las actas de pleno desde local")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--publicar", action="store_true", help="commit y push de data/plenos.json")
    args = ap.parse_args()

    if args.publicar:  # lo publicado, no la copia local, que puede estar atrasada
        _git("fetch", "origin", "main")
        guardados = json.loads(_git("show", "origin/main:data/plenos.json"))
    else:
        guardados = json.loads(RUTA.read_text(encoding="utf-8")) if RUTA.exists() else {}
    nuevas = []
    fallos = 0
    for slug in SITIOS:
        try:
            docs = fetch_plenos(slug)
        except ScraperError as exc:
            print(f"aviso: {slug}: {exc}", file=sys.stderr)
            fallos += 1
            continue
        ya = {d["hash"] for d in guardados.get(slug, [])}
        faltan = [d for d in docs if d["hash"] not in ya and d.get("acta_texto")]
        print(f"· {SITIOS[slug]['nombre']}: {len(docs)} actas, {len(faltan)} nuevas")
        nuevas += faltan
    if fallos == len(SITIOS):
        print("ERROR: no ha respondido ninguna sede", file=sys.stderr)
        return 1
    if args.dry_run or (not nuevas and not args.publicar):
        return 0
    if nuevas and not ia.disponible():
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

    escritas = 0
    with ThreadPoolExecutor(max_workers=4) as ej:
        for d in filter(None, ej.map(redactar, nuevas)):
            escritas += 1
            guardados.setdefault(d["municipality_slug"], []).append(d)
    if not fallos and escritas == len(nuevas):
        guardados[COMPROBADO] = date.today().isoformat()
    if args.publicar:
        publicar(guardados, escritas)
    else:
        RUTA.write_text(serializar(guardados), encoding="utf-8")
        print(f"Guardado en {RUTA.name}. Falta hacer commit y push.")
    return 0 if escritas == len(nuevas) else 1


if __name__ == "__main__":
    raise SystemExit(main())
