# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

El Terracampino: periódico digital de la comarca de Tierra de Campos (Palencia,
Valladolid, León y Zamora). Genera un sitio estático a partir de fuentes
oficiales, redactando con IA bajo reglas editoriales estrictas.

Todo el generador es Python, **salvo los publicadores en redes**
(`scripts/publish-instagram.mjs` y `scripts/publish-facebook.mjs`, Node — ver
`docs/instagram.md` y `docs/facebook.md`): son deliberadamente genéricos y
dirigidos por RSS para poder reutilizarse en otros sitios sin tocar código
específico de este proyecto.

## Reglas editoriales (no negociables)

- **Nunca inventar** personas, declaraciones, muertes ni el estado de un
  negocio. Si un dato no es fiable, **se omite** en vez de rellenar.
- **Citar siempre la fuente** y enlazar el documento original.
- **Esquelas**: revisión humana obligatoria, nunca automáticas.
- **Sección "Acompañar"**: jamás publicar que una persona concreta vive sola,
  ni listas de mayores solos (riesgo de robo y abuso).
- **Verificar teléfonos y recursos** antes de publicarlos.
- **Repo público**: no subir texto de medios ajenos (por eso `data/radar/`
  está en `.gitignore`) ni claves.

## Comandos

```bash
python -m sitegen.build              # regenera TODO el sitio en web/ (~8-20 min)
python -m scrapers.<nombre> --dry-run # prueba un scraper aislado, sin escribir
python -m scripts.salud build.log --dry-run  # qué fuentes están caídas, según un log
python -m bot.telegram_bot           # bot en local — ¡parar antes el de Railway!
```

Revisión humana (cada uno es interactivo, uno a uno):

```bash
python -m scripts.revisar_esquelas   # obligatorio antes de publicar una esquela
python -m scripts.revisar_fotos
python -m scripts.revisar_archivo
python -m scripts.listar_chivatazos
python -m scripts.leer_notas         # bloc de notas del admin vía Telegram
```

Contenido y análisis:

```bash
python -m scripts.generar_articulo_blog --tema <tema>   # investigación larga
python -m scripts.desarrollar_pista --listar            # pistas del radar
python -m scripts.detectar_anomalias                    # datos que se salen de su media
python -m scripts.desarrollar_pista --auto 2 --dry-run  # qué pistas saldrían solas hoy
python -m scripts.investigacion_semanal --solo-tema     # qué investigaría esta semana
node scripts/publish-instagram.mjs --dry-run  # ver docs/instagram.md
node scripts/publish-facebook.mjs --dry-run   # ver docs/facebook.md
```

**No hay suite de tests.** La verificación es: `--dry-run` del scraper tocado,
o un build completo mirando los `aviso:` del log.

## Arquitectura

```
scrapers/*.py ──► doc (dict)  ──► sitegen/redactor.py ──► sitegen/build.py ──► web/
   fuentes            │              caché → IA → reglas        render HTML     (estático)
   oficiales          │
                      └─ sitegen/ia.py (prompts + elección de modelo)
```

**`sitegen/redactor.py` es la pieza central**, no `ia.py`: implementa la cadena
de degradación que hace que el build nunca falle — texto ya revisado por un
humano → caché por hash → IA → redactor por reglas (determinista). Todo pasa
por ahí; `ia.py` solo tiene los prompts y decide el modelo.

**Los scrapers degradan con gracia**: si una fuente falla se lanza
`ScraperError`, el build imprime `aviso: ...` y sigue sin ella. Nunca dejar que
un scraper tumbe el build. El precio es que **los fallos son silenciosos**:
revisar los `aviso:` del log, no solo que el build salga en verde.
`scripts/salud.py` los lee en cada build y avisa al admin por Telegram cuando
algo lleva días caído; **si añades una fuente, añádela a su lista `FUENTES`**.
Lonja y embalses conservan el último dato bueno (`cache.o_ultimo_bueno`) cuando
su web no responde.

**Caché de IA** (`sitegen/cache.py`, en `data/cache/`, gitignorada): un JSON por
namespace, clave por hash del contenido. Sin ella el build cuesta ~5× más, así
que el Action la persiste con `actions/cache`. **`ia.PROMPT_VERSION` forma parte
de la clave: subirlo invalida la caché entera y fuerza cientos de llamadas a la
IA en el siguiente build.** Cambiarlo solo a conciencia.

**Dos niveles de modelo** (`sitegen/ia.py`): `MODELO_MECANICO` (barato) para
transformar datos en texto — el tiempo, moderar comentarios — y el modelo
editorial para lo que lleva juicio: plenos, ayudas, investigaciones, pistas.
No abaratar lo segundo: es lo que diferencia al periódico. Ver `docs/costes-ia.md`.

**Supabase como estado compartido** (`sitegen/almacen_*.py`): el bot corre en
Railway (disco efímero) y la revisión y el build corren en otra máquina, así que
fotos, esquelas, archivo, chivatazos, comentarios y notas viven en buckets
privados de Supabase, un objeto JSON por elemento (evita que dos envíos
simultáneos se pisen). Nada es público hasta aprobarse.

## Despliegue

- **Web**: `git push` → **Vercel despliega solo** (raíz del proyecto = `web/`).
- **Build diario**: GitHub Action (`.github/workflows/build-diario.yml`), 24/7.
  GitHub retrasa los horarios de este repo 6-11 h, así que hay varios `cron` y el
  job `turno` decide: un build de madrugada (fecha y tiempo del día) y otro desde
  mediodía (boletines de hoy y envíos de Telegram, solo de 9 a 22 h).
  Si falla o se cancela por timeout avisa al admin por Telegram; además se pierde
  la caché de ese día. Desarrolla y
  publica solo 2 pistas del radar al día (sin sucesos) y fusiona las
  investigaciones automáticas que nadie haya vetado en 48 h.
- **Investigación semanal**: `.github/workflows/investigacion-semanal.yml`
  (martes) abre una PR; **cerrarla = vetar la pieza**. Las lanzadas a mano llevan
  la etiqueta `investigacion-prueba` y nunca se publican solas.
- **El BOP de Valladolid bloquea las IPs de servidores en la nube** (GitHub,
  Railway en EE. UU. y en Ámsterdam: timeout; desde una conexión doméstica
  española responde). Desde el Action siempre sale `aviso: BOP no disponible`:
  no es un fallo pasajero, no reintentar a ciegas.
- **Los portales de plenos (sedelectronica.es) tampoco responden a GitHub** desde
  el 2026-12-13. Las actas se traen, redactan y publican en local con
  `python -m scripts.traer_plenos --publicar` (tarea semanal de Windows, se crea
  con `scripts/programar_plenos.ps1` **en un solo equipo**). `data/plenos.json`
  lleva nuestras crónicas, no el texto de las actas.
- **El bot NO se redespliega con `git push`**: su servicio de Railway no está
  conectado a GitHub. Hay que desplegarlo explícitamente. Tras desplegar aparece
  un conflicto 409 de long-polling mientras convive con la instancia vieja; se
  resuelve solo en segundos.
- **Nunca correr el bot en local** con el de Railway encendido (dos instancias
  con el mismo token = 409 permanente).
- `web/api/*.js` en **CommonJS** (`module.exports`). Con sintaxis ESM falla el
  despliegue **entero**, no solo esa función.
- Las **claves nunca en el navegador**: van en variables de entorno de
  Vercel/Railway. Mapa de qué existe y dónde: `docs/secretos.md` (sin valores).

## Documentación de referencia

`README_PROYECTO.md` (planteamiento y municipios piloto) ·
`docs/lanzamiento.md` (checklist) · `docs/newsletter.md` (MailerLite) ·
`docs/costes-ia.md` · `docs/instagram.md` · `docs/facebook.md` · `docs/acompanar.md` ·
`docs/publicidad.md` · `docs/secretos.md` · `bot/README.md` ·
`docs/ideas-*.md` (backlog).

## Sincronización multi-dispositivo

Este repo se trabaja desde varios equipos Windows distintos.

- Al inicio de sesión: `git fetch origin` + `git pull --rebase` antes de tocar
  código. Si hay cambios locales sin commitear, avísame primero.
- Si hay conflictos, para y muéstramelos.
- Al terminar una tarea: `git add -A`, commit descriptivo en español y
  `git push`. Confirma que el push ha funcionado.
- Nunca commitear node_modules, .env, dist ni build.
