"""Parte de salud del build: avisa al administrador cuando algo lleva días roto.

El build nunca falla (las fuentes caídas se saltan y la IA cae al redactor por
reglas), y ese es justo el problema: del 25 al 31 de diciembre de 2026 la IA
estuvo bloqueada una semana y los embalses llevaban un mes sin datos, todo en
verde. Este script lee los `aviso:` del log y escribe SOLO cuando hay algo nuevo:

- la IA se ha bloqueado o falla en masa: ese mismo día;
- una fuente lleva varios días seguidos sin responder (una caída suelta no);
- otro workflow (Facebook, Instagram, investigación) ha fallado;
- algo de lo anterior se ha arreglado.

Mientras siga roto, lo recuerda cada dos semanas. Nunca va al canal público.

    python -m scripts.salud build.log pistas.log --dry-run
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

from sitegen import cache

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

RECORDAR_CADA = 14
DIAS_SIN_PLENOS = 21
ROOT = Path(__file__).resolve().parents[1]

# (clave, qué se le dice a Daniel, patrón en la línea de aviso, veces mínimas en
# un build para contarlo como caído, días seguidos antes de avisar).
# Fuera a propósito: el BOP de Valladolid (bloquea las IP de la nube, ya se sabe).
FUENTES = [
    ("ia_bloqueada", "La IA está bloqueada por el límite de gasto: los textos salen por reglas",
     r"IA BLOQUEADA", 1, 0),
    ("ia_fallos", "La IA está fallando en muchos textos",
     r"IA no disponible|no se pudo clasificar", 15, 0),
    ("lonja", "La lonja de Valladolid y Palencia no da precios", r"lonja", 1, 3),
    ("embalses", "No hay datos de embalses", r"embalses", 1, 3),
    ("aemet", "No llegan los avisos de AEMET", r"avisos de AEMET", 1, 2),
    ("paro", "No hay datos de paro (SEPE)", r"datos de paro", 1, 3),
    ("bdns", "No llegan las ayudas (BDNS)", r"BDNS", 1, 2),
    ("bocyl", "No responde el BOCyL", r"sin BOCyL", 5, 2),
    ("tiempo", "Muchos pueblos salen sin el tiempo", r"sin tiempo para", 10, 1),
    ("municipales", "No responden las webs municipales", r"noticias municipales", 1, 5),
    ("marcador", "No se actualizan los resultados de fútbol", r"sin marcador", 1, 14),
]

WORKFLOWS = {
    "facebook-publish.yml": "La publicación automática en Facebook falla",
    "instagram-publish.yml": "La publicación automática en Instagram falla",
    "investigacion-semanal.yml": "La investigación semanal ha fallado",
}


def fuentes_caidas(log: str) -> dict[str, str]:
    """{clave: un ejemplo del aviso} de lo que ha fallado en este build."""
    avisos = [ln.strip() for ln in log.splitlines() if re.match(r"\s*aviso:", ln)]
    out = {}
    for clave, _, patron, minimo, _ in FUENTES:
        suyos = [a for a in avisos if re.search(patron, a)]
        if len(suyos) >= minimo:
            out[clave] = suyos[0][:180]
    if "ia_bloqueada" in out:
        out.pop("ia_fallos", None)  # es lo mismo dicho dos veces
    return out


def plenos_sin_revisar(hoy: date) -> dict[str, str]:
    """Las actas se traen desde casa cada semana (scripts/traer_plenos.py). Que
    GitHub no pueda leerlas es lo normal; lo raro es que nadie las revise."""
    try:
        ultima = json.loads((ROOT / "data" / "plenos.json").read_text(encoding="utf-8"))["_comprobado"]
        if (hoy - date.fromisoformat(ultima)).days <= DIAS_SIN_PLENOS:
            return {}
    except (OSError, ValueError, KeyError):
        ultima = "fecha desconocida"
    return {"plenos": f"Última revisión completa: {ultima}. Se lanza a mano con: py -m scripts.traer_plenos --publicar"}


def workflows_caidos() -> dict[str, str] | None:
    """Los workflows cuya última ejecución falló. None si no se puede saber."""
    out = {}
    for fichero in WORKFLOWS:
        try:
            r = subprocess.run(
                ["gh", "run", "list", "--workflow", fichero, "--status", "completed",
                 "--limit", "1", "--json", "conclusion,url"],
                capture_output=True, text=True, timeout=30, check=True)
            ultima = json.loads(r.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"no se pudo consultar {fichero}: {exc}", file=sys.stderr)
            return None
        if ultima and ultima[0]["conclusion"] == "failure":
            out[fichero] = ultima[0]["url"]
    return out


def actualizar(estado: dict, caidas: dict[str, str], espera: dict[str, int], hoy: date) -> tuple[list[str], list[str]]:
    """Pone al día `estado` y devuelve (claves de las que avisar, claves recuperadas)."""
    avisar, recuperadas = [], []
    for clave, ejemplo in caidas.items():
        e = estado.setdefault(clave, {"desde": hoy.isoformat(), "avisado": None})
        e["ejemplo"] = ejemplo
        dias = (hoy - date.fromisoformat(e["desde"])).days
        ultimo = e["avisado"] and (hoy - date.fromisoformat(e["avisado"])).days
        if dias >= espera[clave] and (ultimo is None or ultimo >= RECORDAR_CADA):
            e["avisado"] = hoy.isoformat()
            avisar.append(clave)
    for clave in [c for c in espera if c in estado and c not in caidas]:
        if estado.pop(clave)["avisado"]:  # si no se avisó de la caída, tampoco del arreglo
            recuperadas.append(clave)
    return avisar, recuperadas


def componer(avisar: list[str], recuperadas: list[str], estado: dict, nombres: dict[str, str],
             gasto: float | None, tope: float | None, hoy: date) -> str:
    partes = ["Parte de salud de El Terracampino"]
    for clave in avisar:
        e = estado[clave]
        dias = (hoy - date.fromisoformat(e["desde"])).days
        cuanto = f" (desde hace {dias} días)" if dias else ""
        partes.append(f"🔴 {nombres[clave]}{cuanto}.\n{e['ejemplo']}")
    for clave in recuperadas:
        partes.append(f"🟢 Resuelto: «{nombres[clave]}».")
    if gasto is not None:
        de = f" de {tope:.0f} $" if tope else ""
        partes.append(f"Gasto estimado de IA del build este mes: {gasto:.2f} ${de}.")
    return "\n\n".join(partes)


def main() -> int:
    ap = argparse.ArgumentParser(description="Parte de salud del build")
    ap.add_argument("logs", nargs="+", type=Path)
    ap.add_argument("--dry-run", action="store_true", help="enseña el aviso, no lo manda ni guarda el estado")
    args = ap.parse_args()

    hoy = date.today()
    log = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in args.logs if p.exists())
    if not log.strip():
        print("No hay log que leer.", file=sys.stderr)
        return 0

    nombres = {c: n for c, n, *_ in FUENTES} | WORKFLOWS | {
        "plenos": "Hace semanas que el ordenador de casa no trae las actas de pleno"}
    espera = {c: d for c, _, _, _, d in FUENTES} | {"plenos": 0}
    caidas = fuentes_caidas(log) | plenos_sin_revisar(hoy)
    wf = workflows_caidos()
    if wf is not None:
        caidas |= wf
        espera |= {w: 0 for w in WORKFLOWS}

    estado = json.loads(json.dumps(cache.get("salud", "fuentes") or {}))
    avisar, recuperadas = actualizar(estado, caidas, espera, hoy)

    # IA_TOPE_USD (variable del repo, opcional): avisa una vez al mes al llegar al 80 %.
    gasto = cache.get("consumo", hoy.isoformat()[:7])
    try:
        tope = float(os.getenv("IA_TOPE_USD") or 0) or None
    except ValueError:
        tope = None
    mes = hoy.isoformat()[:7]
    cerca = bool(tope and gasto and gasto >= 0.8 * tope and cache.get("salud", "aviso_gasto") != mes)

    print(f"Caídas hoy: {', '.join(caidas) or 'ninguna'}")
    if not (avisar or recuperadas or cerca):
        texto = ""
        print("Nada nuevo que avisar.")
    else:
        texto = componer(avisar, recuperadas, estado, nombres, gasto, tope, hoy)
        if cerca:
            texto += "\n\n⚠️ Se acerca el tope de gasto del mes."
        print(texto)
    if args.dry_run:
        return 0
    if texto:
        from scripts.investigacion_semanal import avisar_admin
        avisar_admin(texto)
    cache.set("salud", "fuentes", estado)
    if cerca:
        cache.set("salud", "aviso_gasto", mes)
    cache.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
