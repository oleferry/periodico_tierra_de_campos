"""Generador del sitio estático de El Terracampino.

Modelo tipo Patch: la portada es un directorio — eliges tu pueblo y lees su página.
Cada pueblo tiene su artículo del tiempo (estilo eltiempodejavimo) y sus noticias.

Datos REALES:
  · Tiempo por municipio vía Open-Meteo (scrapers/weather_openmeteo.py), en modo artículo.
  · Anuncios del BOP de Valladolid del día (scrapers/bop_valladolid.py).

web/ es AUTOCONTENIDO (los assets de marca se copian a web/assets/), para poder
desplegar en Vercel con Root Directory = web sin rutas que escapen del directorio.

    python -m sitegen.build

`depth` = niveles por debajo de web/ (home=0, ficha de municipio=1).
"""

from __future__ import annotations

import csv
import html
import json
import re
import shutil
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from scrapers.bocyl import buscar as bocyl_buscar, to_documents as bocyl_docs
from scrapers.bop_valladolid import SUMARIO_URL, parse_sumario
from scrapers.common import ScraperError, fetch, strip_accents
from scrapers.futbolme import marcador_for as marcador_for_futbolme
from scrapers.siguetuliga import marcador_for as marcador_for_siguetuliga
from scrapers.municipal_wp import fetch_noticias as municipal_noticias
from scrapers.bdns import fetch_ayudas
from scrapers.plenos_sedelectronica import fetch_plenos
from scrapers.weather_openmeteo import build_article, fetch_forecasts, geocode, weather_for
from scrapers.lonja import cotizaciones as lonja_cotizaciones
from scrapers.aemet_avisos import avisos as aemet_avisos
from scrapers.embalses import situacion as situacion_embalses

# Dominio canónico del sitio, en un solo sitio.
#
# Estaba repetido a mano en siete puntos —feed RSS, sitemap, robots, boletín de
# Telegram, enlaces de compartir, Open Graph— y esa dispersión es justo lo que
# hace que un cambio de host se aplique a medias. El canonical de shell() sale
# de aquí, así que todo lo que el sitio dice de sí mismo apunta al mismo sitio.
#
# OJO: tiene que coincidir con lo que sirve Vercel de verdad. Si el panel de
# Vercel redirige a www y aquí pone sin www, el sitemap manda a Google a 93
# URLs que redirigen y el canonical apunta a una página que no responde 200.
SITIO_BASE = "https://www.elterracampino.es"

# Identidad del medio que usan la cabecera, el pie y los datos estructurados
# (schema.org). Un solo sitio por la misma razón que SITIO_BASE: lo que el
# sitio dice de sí mismo a un lector y a un buscador tiene que ser lo mismo.
NOMBRE_MEDIO = "El Terracampino"
LOGO_RUTA = "assets/logo.png"  # dentro de web/; lo copia copy_assets()
REDES = [
    ("Facebook", "https://www.facebook.com/profile.php?id=61592649658185"),
    ("Instagram", "https://www.instagram.com/elterracampino/"),
    ("Telegram", "https://t.me/elterracampino"),
]
from scrapers.paro_sepe import paro_comarca_cacheado
from sitegen import almacen_fotos, cache, ia
from sitegen.contenido import (
    LEYENDAS,
    PUEBLOS_INFO,
    almanaque_del_dia,
    eventos_comarca,
    huerta_del_mes,
    leyenda_de,
    proximas_fiestas,
)
from sitegen.redactor import redactar


def url_publica(ruta: str) -> str:
    """URL absoluta de una página, tal y como la sirve Vercel de verdad.

    El generador escribe ficheros `.html` y enlaza entre ellos con esa
    extensión, pero Vercel sirve la URL limpia: `/huerta` responde 200 y
    `/huerta.html` devuelve un 308 hacia ella.

    Eso convertía en mentira todo lo que el sitio decía de sí mismo. Y el caso
    grave no era el sitemap sino la canonical: `/huerta` se servía con
    `<link rel="canonical" href=".../huerta.html">`, o sea declarando que la
    versión buena de una página que existe es una URL que redirige. Es el mismo
    fallo del host que ya se arregló, con otra cara, y deja el mismo
    aprendizaje: no basta con centralizar el dominio, **hay que comprobar que
    la URL que se publica devuelve 200**.

    Los `<a href>` internos siguen siendo relativos y con `.html`. Funcionan
    (308 y a la página), y reescribirlos obliga a tocar la lógica de `depth`,
    que es donde se rompen los generadores estáticos. Cuestan un salto al
    rastrear; no deciden qué se indexa, que lo deciden canonical y sitemap.

    >>> url_publica("")
    'https://www.elterracampino.es/'
    >>> url_publica("huerta.html")
    'https://www.elterracampino.es/huerta'
    >>> url_publica("blog/pan-candeal.html")
    'https://www.elterracampino.es/blog/pan-candeal'
    >>> url_publica("municipio/mayorga.html")
    'https://www.elterracampino.es/municipio/mayorga'
    >>> url_publica("index.html")
    'https://www.elterracampino.es/'
    """
    ruta = ruta.lstrip("/")
    if ruta.endswith(".html"):
        ruta = ruta[: -len(".html")]
    # `index` no es una página: es la portada de su carpeta.
    if ruta == "index":
        ruta = ""
    elif ruta.endswith("/index"):
        ruta = ruta[: -len("index")]
    return f"{SITIO_BASE}/{ruta}"


ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BRAND = ROOT / "brand"
FOTOS_DIR = ROOT / "data" / "fotos"

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

MUNI_LINKS = {
    "mayorga": {"Web municipal": "https://mayorga.ayuntamientosdevalladolid.es/",
                "Plenos": "https://mayorga.ayuntamientosdevalladolid.es/el-ayuntamiento/organizacion-municipal/plenos-municipales",
                "Sede electrónica": "https://mayorga.sedelectronica.es/"},
    "villalon-de-campos": {"Web municipal": "https://villalondecampos.ayuntamientosdevalladolid.es/",
                "Plenos": "https://villalondecampos.ayuntamientosdevalladolid.es/el-ayuntamiento/organizacion-municipal/plenos-municipales",
                "Sede electrónica": "https://villalondecampos.sedelectronica.es/"},
    "villada": {"Web municipal": "https://villada.es/",
                "Actas de pleno": "https://villada.es/categoria/ayuntamiento/actas-de-pleno/",
                "Sede electrónica": "https://villada.sedelectronica.es/"},
    "medina-de-rioseco": {"Web municipal": "https://medinaderioseco.org/",
                "Plenos": "https://medinaderioseco.org/organizacion-municipal/plenos-municipales/",
                "Sede electrónica": "https://medinaderioseco.sedelectronica.es/"},
    "sahagun": {"Web municipal": "https://www.aytosahagun.es/",
                "Normativa municipal": "https://www.aytosahagun.es/ayuntamiento/normativa-municipal/",
                "Sede electrónica": "https://sahagun.sedelectronica.es/"},
    "valderas": {"Web municipal": "https://www.aytovalderas.es/",
                "Normativa municipal": "https://www.aytovalderas.es/ayuntamiento/normativa-municipal/",
                "Sede electrónica": "https://aytovalderas.sedelectronica.es/"},
    "carrion-de-los-condes": {"Web municipal": "https://carriondeloscondes.org/"},
    "paredes-de-nava": {"Web municipal": "https://paredesdenava.es/"},
    "villalpando": {"Web municipal": "https://villalpando.es/"},
    "becerril-de-campos": {"Web municipal": "https://becerrildecampos.es/"},
    "fuentes-de-nava": {"Web municipal": "https://fuentesdenava.es/"},
    "villarramiel": {"Web municipal": "https://villarramiel.es/"},
}
PILOTS = list(MUNI_LINKS.keys())

# Teléfonos de la sección "Acompañar" (ver docs/acompanar.md). Fuente ÚNICA:
# los usan la página, la hoja A4 imprimible y el bloque de cada ficha de
# municipio. Estaban copiados a mano en dos sitios y así es como acaba
# publicado un número equivocado — la política editorial obliga a verificar
# todo teléfono antes de publicarlo, y no se puede verificar lo que está
# duplicado. Verificados el 2026-07-28; re-verificar al menos una vez al año
# o en cuanto alguien avise de un número que no responde.
TELEFONOS_ACOMPANAR = [
    {
        "nombre": "Emergencias",
        "nombre_hoja": "Emergencias (peligro o urgencia)",
        "tel": "112", "tel_href": "112",
        "coste": "24 horas · todos los días",
        "coste_hoja": "Las 24 horas, todos los días",
        "desc": "Si hay peligro para la vida o la salud, o una urgencia de cualquier tipo. No lo dudes.",
        "emergencia": True,
    },
    {
        "nombre": "Te Acompaña — Cruz Roja",
        "nombre_hoja": "Si te sientes solo — Te Acompaña, de Cruz Roja",
        "tel": "900 444 111", "tel_href": "900444111",
        "coste": "Gratuito · de lunes a viernes, de 10 a 18 h",
        "coste_hoja": "Gratuito · De lunes a viernes, de 10 a 18 horas",
        "desc": "Para quien se siente solo. Escuchan, orientan y acompañan, sin prisa y sin que cueste nada.",
        "emergencia": False,
    },
    {
        "nombre": "Teléfono de la Esperanza",
        "nombre_hoja": "Para hablar, cuando lo necesites — Teléfono de la Esperanza",
        "tel": "717 003 717", "tel_href": "717003717",
        "coste": "Gratuito y anónimo · 24 horas, todos los días",
        "coste_hoja": "Gratuito y anónimo · Las 24 horas, todos los días",
        "desc": "Cuando uno necesita hablar y que le escuchen, a cualquier hora del día o de la noche.",
        "emergencia": False,
    },
]

E = html.escape


_DIAS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_MESES_EN = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def rfc822(fecha_iso: str) -> str:
    """'2026-07-22' -> 'Wed, 22 Jul 2026 00:00:00 GMT' (pubDate de RSS 2.0,
    que exige inglés fijo — con strftime('%a')/('%b') saldría en español si
    el sistema tiene esa locale, así que se listan los nombres a mano)."""
    d = date.fromisoformat(fecha_iso)
    return f"{_DIAS_EN[d.weekday()]}, {d.day:02d} {_MESES_EN[d.month]} {d.year} 00:00:00 GMT"


def fecha_larga(d: date) -> str:
    return f"{DIAS[d.weekday()]}, {d.day} de {MESES[d.month - 1]} de {d.year}"


def miles(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def dec(n, decimales: int = 1) -> str:
    """Número con coma decimal, como se escribe en español ('3,2' y no '3.2')."""
    return f"{n:.{decimales}f}".replace(".", ",")


def url_segura(url: str) -> str:
    """Sube a https los enlaces de fuentes oficiales que lo admiten. El BOCyL los
    publica en http y el navegador puede avisar de "sitio no seguro" justo cuando
    el lector va a comprobar la fuente — que es de lo que presume el periódico.
    Verificado que las URLs de documento del BOCyL responden 200 por https."""
    if url.startswith("http://bocyl.jcyl.es"):
        return "https://" + url[len("http://"):]
    return url


#: Tipos de fuente que son documento oficial. Lo que no esté aquí no se
#: presenta como «fuente oficial» en ningún sitio de la web.
FUENTES_OFICIALES = {"bop", "bocyl", "municipal_news", "municipal_plenary", "subvencion"}


def medio_de_prensa(d: dict) -> str:
    """Nombre del medio del que sale una pieza desarrollada desde el radar."""
    return (d.get("metadata") or {}).get("fuente") or "prensa local"


def fuente_label(d: dict) -> str:
    """Etiqueta corta de la fuente, la que va encima del titular.

    Cada tipo se nombra explícitamente. Antes, cualquier tipo que no estuviera
    en la lista salía como «BOCyL», y las noticias desarrolladas desde prensa
    local (radar_local: Sahagún Digital, El Norte de Castilla…) aparecían
    atribuidas al boletín oficial de la Junta. Un tipo nuevo sin etiqueta sale
    ahora como «Fuente externa» y avisa en el log del build.

    >>> fuente_label({"source_type": "bocyl"})
    'BOCyL'
    >>> fuente_label({"source_type": "radar_local", "metadata": {"fuente": "Sahagún Digital"}})
    'Sahagún Digital'
    >>> fuente_label({"source_type": "radar_local"})
    'Prensa local'
    """
    tipo = d.get("source_type")
    if tipo == "bop":
        return "BOP Valladolid"
    if tipo == "bocyl":
        return "BOCyL"
    if tipo == "municipal_news":
        return "Web municipal"
    if tipo == "municipal_plenary":
        return "Acta de pleno"
    if tipo == "subvencion":
        return "Ayudas y subvenciones"
    if tipo == "radar_local":
        medio = medio_de_prensa(d)
        return medio[:1].upper() + medio[1:]
    print(f"  aviso: source_type sin etiqueta propia: {tipo!r}", file=sys.stderr)
    return "Fuente externa"


def articulo_path(d: dict) -> str:
    return f"noticia/{d['hash'][:16]}.html"


def enlace_doc(d: dict, depth: int) -> tuple[str, str, str]:
    """(href, target, texto del enlace) de una pieza.

    Si hay artículo propio (cuerpo redactado de verdad, no solo titular+entradilla),
    la tarjeta lleva a NUESTRA página, no directa al PDF/HTML oficial — ver
    render_articulo(). Si no hay cuerpo (sin IA, o la IA falló), se cae al enlace
    externo de siempre: mejor eso que fingir un artículo que no existe."""
    if redactar(d).get("cuerpo"):
        return f"{'../' * depth}{articulo_path(d)}", "_self", "Leer la noticia completa →"
    if d.get("source_type") == "radar_local":
        more = f"Leer en {medio_de_prensa(d)} →"
    elif d.get("source_type") in FUENTES_OFICIALES:
        more = "Leer en la fuente oficial →"
    else:
        more = "Leer la fuente →"
    return url_segura(d["url_original"]), "_blank", more


def doc_row(d: dict, *, show_muni: bool, depth: int) -> str:
    r = redactar(d)
    muni = f"{E(d['municipality_name'])} · " if show_muni else ""
    href, target, more = enlace_doc(d, depth)
    rel = ' rel="noopener"' if target == "_blank" else ""
    return f"""<a class="tc-news" href="{E(href)}" target="{target}"{rel}>
      <span class="tc-news-kicker">{muni}{fuente_label(d)} · {d['published_at']}</span>
      <span class="tc-news-titular">{E(r['titular'])}</span>
      <span class="tc-news-entradilla">{E(r['entradilla'])}</span>
      <span class="tc-news-more">{more}</span>
    </a>"""


def render_articulo(d: dict, r: dict) -> str:
    cuerpo_html = "".join(f'<p class="tc-articulo-parrafo">{E(p)}</p>' for p in r["cuerpo"])

    tipo = d.get("source_type")
    fuente_titulo = "Fuente oficial"
    if tipo == "municipal_plenary":
        kicker = f"Acta de pleno · {d['municipality_name']} · {d['published_at']}"
        fuente_txt = f"acta de la sesión plenaria del Ayuntamiento de {d['municipality_name']}."
        fuente_cta = "Ver el documento original (PDF) →"
    elif tipo == "subvencion":
        kicker = f"Ayudas y subvenciones · {d['municipality_name']} · {d['published_at']}"
        fuente_txt = f"convocatoria oficial de {d['municipality_name']}, registrada en la Base de Datos Nacional de Subvenciones (BDNS)."
        fuente_cta = "Ver la convocatoria oficial →"
    elif tipo == "radar_local":
        # Pieza propia a partir de hechos publicados por otro medio: se cita el
        # medio por su nombre y no se llama «oficial» a lo que no lo es.
        medio = medio_de_prensa(d)
        muni = f"{d['municipality_name']} · " if d.get("municipality_name") else ""
        kicker = f"{fuente_label(d)} · {muni}{d['published_at']}"
        fuente_titulo = "Fuente"
        fuente_txt = f"información publicada por {medio}."
        fuente_cta = f"Leer la noticia en {medio} →"
    elif tipo in FUENTES_OFICIALES:
        nombres = {
            "bop": "Boletín Oficial de la Provincia de Valladolid.",
            "bocyl": "Boletín Oficial de Castilla y León (BOCyL).",
            "municipal_news": f"web oficial del Ayuntamiento de {d.get('municipality_name', '')}.",
        }
        kicker = f"{fuente_label(d)} · {d['published_at']}"
        fuente_txt = nombres.get(tipo, "fuente oficial.")
        fuente_cta = "Ver la fuente oficial →"
    else:
        kicker = f"{fuente_label(d)} · {d['published_at']}"
        fuente_titulo = "Fuente"
        fuente_txt = "documento de origen."
        fuente_cta = "Ver el documento de origen →"

    ruta = articulo_path(d)
    if d.get("municipality_slug"):
        volver_href = f'../municipio/{d["municipality_slug"]}.html'
        volver_txt = f"Volver a {d['municipality_name']}"
        migas = ld_migas(("Portada", ""), (d["municipality_name"], f"municipio/{d['municipality_slug']}.html"),
                         (r["titular"], ruta))
    else:
        volver_href, volver_txt = "../index.html", "Volver a portada"
        migas = ld_migas(("Portada", ""), (r["titular"], ruta))
    # La fecha es la que enseña la página (la del documento de origen): no se
    # guarda otra, y declarar una distinta de la visible sería peor.
    datos = [
        ld_noticia(ruta=ruta, titular=r["titular"], entradilla=r["entradilla"],
                   fecha=d.get("published_at"), fuente_url=url_segura(d.get("url_original") or "")),
        migas,
    ]

    body = f"""<article class="tc-wrap tc-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">{E(kicker)}</span>
  <h1>{E(r['titular'])}</h1>
  <p class="tc-articulo-entradilla">{E(r['entradilla'])}</p>
  {cuerpo_html}
  <div class="tc-source-box">
    <strong>{E(fuente_titulo)}:</strong> {E(fuente_txt)}
    <a href="{E(url_segura(d['url_original']))}" target="_blank" rel="noopener">{E(fuente_cta)}</a>
  </div>
  <p class="tc-item-meta"><a href="{E(volver_href)}">← {E(volver_txt)}</a></p>
</div></article>"""
    return shell(f"{r['titular']} — El Terracampino", body, depth=1, desc=r["entradilla"][:150],
                 ruta=ruta, datos=datos)


def blog_articulo_path(slug: str) -> str:
    return f"blog/{slug}.html"


def render_blog_articulo(slug: str, art: dict, *, tema: str, tiene_imagen: bool,
                         fecha: str | None = None) -> str:
    """Artículo largo de investigación (ver ia.py:redactar_investigacion).
    `art['secciones']` ya viene emparejado subtítulo+párrafos — no hay que
    adivinar dónde va cada uno."""
    secciones_html = "".join(
        f'<h2 class="tc-blog-subtitulo">{E(s["subtitulo"])}</h2>' +
        "".join(f'<p class="tc-articulo-parrafo">{E(p)}</p>' for p in s["parrafos"])
        for s in art["secciones"]
    )
    imagen_html = (
        # Las imágenes las genera OpenAI (sitegen/imagenes.py): se dice debajo
        # para que nadie las tome por fotos (ver render_como_lo_hacemos).
        f'<figure class="tc-blog-figura"><img class="tc-blog-imagen" src="../assets/blog/{E(slug)}.jpg" '
        f'alt="Ilustración generada con IA para el reportaje: {E(art["titular"])}">'
        f'<figcaption class="tc-blog-pie">Ilustración generada con inteligencia artificial. '
        f'<a href="../como-lo-hacemos.html">Cómo lo hacemos</a></figcaption></figure>'
        if tiene_imagen else ""
    )
    fuentes_html = "".join(f"<li>{E(f)}</li>" for f in art.get("fuentes_usadas", []))
    # Por defecto la pieza es una investigación; algunas (p. ej. un homenaje) traen
    # su propia etiqueta en art["seccion_label"] para no rotularse como tal.
    seccion_label = art.get("seccion_label") or f"Investigación · {tema}"
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">{E(seccion_label)}</span>
  <h1>{E(art['titular'])}</h1>
  <p class="tc-articulo-entradilla">{E(art['entradilla'])}</p>
  {imagen_html}
  {secciones_html}
  <div class="tc-source-box">
    <strong>Fuentes:</strong>
    <ul class="tc-links-list">{fuentes_html}</ul>
  </div>
  {bloque_compartir(url_publica(f"blog/{slug}.html"), art['titular'])}
  <p class="tc-item-meta"><a href="../index.html">← Volver a portada</a></p>
</div></article>"""
    return envolver_blog(slug, art, body, fecha=fecha or date.today().isoformat(),
                         tiene_imagen=tiene_imagen)


def envolver_blog(slug: str, art: dict, body: str, *, fecha: str, tiene_imagen: bool) -> str:
    """Envoltorio de un reportaje (cabecera, pie, canonical, Open Graph y datos
    estructurados). Aparte del cuerpo porque scripts/refrescar_blog.py vuelve a
    envolver reportajes ya publicados sin tocar su texto, y tiene que ponerles
    exactamente lo mismo que a uno recién generado. `art` basta con que traiga
    titular y entradilla: vale la entrada de data/blog/articulos.json."""
    ruta = blog_articulo_path(slug)
    url = url_publica(ruta)
    image = f"{SITIO_BASE}/assets/blog/{slug}.jpg" if tiene_imagen else ""
    # Sin isBasedOn: las fuentes de un reportaje se guardan como texto
    # ("Diario X, 2025-01-08"), no como URL, y no se van a fabricar enlaces.
    datos = [
        ld_noticia(ruta=ruta, titular=art["titular"], entradilla=art["entradilla"],
                   fecha=fecha, imagen=image),
        ld_migas(("Portada", ""), (art["titular"], ruta)),
    ]
    return shell(f"{art['titular']} — El Terracampino", body, depth=1, desc=art["entradilla"][:150],
                 ruta=ruta, url=url, image=image, og_title=art["titular"], datos=datos)


def bloque_compartir(url: str, titulo: str) -> str:
    """Botón de compartir al final de una pieza. En un periódico de pueblo todo
    circula por el grupo de WhatsApp de la familia: sin esto se renuncia a la
    vía por la que de verdad llegan lectores nuevos."""
    from urllib.parse import quote
    texto = quote(f"{titulo} — {url}")
    return f"""<div class="tc-compartir">
    <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">¿Te ha parecido interesante?</span>
    <p class="tc-pieza-cuerpo">Mándaselo a quien creas que le va a interesar.</p>
    <p><a class="tc-button" href="https://wa.me/?text={texto}" target="_blank" rel="noopener">Compartir por WhatsApp</a>
    <button class="tc-button tc-button--sec" type="button" onclick="navigator.clipboard&amp;&amp;navigator.clipboard.writeText('{url}').then(function(){{this.textContent='¡Enlace copiado!';}}.bind(this));">Copiar el enlace</button></p>
  </div>"""


def load_municipios() -> dict[str, dict]:
    out = {}
    with (ROOT / "data" / "municipios_tierra_de_campos.csv").open(encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out[row["slug"]] = row
    return out


def copy_assets() -> None:
    """Copia los assets de marca a web/assets/ para que web/ sea autocontenido."""
    dst = WEB / "assets"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy(BRAND / "web" / "brand-tokens.css", dst / "brand-tokens.css")
    # favicon.svg quedó obsoleto: era el símbolo "T sobre surcos" descartado en
    # 2026-07-12 a favor del logo ilustrado (pastor+oveja+espiga) — se sustituye
    # aquí por el favicon PNG real del logo vigente (kit de marca v1.2).
    shutil.copy(BRAND / "logos" / "favicon-32.png", dst / "favicon-32.png")
    shutil.copy(BRAND / "logos" / "favicon-192.png", dst / "favicon-192.png")
    shutil.copy(BRAND / "logos" / "el-terracampino-ilustrado-transparente.png", WEB / LOGO_RUTA)

    # Las fotos de vecinos ya no se copian aquí: las descarga del almacén
    # compartido cargar_fotos_aprobadas(), directamente a web/assets/fotos/.

    # Imágenes de artículos de blog (ver scripts/generar_articulo_blog.py):
    # se generan una vez con OpenAI y quedan en data/blog/imagenes/.
    blog_imagenes = ROOT / "data" / "blog" / "imagenes"
    if blog_imagenes.exists():
        dst_blog = dst / "blog"
        dst_blog.mkdir(parents=True, exist_ok=True)
        for f in blog_imagenes.glob("*.jpg"):
            shutil.copy(f, dst_blog / f.name)


def cargar_fotos_aprobadas() -> dict[str, list[dict]]:
    """Fotos de vecinos ya revisadas, agrupadas por municipio. Vienen del
    almacén compartido en Supabase (sitegen/almacen_fotos.py) porque el bot
    que las recibe corre en Railway, no aquí. Se descargan a
    web/assets/fotos/ para servirlas como ficheros estáticos del sitio.

    Si el almacén no está configurado o falla, se sigue sin fotos: no vale la
    pena tumbar el build entero del sitio por esto."""
    if not almacen_fotos.disponible():
        return {}
    try:
        aprobadas = almacen_fotos.listar_aprobadas()
    except almacen_fotos.AlmacenError as exc:
        print(f"  aviso: sin fotos de vecinos ({exc})", file=sys.stderr)
        return {}

    destino = WEB / "assets" / "fotos"
    destino.mkdir(parents=True, exist_ok=True)
    por_slug: dict[str, list[dict]] = {}
    for foto in aprobadas:
        archivo = f"{foto['id']}.jpg"
        ruta = destino / archivo
        if not ruta.exists():  # ya descargada en un build anterior
            ruta.write_bytes(almacen_fotos.descargar(f"aprobadas/{foto['id']}.jpg"))
        por_slug.setdefault(foto["pueblo_slug"], []).append({
            "id": foto["id"], "archivo": archivo,
            "pie": foto.get("pie", ""), "fecha": foto.get("fecha", ""),
        })
    if aprobadas:
        print(f"  {len(aprobadas)} fotos de vecinos aprobadas")
    return por_slug


def cargar_esquelas() -> dict[str, list[dict]]:
    """Esquelas ya revisadas por Daniel (sitegen/almacen_esquelas.py), agrupadas
    por municipio. Vienen del formulario de la web (web/api/esquela.js) y pasan
    SIEMPRE por revisión humana antes de publicarse. Si hay foto, se descarga a
    web/assets/esquelas/. Si el almacén no está o falla, se sigue sin esquelas."""
    from sitegen import almacen_esquelas
    if not almacen_esquelas.disponible():
        return {}
    try:
        publicadas = almacen_esquelas.listar_publicadas()
    except almacen_esquelas.AlmacenError as exc:
        print(f"  aviso: sin esquelas ({exc})", file=sys.stderr)
        return {}

    destino = WEB / "assets" / "esquelas"
    por_slug: dict[str, list[dict]] = {}
    for e in publicadas:
        archivo = None
        if e.get("tiene_foto"):
            destino.mkdir(parents=True, exist_ok=True)
            archivo = f"{e['id']}.jpg"
            ruta = destino / archivo
            if not ruta.exists():
                try:
                    ruta.write_bytes(almacen_esquelas.descargar(f"publicadas/{e['id']}.jpg"))
                except almacen_esquelas.AlmacenError:
                    archivo = None
        e["archivo"] = archivo
        # La fecha de referencia para ordenar y decidir "reciente" vs archivo:
        # la del fallecimiento si consta, si no la de aprobación.
        e["_fecha_orden"] = e.get("fecha_fallecimiento") or (e.get("aprobada_en") or "")[:10]
        por_slug.setdefault(e.get("pueblo_slug", ""), []).append(e)
    for lista in por_slug.values():
        lista.sort(key=lambda x: x["_fecha_orden"], reverse=True)
    if publicadas:
        print(f"  {len(publicadas)} esquelas publicadas")
    return por_slug


def cargar_archivo_fotografico() -> dict[str, list[dict]]:
    """Fotos antiguas del archivo comunitario ya revisadas
    (sitegen/almacen_archivo.py), agrupadas por municipio y descargadas a
    web/assets/archivo/. Si el almacén no está o falla, se sigue sin archivo."""
    from sitegen import almacen_archivo
    if not almacen_archivo.disponible():
        return {}
    try:
        publicadas = almacen_archivo.listar_publicadas()
    except almacen_archivo.AlmacenError as exc:
        print(f"  aviso: sin archivo fotográfico ({exc})", file=sys.stderr)
        return {}

    destino = WEB / "assets" / "archivo"
    por_slug: dict[str, list[dict]] = {}
    for f in publicadas:
        destino.mkdir(parents=True, exist_ok=True)
        archivo = f"{f['id']}.jpg"
        ruta = destino / archivo
        if not ruta.exists():
            try:
                ruta.write_bytes(almacen_archivo.descargar(f"publicadas/{f['id']}.jpg"))
            except almacen_archivo.AlmacenError:
                continue
        f["archivo"] = archivo
        por_slug.setdefault(f.get("pueblo_slug", ""), []).append(f)
    # Orden: por año si se puede leer un número, si no las más recientes de envío.
    def _clave(x: dict):
        m = re.search(r"\d{4}", str(x.get("anio") or ""))
        return (0, int(m.group(0))) if m else (1, x.get("aprobada_en", ""))
    for lista in por_slug.values():
        lista.sort(key=_clave)
    if publicadas:
        print(f"  {len(publicadas)} fotos del archivo")
    return por_slug


def cargar_noticias_propias() -> dict[str, list[dict]]:
    """Piezas propias desarrolladas desde el radar (scripts/desarrollar_pista.py),
    agrupadas por municipio. Solo las marcadas 'publicado': un borrador nunca
    llega a la web.

    Viven en la ficha de su pueblo y, desde el restyling de 2026-11, también en
    "Lo último" de la portada (ver pool_noticias): eran lo más fresco del
    periódico y nadie las veía. El "a un vecino de Villada no le interesa lo de
    Sahagún" (decisión de 2026-07-17) lo resuelve el bloque "Tu pueblo", que pone
    primero el pueblo del lector."""
    manifest = ROOT / "data" / "noticias" / "propias.json"
    if not manifest.exists():
        return {}
    por_slug: dict[str, list[dict]] = {}
    for d in json.loads(manifest.read_text(encoding="utf-8")):
        if d.get("estado") == "publicado":
            por_slug.setdefault(d["municipality_slug"], []).append(d)
    return por_slug


def cargar_comentarios_aprobados(limite: int = 12) -> list[dict]:
    """Comentarios del grupo de discusión de Telegram ya moderados por IA
    (scripts/moderar_comentarios.py, ejecución autónoma sin revisión humana —
    ver sitegen/almacen_comentarios.py). Si el almacén no está configurado o
    falla, el sitio sigue sin el tablón: no es motivo para tumbar el build."""
    from sitegen import almacen_comentarios
    if not almacen_comentarios.disponible():
        return []
    try:
        return almacen_comentarios.listar_aprobados()[:limite]
    except almacen_comentarios.AlmacenError as exc:
        print(f"  aviso: sin comentarios del tablón ({exc})", file=sys.stderr)
        return []


CATEGORIAS_DIRECTORIO = {
    "sanidad": "Sanidad",
    "alimentacion": "Alimentación",
    "hosteleria": "Hostelería y alojamiento",
    "oficios": "Oficios y talleres",
    "peluqueria": "Peluquería y estética",
    "taxi": "Taxi",
    "otros": "Otros servicios",
}


def cargar_directorio_servicios() -> dict[str, list[dict]]:
    """Directorio de servicios y profesionales por pueblo (data/directorio_servicios.json).
    Investigado a mano en fuentes públicas (Páginas Amarillas, webs municipales,
    Google Business) — NO es un scraper automático: no hay fuente única fiable
    para esto, así que se actualiza por rondas de investigación puntuales, no
    en cada build. Los teléfonos/direcciones con fuentes contradictorias se
    omitieron ya en el propio JSON en vez de arriesgar un dato erróneo."""
    path = ROOT / "data" / "directorio_servicios.json"
    if not path.exists():
        return {}
    datos = json.loads(path.read_text(encoding="utf-8"))
    datos.pop("_notas", None)
    datos.pop("_verificado", None)
    return datos


def _mes_anio_verificacion() -> str:
    """'julio de 2026' de la última verificación del directorio, para el aviso
    de frescura de la web. Vacío si no consta."""
    path = ROOT / "data" / "directorio_servicios.json"
    if not path.exists():
        return ""
    fecha = json.loads(path.read_text(encoding="utf-8")).get("_verificado")
    if not fecha:
        return ""
    try:
        d = date.fromisoformat(fecha)
    except ValueError:
        return ""
    return f"{MESES[d.month - 1]} de {d.year}"


def cargar_blog_articulos() -> list[dict]:
    """Artículos de blog/investigación ya publicados (ver scripts/generar_articulo_blog.py).
    Es un índice ligero: el HTML de cada artículo ya está escrito en web/blog/,
    esto solo sirve para listarlos en portada."""
    manifest = ROOT / "data" / "blog" / "articulos.json"
    if not manifest.exists():
        return []
    return json.loads(manifest.read_text(encoding="utf-8"))


def render_feed_rss(articulos: list[dict]) -> str:
    """RSS 2.0 de las investigaciones publicadas (solo blog, no las noticias
    del día a día — son las piezas que de verdad merece la pena compartir en
    redes). Pensado para conectar con Zapier ("New Item in Feed" → Facebook
    Pages "Create Page Post"): Zapier ya tiene su propia app aprobada por
    Meta, así que autorizar la Página se hace desde el propio Zapier sin
    pasar por ninguna revisión nuestra.

    Cada item ya viene con titular+entradilla redactados y revisados por un
    humano antes de fusionarse a main (ver docs de scripts/desarrollar_pista.py
    y scripts/generar_articulo_blog.py) — este feed no añade riesgo editorial
    nuevo, solo sindica lo que ya está publicado."""
    base = SITIO_BASE
    items = "".join(f"""  <item>
    <title>{E(a['titular'])}</title>
    <link>{E(url_publica(f"blog/{a['slug']}"))}</link>
    <guid isPermaLink="true">{E(url_publica(f"blog/{a['slug']}"))}</guid>
    <description>{E(a['entradilla'])}</description>
    <pubDate>{rfc822(a['fecha'])}</pubDate>
  </item>
""" for a in articulos)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
  <title>El Terracampino — Investigaciones</title>
  <link>{base}/</link>
  <description>Reportajes de investigación de Tierra de Campos, con datos oficiales y fuente citada.</description>
  <language>es-es</language>
{items}</channel>
</rss>
"""


# ------------------------------------------------------ datos estructurados
#
# JSON-LD de schema.org: lo que leen los buscadores y los asistentes de IA para
# saber QUÉ es el sitio y QUÉ es cada pieza, sin adivinarlo del HTML.
#
# La regla editorial vale aquí igual que en el texto: **nada se rellena**.
# Cada valor sale de los datos de la pieza o de las constantes de arriba, y lo
# que el sitio no dice de sí mismo no se declara. Por eso NO hay (todavía):
# - foundingDate ni sede: la web no publica ni el año de fundación ni la sede
#   editorial. Si algún día lo dice una página, se añade apuntando a ella.
# - publishingPrinciples / correctionsPolicy / ethicsPolicy: esas propiedades
#   piden la URL de una página con esa política, y no existe ninguna publicada
#   (editorial/politica_editorial.md vive solo en el repo).
# - author persona: las piezas no llevan firma; el autor es el propio medio.
# - dateModified: no se guarda cuándo se reescribe una pieza.

ID_MEDIO = f"{SITIO_BASE}/#medio"
ID_WEB = f"{SITIO_BASE}/#web"


def ld_sitio() -> list[dict]:
    """El medio y el sitio web: van en todas las páginas."""
    return [
        {
            "@type": "NewsMediaOrganization",
            "@id": ID_MEDIO,
            "name": NOMBRE_MEDIO,
            "url": url_publica(""),
            "logo": {"@type": "ImageObject", "url": f"{SITIO_BASE}/{LOGO_RUTA}"},
            "sameAs": [url for _, url in REDES],
            # Quién es la propietaria y quién lo desarrolla: lo dice el aviso legal.
            "ownershipFundingInfo": url_publica("aviso-legal.html"),
        },
        {
            "@type": "WebSite",
            "@id": ID_WEB,
            "url": url_publica(""),
            "name": NOMBRE_MEDIO,
            "inLanguage": "es-ES",
            "publisher": {"@id": ID_MEDIO},
        },
    ]


def ld_migas(*pasos: tuple[str, str]) -> dict:
    """BreadcrumbList a partir de (nombre, ruta dentro de web/). Tiene que
    coincidir con la navegación que ve el lector (el «← Volver a…» de la
    página), no con una jerarquía inventada para el buscador."""
    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": nombre, "item": url_publica(ruta)}
            for i, (nombre, ruta) in enumerate(pasos, 1)
        ],
    }


def ld_noticia(*, ruta: str, titular: str, entradilla: str, fecha: str | None,
               imagen: str = "", fuente_url: str = "") -> dict:
    """NewsArticle de una pieza. `fuente_url` es el documento público del que
    sale (acta, boletín, convocatoria, noticia citada): es la promesa del
    periódico —traducir sin inventar— dicha en un formato que se lee solo."""
    url = url_publica(ruta)
    art = {
        "@type": "NewsArticle",
        "@id": f"{url}#noticia",
        "headline": titular,
        "description": entradilla,
        "url": url,
        "mainEntityOfPage": url,
        "inLanguage": "es-ES",
        "isPartOf": {"@id": ID_WEB},
        "publisher": {"@id": ID_MEDIO},
        "author": {"@id": ID_MEDIO},
    }
    if fecha:
        art["datePublished"] = fecha
    if imagen:
        art["image"] = imagen
    if fuente_url:
        art["isBasedOn"] = fuente_url
    return art


def json_ld(nodos: list[dict]) -> str:
    """<script type="application/ld+json"> con un @graph.

    Se serializa con json.dumps (nunca a mano) y se escapan `<`, `>` y `&`
    como \\u003c, \\u003e y \\u0026: dentro de un <script> el navegador corta
    en el primer `</script>`, venga de donde venga, y los titulares salen de
    fuentes externas. El JSON resultante es equivalente para cualquier lector.

    >>> html = json_ld([{"headline": "a</script>b & c"}])
    >>> html.count("</script>")
    1
    >>> dentro = html[len('<script type="application/ld+json">'):-len("</script>")]
    >>> json.loads(dentro)["@graph"][0]["headline"]
    'a</script>b & c'
    """
    texto = json.dumps({"@context": "https://schema.org", "@graph": nodos},
                       ensure_ascii=False, separators=(",", ":"))
    texto = texto.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/ld+json">{texto}</script>'


# --------------------------------------------------------------- plantilla

def shell(title: str, body: str, depth: int, *, desc: str = "", url: str = "",
          image: str = "", og_title: str = "", ruta: str | None = None,
          datos: list[dict] | None = None) -> str:
    up = "../" * depth  # dentro de web/
    # Canonical: `ruta` es la ruta del fichero dentro de web/ ("" para la
    # portada). Cada render_* sabe qué página produce, así que la pone él y no
    # hay que arrastrarla desde quien escribe el fichero.
    #
    # Sin canonical, cualquier duplicado —la misma página con parámetros de
    # campaña, o servida por otro host— compite consigo misma y Google reparte
    # las señales en vez de sumarlas. `ruta is None` (y no `if ruta`) porque la
    # portada es cadena vacía y también necesita el suyo.
    link_canonical = (
        f'<link rel="canonical" href="{url_publica(ruta)}">' if ruta is not None else ""
    )
    meta_desc = f'<meta name="description" content="{E(desc)}">' if desc else ""
    # Open Graph: solo se emite si el llamador pasa `url` (páginas pensadas para
    # compartirse, como los artículos de blog). El resto de páginas se quedan
    # igual que siempre — sin esto Facebook/WhatsApp no arman tarjeta de
    # previsualización decente al compartir un enlace, y caen a un genérico sin
    # imagen ni título propio.
    meta_og = ""
    if url:
        og_partes = [
            '<meta property="og:type" content="article">',
            f'<meta property="og:title" content="{E(og_title or title)}">',
            f'<meta property="og:url" content="{E(url)}">',
        ]
        if desc:
            og_partes.append(f'<meta property="og:description" content="{E(desc)}">')
        if image:
            og_partes.append(f'<meta property="og:image" content="{E(image)}">')
            og_partes.append('<meta name="twitter:card" content="summary_large_image">')
        else:
            og_partes.append('<meta name="twitter:card" content="summary">')
        meta_og = "\n".join(og_partes)
    # Datos estructurados: el medio y el sitio siempre; lo propio de la página
    # (noticia, migas, lugar) lo pasa cada render_* en `datos`.
    ld = json_ld(ld_sitio() + (datos or []))
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{E(title)}</title>
{meta_desc}
{link_canonical}
{meta_og}
{ld}
<link rel="icon" href="{up}assets/favicon-32.png" type="image/png" sizes="32x32">
<link rel="icon" href="{up}assets/favicon-192.png" type="image/png" sizes="192x192">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=PT+Serif:wght@400;700&family=Atkinson+Hyperlegible:wght@400;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<link rel="stylesheet" href="{up}assets/brand-tokens.css">
<link rel="stylesheet" href="{up}assets/site.css">
<link rel="alternate" type="application/rss+xml" title="El Terracampino — Investigaciones" href="{up}feed.xml">
</head>
<body class="tc-furrows">
{header(depth)}
{body}
{footer(depth)}
{newsletter_popup(depth)}
<script>window.va = window.va || function () {{ (window.vaq = window.vaq || []).push(arguments); }};</script>
<script defer src="/_vercel/insights/script.js"></script>
</body>
</html>
"""


def header(depth: int) -> str:
    """Cabecera con menú. En móvil el menú se despliega a pantalla completa desde
    un botón de tres rayas: antes era una tira con scroll lateral sin ninguna
    pista de que se podía deslizar, así que 7 de las 10 secciones —entre ellas
    Esquelas y Acompañar, las que más busca el público mayor— eran invisibles."""
    up = "../" * depth
    home = up + "index.html"
    return f"""<header class="tc-header"><div class="tc-wrap tc-header-inner">
  <a href="{home}" class="tc-logo"><img src="{up}{LOGO_RUTA}" alt="{NOMBRE_MEDIO}" height="52"></a>
  <button class="tc-nav-toggle" id="tc-nav-toggle" aria-expanded="false" aria-controls="tc-nav">☰ Menú</button>
  <nav class="tc-nav" id="tc-nav">
    <button class="tc-nav-cerrar" id="tc-nav-cerrar" aria-label="Cerrar el menú">×</button>
    <a href="{home}">Portada</a>
    <a href="{home}#ultimo">Lo último</a>
    <a href="{home}#pueblos">Los pueblos</a>
    <a href="{home}#blog">Investigaciones</a>
    <a href="{up}campo.html">El campo</a>
    <a href="{up}huerta.html">Huerta</a>
    <a href="{up}leyendas.html">Leyendas</a>
    <a href="{up}esquelas.html">Esquelas</a>
    <a href="{up}acompanar.html">Acompañar</a>
    <a href="{up}archivo.html">Archivo</a>
  </nav>
</div>
<script>
(function() {{
  var b = document.getElementById("tc-nav-toggle"), n = document.getElementById("tc-nav"),
      c = document.getElementById("tc-nav-cerrar");
  if (!b || !n) return;
  function abrir(v) {{
    n.classList.toggle("tc-nav--abierto", v);
    b.setAttribute("aria-expanded", v ? "true" : "false");
    document.body.style.overflow = v ? "hidden" : "";
  }}
  b.addEventListener("click", function() {{ abrir(!n.classList.contains("tc-nav--abierto")); }});
  if (c) c.addEventListener("click", function() {{ abrir(false); }});
  // Al tocar una sección se cierra solo: si no, el menú tapaba la página a la
  // que acabas de saltar cuando el destino está en la misma página (#pueblos).
  n.addEventListener("click", function(e) {{ if (e.target.tagName === "A") abrir(false); }});
  document.addEventListener("keydown", function(e) {{ if (e.key === "Escape") abrir(false); }});
}})();
</script></header>"""


def newsletter_popup(depth: int) -> str:
    """Popup de suscripción + cableado de TODOS los formularios .tc-form de la
    página contra /api/suscribir (web/api/suscribir.js, función de Vercel que
    habla con MailerLite en servidor — la clave nunca toca el navegador).

    Ofrece las DOS vías de suscripción (correo semanal + Telegram diario) en el
    mismo popup, en vez de un segundo popup aparte: antes vivían solo en el pie
    de página, donde casi nadie llega a verlas, y añadir una segunda ventana
    emergente habría sido más intrusivo, justo lo contrario de lo que se acaba
    de arreglar en la revisión de usabilidad.

    El popup sale una sola vez por visitante (localStorage), a partir de la
    SEGUNDA página que abre, y no vuelve a molestar ni aunque cierre sin
    suscribirse. Antes salía a los 3 segundos de la primera visita: a quien
    llegaba por el QR de un cartel se le tapaba el pueblo antes de verlo."""
    up = "../" * depth
    return f"""<div class="tc-popup-overlay" id="tc-popup-overlay">
  <div class="tc-popup" role="dialog" aria-label="Recibe El Terracampino">
    <button class="tc-popup-close" id="tc-popup-close" aria-label="Cerrar">×</button>
    <h2>No te pierdas lo de tu pueblo</h2>
    <p>Elige cómo prefieres recibirlo — puedes con los dos.</p>
    <div class="tc-popup-opcion">
      <p class="tc-popup-opcion-titulo">📧 Un correo a la semana</p>
      <p class="tc-popup-opcion-texto">Lo que pasa cerca, contado claro. Al apuntarte te mandamos además los cinco reportajes que ya hemos publicado, uno por semana.</p>
      <form class="tc-form"><input class="tc-input" type="email" placeholder="tu@correo.es" aria-label="Correo" required><input type="text" name="web" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px;" aria-hidden="true"><button class="tc-button" type="submit">Suscribirme</button></form>
    </div>
    <div class="tc-popup-opcion">
      <p class="tc-popup-opcion-titulo">💬 Telegram, al momento</p>
      <p class="tc-popup-opcion-texto">Un mensaje cuando hay algo que contar de verdad: el tiempo con la noticia del día, o un aviso importante. Telegram es una app gratuita, parecida a WhatsApp.</p>
      <p><a class="tc-button tc-button--ghost" href="https://t.me/elterracampino" target="_blank" rel="noopener">Unirme al canal de Telegram</a></p>
    </div>
  </div>
</div>
<script>
// "Otro pueblo…" en los formularios. La comarca tiene 178 municipios y el sitio
// solo hace ficha de unos 20: sin esto, una familia de Cuenca de Campos o de
// Castromocho no podía publicar la esquela de su madre porque, literalmente, no
// había opción que marcar. El pueblo escrito a mano llega en el mismo campo y
// lo ve el revisor humano, que es quien decide.
function puebloElegido(idSelect, idOtro) {{
  var s = document.getElementById(idSelect), o = document.getElementById(idOtro);
  if (s && s.value === "_otro" && o) return (o.value || "").trim();
  return s ? s.value : "";
}}
document.addEventListener("DOMContentLoaded", function() {{
  [["es-pueblo", "es-pueblo-otro"], ["ar-pueblo", "ar-pueblo-otro"],
   ["tc-chiv-pueblo", "tc-chiv-pueblo-otro"]].forEach(function(par) {{
    var s = document.getElementById(par[0]), o = document.getElementById(par[1]);
    if (!s || !o) return;
    s.addEventListener("change", function() {{
      var otro = s.value === "_otro";
      o.hidden = !otro;
      o.required = otro;
      if (otro) o.focus();
    }});
  }});
}});
(function() {{
  var API = "{up}api/suscribir";
  // Todos los formularios de suscripción de la página (popup + pie) van al
  // mismo endpoint; el resultado se muestra en el propio formulario.
  document.querySelectorAll("form.tc-form").forEach(function(form) {{
    form.addEventListener("submit", function(e) {{
      e.preventDefault();
      var email = form.querySelector('input[type="email"]');
      var honey = form.querySelector('input[name="web"]');
      var btn = form.querySelector("button");
      btn.disabled = true; btn.textContent = "Un momento…";
      fetch(API, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ email: email.value, web: honey ? honey.value : "" }}),
      }}).then(function(r) {{ return r.json().then(function(d) {{ return {{ ok: r.ok, d: d }}; }}); }})
        .then(function(res) {{
          if (res.ok) {{
            // Con doble confirmación, un "bienvenido" a secas hacía que la gente
            // diera por hecho que ya estaba y no confirmara nunca. Hay que decir
            // exactamente qué tiene que hacer ahora.
            form.innerHTML = "<p class=\\"tc-form-ok\\">Casi está. Te hemos mandado un correo: <strong>ábrelo y pulsa el enlace para confirmar</strong>. Si no lo ves en unos minutos, mira en la carpeta de spam o correo no deseado.</p>";
            localStorage.setItem("tc_newsletter_popup_visto", "1");
          }} else {{
            btn.disabled = false; btn.textContent = "Suscribirme";
            alert(res.d.error || "No se pudo completar el alta. Inténtalo más tarde.");
          }}
        }})
        .catch(function() {{
          btn.disabled = false; btn.textContent = "Suscribirme";
          alert("No se pudo completar el alta. Inténtalo más tarde.");
        }});
    }});
  }});

  var KEY = "tc_newsletter_popup_visto";
  if (localStorage.getItem(KEY)) return;
  var overlay = document.getElementById("tc-popup-overlay");
  var close = document.getElementById("tc-popup-close");
  function ocultar() {{
    overlay.classList.remove("tc-popup-overlay--visible");
    document.body.style.overflow = "";
    localStorage.setItem(KEY, "1");
  }}
  // No se lanza encima de un reportaje: es justo el momento en que el lector
  // decide si se queda, y taparle el titular antes de haber leído tres frases
  // es pedirle el correo antes de haberle dado nada.
  if (document.querySelector(".tc-blog-articulo")) return;
  // Ni a quien viene a ver o mandar una esquela, a buscar compañía o a
  // escribirnos: está a otra cosa, y más importante.
  if (/[/](esquela|acompanar|archivo-enviar|chivatazo|cartel)/.test(location.pathname)) return;
  // Solo cuando abre una página DISTINTA de la primera (recargar no cuenta).
  var primera = localStorage.getItem("tc_primera_pagina");
  if (!primera) localStorage.setItem("tc_primera_pagina", location.pathname);
  if (!primera || primera === location.pathname) return;
  setTimeout(function() {{
    overlay.classList.add("tc-popup-overlay--visible");
    // Bloquear el scroll de detrás: si no, la página se movía por debajo del
    // cartel y se podía mover pero no leer.
    document.body.style.overflow = "hidden";
  }}, 3000);
  close.addEventListener("click", ocultar);
  overlay.addEventListener("click", function(e) {{ if (e.target === overlay) ocultar(); }});
  // Escape y tocar fuera: antes la ÚNICA salida era una "×" diminuta, y quien
  // no la acertaba se quedaba encerrado en el cartel.
  document.addEventListener("keydown", function(e) {{
    if (e.key === "Escape" && overlay.classList.contains("tc-popup-overlay--visible")) ocultar();
  }});
}})();
</script>"""


def footer(depth: int) -> str:
    up = "../" * depth
    home = up + "index.html"
    redes = "".join(f'<a href="{url}" target="_blank" rel="noopener">{nombre}</a>' for nombre, url in REDES)
    return f"""<footer class="tc-footer"><div class="tc-wrap">
  <p class="tc-aviso">Este medio resume información pública procedente de fuentes oficiales y abiertas. Los resúmenes no sustituyen al documento original. Ante cualquier trámite, plazo, ayuda o acuerdo municipal, consulta siempre la fuente oficial enlazada.</p>
  <div class="tc-footer-links"><a href="{home}">Portada</a><a href="{up}gente.html">Gente de Campos</a><a href="{up}chivatazo.html">¿Sabes algo? Cuéntanoslo</a><a href="{up}como-lo-hacemos.html">Cómo lo hacemos</a><a href="{up}aviso-legal.html">Aviso legal</a><span>El tiempo: Open-Meteo · Boletines: BOCyL, BOP y sedes municipales</span><span>elterracampino.es</span></div>
  <div class="tc-footer-redes">Síguenos: {redes}</div>
  <p class="tc-aviso tc-propiedad">El Terracampino es un medio propiedad de María Vega Blanco. Desarrollado por <a href="{up}aviso-legal.html">Naraya Services Cloud Consulting S.L.</a></p>
  <a class="tc-subvencion" href="{up}subvenciones.html" aria-label="Actividad subvencionada: Fomento del autoempleo en Castilla y León 2026. Ver detalles">
    <img src="{up}assets/ayudas/ministerio-trabajo-sepe.jpg" alt="Ministerio de Trabajo y Economía Social · SEPE" width="465" height="135" loading="lazy">
    <img src="{up}assets/ayudas/junta-castilla-y-leon.png" alt="Junta de Castilla y León" width="214" height="119" loading="lazy">
    <span>Actividad subvencionada · Fomento del autoempleo en Castilla y León 2026</span>
  </a>
</div></footer>"""


def selector(built: list[dict], depth: int) -> str:
    up = "../" * depth
    opts = "".join(f'<option value="{up}municipio/{m["slug"]}.html">{E(m["name"])}</option>' for m in built)
    return f"""<select class="tc-muni-select" aria-label="Elige tu pueblo" onchange="if(this.value)location.href=this.value;">
    <option value="">Elige tu pueblo…</option>{opts}</select>"""


# Palabras que hacen una noticia más relevante que el trámite repetitivo.
_JUGOSO = [
    ("plan general", 5), ("presupuest", 4), ("modificacion presupuestaria", 4),
    ("licitaci", 5), ("planta", 5), ("industrial", 4), ("poligono industrial", 5),
    ("fotovoltaic", 5), ("eolic", 5), ("solar", 4), ("parque", 3), ("aceite", 4),
    ("cereal", 3), ("legumbre", 3), ("centro", 2), ("empresa", 3), ("s.l.", 3), ("s.a.", 3),
    ("pleno", 3), ("acuerdo", 2), ("subvenci", 4), ("ayuda", 3), ("expropiaci", 3),
    ("electrica", 2), ("agua", 2), ("residuo", 3), ("empleo", 4), ("contrat", 3),
]
_PENALIZA = [("declaracion de ruina", -4), ("uso excepcional de suelo rustico", -2),
             ("via pecuaria", -2), ("correccion de errores", -3)]


def es_pleno(d: dict) -> bool:
    """¿El anuncio es un pleno o acuerdo de gobierno municipal?"""
    t = strip_accents(d.get("title", "")).lower()
    org = strip_accents((d.get("metadata") or {}).get("organismo", "")).lower()
    if "pleno" in t or "junta de gobierno" in t:
        return True
    gobierno = ("presupuest", "ordenanza", "plan general", "cuenta general",
                "plan economico", "modificacion presupuestaria", "credito extraordinario",
                "suplemento de credito", "ordenacion urbana")
    return "ayuntamiento" in org and any(k in t for k in gobierno)


def relevancia(d: dict) -> int:
    t = strip_accents(d.get("title", "")).lower()
    s = 0
    for k, v in _JUGOSO:
        if k in t:
            s += v
    for k, v in _PENALIZA:
        if k in t:
            s += v
    return s


def resumen_tiempo(built: list[dict]) -> dict | None:
    ws = [(m["name"], m["weather"]) for m in built if m.get("weather")]
    if not ws:
        return None
    # Máximas y mínimas del DÍA, no la temperatura del momento del build: la
    # portada dice "hoy" y se lee muchas horas después de generarse.
    hot_name, hot_t = max(((name, w["hoy"]["max"]) for name, w in ws), key=lambda x: x[1])
    from collections import Counter
    desc = Counter(w["dias"][0]["desc"] for _, w in ws).most_common(1)[0][0]
    return {
        "tmin": min(w["hoy"]["min"] for _, w in ws), "tmax": hot_t,
        "hot_name": hot_name, "hot_t": hot_t, "desc": desc, "n": len(ws),
    }


def tiempo_ia(w: dict, hoy: date) -> None:
    """Reescribe w['articulo'] y los días siguientes con la IA (con caché) si hay
    clave. Si no, los deja como están."""
    if not w or not ia.disponible():
        return
    # "parte2": el texto ya no habla de la temperatura del momento, así que
    # tampoco entra en la clave (con ella, cada build del día lo repagaba).
    clave = (f"parte2|{w['municipio']}|{hoy.isoformat()}|{w['hoy']['max']}|{w['hoy']['min']}"
             f"|{w['dias'][0]['desc']}|{w['hoy']['prob_lluvia']}")
    guardado = cache.get("tiempo", clave)
    if guardado:
        w["articulo"] = guardado
    else:
        try:
            texto = ia.tiempo(w)
            cache.set("tiempo", clave, texto)
            w["articulo"] = texto
        except Exception as exc:  # noqa: BLE001
            print(f"  aviso: IA no disponible para el tiempo de {w['municipio']} ({exc})", file=sys.stderr)

    # Artículo por día (estilo Javimo) para los días futuros; el de hoy ya está en w['articulo'].
    dias_futuros = w["dias"][1:]
    if not dias_futuros or not ia.disponible():
        return
    clave_dias = f"{ia.PROMPT_VERSION_DIAS}|{w['municipio']}|" + "|".join(
        f"{d['fecha']}:{d['max']}:{d['min']}:{d['desc']}:{d['prob_lluvia']}" for d in dias_futuros
    )
    guardado_dias = cache.get("tiempo_dias", clave_dias)
    if guardado_dias:
        for d, g in zip(dias_futuros, guardado_dias):
            d["titular"], d["texto"] = g["titular"], g["texto"]
        return
    try:
        resultado = ia.tiempo_dias(w["municipio"], dias_futuros)
        cache.set("tiempo_dias", clave_dias, resultado)
        for d, r in zip(dias_futuros, resultado):
            d["titular"], d["texto"] = r["titular"], r["texto"]
    except Exception as exc:  # noqa: BLE001
        print(f"  aviso: IA no disponible para los días de {w['municipio']} ({exc})", file=sys.stderr)


# --------------------------------------------------------------- portada

def bloque_paro(paro: dict | None) -> str:
    """Paro registrado en la comarca, con su comparativa interanual.

    Se dice siempre "paro registrado" y no "tasa de paro" (son cosas distintas)
    y se advierte de cuántos pueblos no tienen cifra pública: en más de la mitad
    de la comarca hay menos de 5 parados y el SEPE los oculta por secreto
    estadístico. Sin esa advertencia, el total parecería el de toda la comarca."""
    if not paro:
        return ""
    v = paro.get("vs_hace_un_ano")
    comparativa = ""
    if v and v.get("porcentaje") is not None:
        verbo = "menos" if v["baja"] else "más"
        comparativa = (f", un {dec(abs(v['porcentaje']))}% {verbo} que hace un año "
                       f"en los {v['municipios_comparados']} pueblos comparables")
    return f"""<section class="tc-wrap">
  <div class="tc-card">
    <h3 style="margin-top:0;">El paro en la comarca</h3>
    <p class="tc-pieza-cuerpo"><strong>{miles(paro['total'])}</strong> personas apuntadas al paro en
    {paro['con_dato']} municipios de Tierra de Campos en {E(paro['mes_nombre'])} de {paro['anio']}{E(comparativa)}.</p>
    <p class="tc-item-meta">Paro registrado en las oficinas de empleo (no es la tasa de paro de la EPA).
    Otros {paro['ocultos']} pueblos de la comarca no aparecen: tienen menos de 5 personas apuntadas y el
    SEPE no publica la cifra exacta por secreto estadístico. Fuente:
    <a href="https://www.sepe.es/HomeSepe/que-es-el-sepe/estadisticas/datos-estadisticos/municipios.html"
    target="_blank" rel="noopener">SEPE</a>.</p>
  </div>
</section>"""


def hace(fecha_iso: str | None, hoy: date) -> str:
    """'hoy', 'ayer', 'hace 3 días' o '12 nov'. El sitio se regenera cada
    mañana, así que una fecha relativa al día del build es fiable."""
    try:
        f = date.fromisoformat((fecha_iso or "")[:10])
    except ValueError:
        return ""
    dias = (hoy - f).days
    if dias <= 0:
        return "hoy"
    if dias == 1:
        return "ayer"
    if dias < 7:
        return f"hace {dias} días"
    return f"{f.day} {MESES[f.month - 1][:3]}"


def _dias_desde(d: dict, hoy: date) -> int:
    try:
        return (hoy - date.fromisoformat((d.get("published_at") or "")[:10])).days
    except ValueError:
        return 9999


def pool_noticias(feed: list[dict], built: list[dict]) -> list[dict]:
    """Todo lo publicable de la comarca, de lo más nuevo a lo más viejo y sin
    repetidos: boletines, plenos, ayudas, webs municipales y las piezas propias
    del radar.

    Antes la portada ordenaba por `relevancia()` ANTES que por fecha, así que
    los anuncios con palabras "jugosas" (eólica, planta, solar) ganaban siempre
    y la portada enseñaba en noviembre lo mismo que en agosto. Y las piezas del
    radar —lo más fresco que publica el periódico, ~2 al día— ni entraban."""
    todo = list(feed)
    for m in built:
        todo.extend(m.get("_propias", []))
    todo.sort(key=lambda d: d.get("published_at") or "", reverse=True)
    vistos, out = set(), []
    for d in todo:
        # Un anuncio del BOCyL que afecta a varios pueblos llega una vez por
        # pueblo: se queda la primera aparición.
        t = redactar(d)["titular"].strip().lower()
        if t in vistos:
            continue
        vistos.add(t)
        out.append(d)
    return out


def elegir_portada(pool: list[dict], blog: list[dict], hoy: date) -> dict | None:
    """La pieza que abre el periódico. Una investigación de la última semana
    manda; si no la hay, la noticia con artículo propio más fuerte de los
    últimos tres días (los plenos pesan más: es lo que decide el pueblo)."""
    if blog:
        try:
            if (hoy - date.fromisoformat(blog[0]["fecha"])).days <= 6:
                return {"tipo": "investigacion", "a": blog[0]}
        except ValueError:
            pass
    con_cuerpo = [d for d in pool if redactar(d).get("cuerpo")]
    candidatas = [d for d in con_cuerpo if _dias_desde(d, hoy) <= 3]
    if not candidatas:
        # Semana floja: lo más reciente con artículo propio, no lo más "jugoso"
        # de las últimas semanas (el 31/12 abría una ayuda del día 24).
        candidatas = sorted(con_cuerpo, key=lambda d: d.get("published_at") or "", reverse=True)[:1] or pool[:1]
    if not candidatas:
        return None

    def peso(d: dict):
        extra = 3 if d.get("source_type") == "municipal_plenary" else 0
        return (relevancia(d) + extra, d.get("published_at") or "")
    return {"tipo": "noticia", "d": max(candidatas, key=peso)}


def datos_pueblos(built: list[dict], pool: list[dict], hoy: date) -> dict:
    """web/datos/pueblos.json: lo mínimo para el bloque "Tu pueblo" de la
    portada, que el navegador rellena con el pueblo que recuerda el lector.
    Las rutas van relativas a la raíz del sitio."""
    out = {}
    for m in built:
        w = m.get("weather") or {}
        ultimas = []
        for d in pool:
            if d.get("municipality_slug") != m["slug"]:
                continue
            href, _, _ = enlace_doc(d, 0)
            ultimas.append({"t": redactar(d)["titular"], "h": href, "f": hace(d.get("published_at"), hoy)})
            if len(ultimas) == 3:
                break
        out[m["slug"]] = {
            "n": m["name"],
            "t": (w.get("hoy") or {}).get("max"),
            "d": w["dias"][0]["desc"] if w.get("dias") else None,
            "u": ultimas,
        }
    return out


def datos_ultimas(pool: list[dict], n: int = 80) -> list[dict]:
    """web/datos/ultimas.json: las piezas más recientes de toda la comarca, con
    enlace absoluto. De aquí sale "La semana terracampina" (el correo de los
    viernes, scripts/semana_terracampina.py) y servirá para un buscador."""
    out = []
    for d in pool[:n]:
        r = redactar(d)
        href, target, _ = enlace_doc(d, 0)
        out.append({
            "titular": r["titular"],
            "entradilla": r.get("entradilla", ""),
            "pueblo": d.get("municipality_name", ""),
            "slug": d.get("municipality_slug", ""),
            "fecha": (d.get("published_at") or "")[:10],
            "fuente": fuente_label(d),
            "pleno": d.get("source_type") == "municipal_plenary",
            "propia": bool(r.get("cuerpo")),
            "url": href if target == "_blank" else url_publica(href),
        })
    return out


def _kicker(d: dict, hoy: date, *, con_pueblo: bool = True) -> str:
    partes = []
    if con_pueblo and d.get("municipality_name"):
        partes.append(E(d["municipality_name"]))
    partes.append(fuente_label(d))
    cuando = hace(d.get("published_at"), hoy)
    if cuando:
        partes.append(cuando)
    return " · ".join(partes)


def _bloque_portada(p: dict | None, hoy: date) -> str:
    if not p:
        return ""
    if p["tipo"] == "investigacion":
        a = p["a"]
        img = (f'<img class="tc-lead-img" src="assets/blog/{E(a["slug"])}.jpg" alt="" '
               f'fetchpriority="high">' if a.get("tiene_imagen") else "")
        return f"""<article class="tc-lead{' tc-lead--img' if img else ''}">
  <a class="tc-lead-link" href="blog/{E(a['slug'])}.html">
    {img}
    <div class="tc-lead-txt">
      <span class="tc-kicker tc-kicker--acento">Investigación · {E(hace(a.get('fecha'), hoy))}</span>
      <h2 class="tc-lead-titular">{E(a['titular'])}</h2>
      <p class="tc-lead-entradilla">{E(a['entradilla'])}</p>
      <span class="tc-lead-mas">Leer la investigación →</span>
    </div>
  </a>
</article>"""
    d = p["d"]
    r = redactar(d)
    href, target, more = enlace_doc(d, 0)
    rel = ' rel="noopener"' if target == "_blank" else ""
    return f"""<article class="tc-lead">
  <a class="tc-lead-link" href="{E(href)}" target="{target}"{rel}>
    <div class="tc-lead-txt">
      <span class="tc-kicker tc-kicker--acento">{_kicker(d, hoy)}</span>
      <h2 class="tc-lead-titular">{E(r['titular'])}</h2>
      <p class="tc-lead-entradilla">{E(r['entradilla'])}</p>
      <span class="tc-lead-mas">{E(more)}</span>
    </div>
  </a>
</article>"""


# Máximo de piezas de un mismo pueblo en "Lo último". Un pueblo con web
# municipal activa (Carrión) publicaba seis de las diez el mismo día y tapaba al
# resto de la comarca; el boletín de Telegram ya tuvo el mismo problema.
MAX_ULTIMO_POR_PUEBLO = 2


def _lista_ultimo(pool: list[dict], excluir: dict | None, hoy: date, n: int = 10) -> str:
    items = []
    por_pueblo: dict[str, int] = {}
    for d in pool:
        if excluir is not None and d is excluir:
            continue
        slug = d.get("municipality_slug") or ""
        if slug and por_pueblo.get(slug, 0) >= MAX_ULTIMO_POR_PUEBLO:
            continue
        por_pueblo[slug] = por_pueblo.get(slug, 0) + 1
        href, target, _ = enlace_doc(d, 0)
        rel = ' rel="noopener"' if target == "_blank" else ""
        items.append(f"""<li><a href="{E(href)}" target="{target}"{rel}>
      <span class="tc-kicker">{_kicker(d, hoy)}</span>
      <span class="tc-ultimo-titular">{E(redactar(d)['titular'])}</span>
    </a></li>""")
        if len(items) == n:
            break
    if not items:
        return '<p class="tc-pieza-cuerpo">Hoy no hay novedades en los boletines ni en la prensa de la comarca.</p>'
    return f'<ol class="tc-ultimo">{"".join(items)}</ol>'


def _tarjetas_investigacion(blog: list[dict], excluir_slug: str | None, hoy: date) -> str:
    tarjetas = []
    for a in blog:
        if a["slug"] == excluir_slug:
            continue
        if a.get("tiene_imagen"):
            cabeza = f'<img src="assets/blog/{E(a["slug"])}.jpg" alt="" loading="lazy">'
        else:
            # Piezas sin imagen a propósito (el homenaje a Mariano Haro: no se
            # generan retratos de IA de personas reales). Una cabecera de tinta
            # en vez de un hueco, para que la fila no quede coja.
            cabeza = '<span class="tc-inv-sinimg" aria-hidden="true">Tierra de Campos</span>'
        tarjetas.append(f"""<a class="tc-inv" href="blog/{E(a['slug'])}.html">
      {cabeza}
      <span class="tc-kicker">{E(hace(a.get('fecha'), hoy))}</span>
      <span class="tc-inv-titular">{E(a['titular'])}</span>
    </a>""")
        if len(tarjetas) == 3:
            break
    return "".join(tarjetas)


def _rejilla_pueblos(built: list[dict], pool: list[dict], hoy: date) -> str:
    """Todos los pueblos con ficha, con cuántas novedades llevan esta semana."""
    recientes: dict[str, int] = {}
    for d in pool:
        if _dias_desde(d, hoy) <= 7 and d.get("municipality_slug"):
            recientes[d["municipality_slug"]] = recientes.get(d["municipality_slug"], 0) + 1
    tarjetas = []
    for m in sorted(built, key=lambda m: strip_accents(m["name"]).lower()):
        n = recientes.get(m["slug"], 0)
        nuevas = f'<span class="tc-pueblo-nuevas">{n} {"nueva" if n == 1 else "nuevas"}</span>' if n else ""
        tarjetas.append(f"""<a class="tc-pueblo" href="municipio/{E(m['slug'])}.html">
      <span class="tc-pueblo-nombre">{E(m['name'])}</span>{nuevas}
    </a>""")
    return f'<div class="tc-pueblos-grid tc-pueblos-grid--compacta">{"".join(tarjetas)}</div>'


def _datos_comarca(built: list[dict], cots: list[dict] | None, paro: dict | None) -> str:
    """Los datos de la comarca en cifras: tiempo, cereal y paro."""
    fichas = []
    r = resumen_tiempo(built)
    if r:
        fichas.append(f"""<div class="tc-dato">
      <span class="tc-kicker">El tiempo hoy</span>
      <span class="tc-dato-cifra">{r['tmin']}°–{r['tmax']}°</span>
      <span class="tc-dato-txt">{E(r['desc'][:1].upper() + r['desc'][1:])} en la comarca. Lo más templado, {E(r['hot_name'])}.</span>
    </div>""")
    for c in (cots or []):
        if c["slug"] not in ("trigo", "cebada"):
            continue
        d = c["plazas"].get("Valladolid") or next(iter(c["plazas"].values()), None)
        if not d or not d["vigente"]:
            continue
        v = d["vs_anterior"]
        mov = ""
        if v and v["euros"]:
            mov = f'{"+" if v["sube"] else ""}{v["euros"]:.0f} € desde la sesión anterior'
        fichas.append(f"""<a class="tc-dato" href="campo.html">
      <span class="tc-kicker">{E(c['nombre'])} · lonja</span>
      <span class="tc-dato-cifra">{d['precio']:.0f} €/t</span>
      <span class="tc-dato-txt">{E(mov) or 'Sin cambios en la última sesión'}</span>
    </a>""")
    if paro:
        fichas.append(f"""<div class="tc-dato">
      <span class="tc-kicker">Paro registrado · {E(paro['mes_nombre'])}</span>
      <span class="tc-dato-cifra">{miles(paro['total'])}</span>
      <span class="tc-dato-txt">personas en {paro['con_dato']} pueblos con dato público (SEPE).</span>
    </div>""")
    if not fichas:
        return ""
    return f"""<section class="tc-wrap tc-seccion" id="datos">
  <h2 class="tc-block-title">La comarca en cifras</h2>
  <div class="tc-datos">{''.join(fichas)}</div>
</section>"""


# Script del bloque "Tu pueblo". Construye el DOM con textContent, nunca con
# innerHTML: los titulares vienen de la IA y de prensa ajena.
_JS_TU_PUEBLO = """<script>
(function () {
  var caja = document.getElementById("tc-tupueblo");
  if (!caja) return;
  var slug = null;
  try { slug = localStorage.getItem("tc-pueblo"); } catch (e) {}
  if (!slug) return;
  fetch("datos/pueblos.json").then(function (r) { return r.json(); }).then(function (datos) {
    var p = datos[slug];
    if (!p) return;
    function el(tag, cls, txt) {
      var e = document.createElement(tag);
      if (cls) e.className = cls;
      if (txt != null) e.textContent = txt;
      return e;
    }
    var cab = el("div", "tc-tupueblo-cab");
    cab.appendChild(el("span", "tc-kicker tc-kicker--acento", "Tu pueblo"));
    var h = el("h2", "tc-tupueblo-nombre");
    var a = el("a", null, p.n);
    a.href = "municipio/" + slug + ".html";
    h.appendChild(a);
    cab.appendChild(h);
    if (p.t != null) cab.appendChild(el("span", "tc-tupueblo-tiempo", "Hoy, hasta " + Math.round(p.t) + "° · " + (p.d || "")));
    var lista = el("ul", "tc-tupueblo-lista");
    (p.u || []).forEach(function (it) {
      var li = el("li");
      var l = el("a", null, null);
      l.href = it.h;
      if (/^https?:/.test(it.h)) { l.target = "_blank"; l.rel = "noopener"; }
      l.appendChild(el("span", "tc-kicker", it.f));
      l.appendChild(el("span", "tc-ultimo-titular", it.t));
      li.appendChild(l);
      lista.appendChild(li);
    });
    if (!p.u || !p.u.length) lista.appendChild(el("li", "tc-tupueblo-vacio", "Esta semana no hay novedades de " + p.n + " en boletines ni prensa."));
    var pie = el("p", "tc-tupueblo-pie");
    var todo = el("a", null, "Todo sobre " + p.n + " →");
    todo.href = "municipio/" + slug + ".html";
    var cambiar = el("button", "tc-tupueblo-cambiar", "Cambiar de pueblo");
    cambiar.type = "button";
    cambiar.addEventListener("click", function () {
      try { localStorage.removeItem("tc-pueblo"); } catch (e) {}
      location.reload();
    });
    pie.appendChild(todo);
    pie.appendChild(cambiar);
    caja.textContent = "";
    caja.classList.add("tc-tupueblo--lleno");
    caja.appendChild(cab);
    caja.appendChild(lista);
    caja.appendChild(pie);
  }).catch(function () {});
})();
</script>"""


def volcar_portada(built, pool, hoy, avisos, cots, paro) -> None:
    """Si TC_VOLCADO_PORTADA trae una ruta, guarda ahí todo lo que necesita
    render_home, con los textos de la IA ya resueltos dentro de cada pieza.
    Así scripts/previsualizar_portada.py rehace la portada en local en un
    segundo, sin scrapers ni IA ni un build de 30 minutos. Solo lo activan los
    builds de prueba en ramas (build-diario.yml)."""
    import copy
    import os
    import pickle
    ruta = (os.getenv("TC_VOLCADO_PORTADA") or "").strip()
    if not ruta:
        return
    def resuelto(d: dict) -> dict:
        d = copy.copy(d)
        d["redaccion"] = redactar(d)
        return d
    # Las piezas se resuelven una vez y se comparten entre `pool` y `built`
    # por identidad, que es como las compara la portada.
    por_id = {id(d): resuelto(d) for d in pool}
    built_v = []
    for m in built:
        m2 = dict(m)
        for k in ("_propias", "_plenos", "_ayudas", "_bocyl", "_municipal"):
            if k in m2:
                m2[k] = [por_id.get(id(d)) or resuelto(d) for d in m2[k]]
        built_v.append(m2)
    volcado = {"built": built_v, "pool": [por_id[id(d)] for d in pool], "hoy": hoy,
               "avisos": avisos, "cots": cots, "paro": paro,
               "blog": cargar_blog_articulos(), "comentarios": cargar_comentarios_aprobados()}
    Path(ruta).parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "wb") as f:
        pickle.dump(volcado, f)
    print(f"  volcado de la portada en {ruta}")


def render_home(built: list[dict], pool: list[dict], hoy: date,
                avisos: list[dict] | None = None, cots: list[dict] | None = None,
                paro: dict | None = None) -> str:
    """Portada (restyling 2026-11): una pieza que abre, "lo último" de toda la
    comarca por fecha, el pueblo del lector primero, investigaciones, todos los
    pueblos con sus novedades de la semana y la comarca en cifras."""
    blog_articulos = cargar_blog_articulos()
    portada = elegir_portada(pool, blog_articulos, hoy)
    excluir_doc = portada["d"] if portada and portada["tipo"] == "noticia" else None
    excluir_blog = portada["a"]["slug"] if portada and portada["tipo"] == "investigacion" else None

    r = resumen_tiempo(built)
    tiempo_corto = (f"{E(r['desc'][:1].upper() + r['desc'][1:])}, de {r['tmin']}° a {r['tmax']}° en la comarca"
                    if r else "")

    tarjetas_blog = _tarjetas_investigacion(blog_articulos, excluir_blog, hoy)
    blog_html = f"""<section class="tc-wrap tc-seccion" id="blog">
  <h2 class="tc-block-title">Investigaciones</h2>
  <div class="tc-inv-fila">{tarjetas_blog}</div>
</section>""" if tarjetas_blog else ""

    huerta = huerta_del_mes(hoy)
    nombre_por_slug = {m["slug"]: m["name"] for m in built}
    eventos = eventos_comarca(nombre_por_slug, hoy, n=6)
    agenda_html = "".join(
        f'<li><strong>{E(e["cuando"])}</strong> · {E(e["nombre"])} <span class="tc-agenda-pueblo">{E(e["pueblo"])}</span></li>'
        for e in eventos) or "<li>Sin fiestas próximas registradas.</li>"

    comentarios = cargar_comentarios_aprobados()
    comentarios_html = ""
    if comentarios:
        items_comentarios = "".join(f'''<li class="tc-comentario">
      <span class="tc-comentario-autor">{E(c.get("autor") or "Alguien de la comarca")}</span>
      <p class="tc-comentario-texto">{E(c["texto"])}</p>
      <span class="tc-item-meta">{E((c.get("recibido_en") or "")[:10])}</span>
    </li>''' for c in comentarios)
        comentarios_html = f"""<section class="tc-wrap tc-seccion">
  <h2 class="tc-block-title">Se comenta en el canal</h2>
  <ul class="tc-comentarios-lista">{items_comentarios}</ul>
  <p class="tc-item-meta">Mensajes del grupo de Telegram de El Terracampino, filtrados automáticamente
  por IA antes de aparecer aquí — <a href="https://t.me/elterracampino" target="_blank" rel="noopener">únete a la conversación</a>.</p>
</section>"""

    alm = almanaque_del_dia(hoy)
    body = f"""<section class="tc-edicion"><div class="tc-wrap tc-edicion-inner">
  <h1 class="tc-sr">El Terracampino, el periódico de los pueblos de Tierra de Campos</h1>
  <p class="tc-edicion-fecha">{fecha_larga(hoy)}</p>
  <p class="tc-almanaque">«{E(alm['refran'])}» <span class="tc-almanaque-sep">·</span> {E(alm['santo'])} <span class="tc-almanaque-sep">·</span> {alm['luna']['emoji']} {E(alm['luna']['fase'])}</p>
  {f'<p class="tc-edicion-tiempo">{tiempo_corto}</p>' if tiempo_corto else ''}
</div></section>

{banda_avisos(avisos or [])}

<section class="tc-wrap tc-portada">
  <div class="tc-portada-principal">
    {_bloque_portada(portada, hoy)}
    <div class="tc-tupueblo" id="tc-tupueblo">
      <span class="tc-kicker tc-kicker--acento">Tu pueblo</span>
      <p class="tc-tupueblo-invita">Elige tu pueblo y te lo pondremos el primero cada vez que vuelvas.</p>
      {selector(built, 0)}
    </div>
  </div>
  <aside class="tc-portada-ultimo" id="ultimo">
    <h2 class="tc-block-title">Lo último en los pueblos</h2>
    {_lista_ultimo(pool, excluir_doc, hoy)}
  </aside>
</section>

{blog_html}

<section class="tc-wrap tc-seccion" id="pueblos">
  <h2 class="tc-block-title">Los pueblos</h2>
  {_rejilla_pueblos(built, pool, hoy)}
</section>

{_datos_comarca(built, cots, paro)}

<section class="tc-wrap tc-seccion tc-comun">
  <div class="tc-comun-huerta">
    <h2 class="tc-block-title">Campo y huerta · {E(huerta['mes'])}</h2>
    <p class="tc-pieza-cuerpo">{E(huerta['texto'])}</p>
    <p class="tc-item-meta">Común para toda la comarca. Orientación general, no sustituye asesoramiento técnico.</p>
  </div>
  <div class="tc-comun-agenda">
    <h2 class="tc-block-title">Agenda de fiestas</h2>
    <ul class="tc-links-list tc-agenda">{agenda_html}</ul>
  </div>
</section>

{comentarios_html}

<div class="tc-wrap">{bloque_acompanar(0)}</div>

<section class="tc-channel"><div class="tc-wrap tc-channel-inner">
  <div><h2>Lo de tu pueblo, en el móvil</h2>
  <p>El tiempo, las noticias, la agenda de fiestas y alguna historia de aquí, en nuestro canal de Telegram. Solo cuando hay algo que contar. Y si eres tú quien tiene algo que contarnos, escríbenos por WhatsApp.</p></div>
  <div class="tc-channel-btns"><a class="tc-button" href="https://t.me/elterracampino" target="_blank" rel="noopener">Unirme al canal</a> <a class="tc-button tc-button--ghost" href="https://wa.me/34695645395" target="_blank" rel="noopener">Escribirnos</a></div>
</div></section>

<section class="tc-newsletter"><div class="tc-wrap tc-newsletter-inner">
  <div><h2>La semana terracampina</h2><p>Un correo, una vez por semana. Lo que pasa cerca, contado claro.</p></div>
  <form class="tc-form"><input class="tc-input" type="email" placeholder="tu@correo.es" aria-label="Correo" required><input type="text" name="web" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px;" aria-hidden="true"><button class="tc-button" type="submit">Suscribirme</button></form>
</div></section>
{_JS_TU_PUEBLO}"""
    return shell("El Terracampino — el tiempo y las noticias de tu pueblo",
                 body, depth=0, ruta="",
                 desc="El tiempo y las noticias de cada pueblo de Tierra de Campos, en limpio.")


# --------------------------------------------------------------- municipio

def patrocinador_de(slug: str, hoy: date | None = None) -> dict | None:
    """Anunciante que patrocina un pueblo (data/anunciantes.json, "patrocinios"),
    solo si está activo y dentro de su vigencia. None si no hay: el hueco no se
    ve hasta que se cierra el primer patrocinio (ver docs/mercado.md)."""
    ruta = ROOT / "data" / "anunciantes.json"
    if not ruta.exists():
        return None
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    quien = (datos.get("patrocinios") or {}).get(slug)
    if not quien:
        return None
    hoy_iso = (hoy or date.today()).isoformat()
    for a in datos.get("anunciantes", []):
        if a.get("slug") != quien or not a.get("activo"):
            continue
        if a.get("desde") and a["desde"] > hoy_iso:
            return None
        if a.get("hasta") and a["hasta"] < hoy_iso:
            return None
        return a
    return None


def bloque_patrocinio(m: dict) -> str:
    """'El tiempo de X, con la colaboración de Y'. Siempre marcado como
    publicidad (regla de docs/publicidad.md: nunca disfrazado de contenido)."""
    a = patrocinador_de(m["slug"])
    if not a:
        return ""
    nombre = E(a["nombre"])
    enlace = (f'<a href="{E(a["url"])}" target="_blank" rel="noopener sponsored">{nombre}</a>'
              if a.get("url") else nombre)
    return (f'<p class="tc-patrocinio"><span class="tc-patrocinio-etq">Publicidad</span> '
            f'El tiempo de {E(m["name"])}, con la colaboración de {enlace}.</p>')


def weather_block(m: dict) -> str:
    w = m.get("weather")
    if not w:
        # NUNCA devolver "" aquí. Si Open-Meteo falla para un pueblo, la sección
        # entera desaparecía sin decir nada y la ficha empezaba por la caja de
        # Telegram — justo lo que promete el titular de la portada ("el tiempo de
        # tu pueblo") evaporado en silencio. Mejor decir que ahora no se puede.
        return f"""<section class="tc-wrap tc-weather">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">A ras de tierra — El tiempo hoy en {E(m['name'])}</span>
  <p class="tc-pieza-cuerpo">Ahora mismo no podemos darte el tiempo de {E(m['name'])}: el servicio
  meteorológico no responde. Vuelve a probar en un rato — se actualiza solo varias veces al día.</p>
</section>"""
    dias = "".join(f"""<article class="tc-day">
      <span class="tc-day-name">{E(d['dia'].capitalize())}</span>
      <h4 class="tc-day-titular">{E(d['titular'])}</h4>
      <p class="tc-day-texto">{E(d['texto'])}</p>
      <span class="tc-day-temp tc-data">{d['max']}° <span class="tc-day-min">{d['min']}°</span></span>
    </article>""" for d in w["dias"][1:])
    lat, lon = m.get("lat"), m.get("lon")
    # El número grande y la descripción de "ahora mismo" quedaban fijados a la
    # hora del último build (una vez al día) y mal etiquetados como en vivo —
    # un vecino que entraba por la tarde veía la temperatura de la mañana. Si
    # hay coordenadas, un script los refresca de verdad al cargar la página,
    # pidiendo el dato actual a Open-Meteo (misma fuente, sin clave, sin
    # servidor propio). El artículo y los próximos días siguen siendo el
    # texto redactado en el build: eso sí tiene sentido que sea del día, no
    # al segundo.
    vivo_html = "" if not (lat and lon) else f"""<script>
(function() {{
  var WMO = {{0:"despejado",1:"casi despejado",2:"nubes y claros",3:"nublado",45:"niebla",48:"niebla helada",
    51:"llovizna débil",53:"llovizna",55:"llovizna intensa",61:"lluvia débil",63:"lluvia",65:"lluvia fuerte",
    66:"lluvia helada",67:"lluvia helada fuerte",71:"nieve débil",73:"nieve",75:"nieve intensa",77:"aguanieve",
    80:"chubascos",81:"chubascos",82:"chubascos fuertes",85:"chubascos de nieve",86:"chubascos de nieve",
    95:"tormenta",96:"tormenta con granizo",99:"tormenta fuerte con granizo"}};
  fetch("https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,weather_code&timezone=Europe%2FMadrid")
    .then(function(r) {{ return r.ok ? r.json() : null; }})
    .then(function(d) {{
      if (!d || !d.current) return;
      var big = document.getElementById("tc-weather-big-live");
      var desc = document.getElementById("tc-weather-desc-live");
      var sello = document.getElementById("tc-weather-sello-live");
      if (big) big.textContent = Math.round(d.current.temperature_2m) + "°";
      if (desc) desc.textContent = WMO[d.current.weather_code] || "tiempo variable";
      if (sello) sello.textContent = "En vivo · Open-Meteo";
    }})
    .catch(function() {{ /* si falla, se queda el dato del build — mejor eso que nada */ }});
}})();
</script>"""
    return f"""<div class="tc-weather-hero">
    <div class="tc-weather-now">
      <span class="tc-weather-big tc-data" id="tc-weather-big-live">{w['ahora']['temp']}°</span>
      <span class="tc-weather-desc" id="tc-weather-desc-live">{E(w['ahora']['desc'])}</span>
      <span class="tc-sello tc-sello--auto" id="tc-weather-sello-live">Automático · Open-Meteo</span>
    </div>
    {vivo_html}
    <p class="tc-weather-article">{E(w['articulo'])}</p>
    <span class="tc-section-label" style="color:var(--tc-azul-bop);">Los próximos días</span>
    <div class="tc-days">{dias}</div>
  </div>"""


def render_municipio(m: dict, anuncios: list[dict], hoy: date,
                     avisos: list[dict] | None = None) -> str:
    meta = [f"Provincia de {E(m['province'])}"]
    if str(m.get("population", "")).isdigit():
        meta.append(f"{miles(m['population'])} habitantes")
    meta.append(f"Actualizado: {hoy.day}/{hoy.month:02d}/{hoy.year}")
    meta_html = "".join(f"<span>{s}</span>" for s in meta if s)

    noticias = anuncios + m.get("_bocyl", []) + m.get("_municipal", []) + m.get("_plenos", [])
    noticias.sort(key=lambda d: (relevancia(d), d.get("published_at") or ""), reverse=True)
    # Descartar titulares repetidos (p. ej. una resolución y su corrección de errores)
    _vistos, _dedup = set(), []
    for d in noticias:
        tit = redactar(d)["titular"]
        if tit not in _vistos:
            _vistos.add(tit)
            _dedup.append(d)
    noticias = _dedup
    plenos = [d for d in noticias if es_pleno(d)]
    otros = [d for d in noticias if not es_pleno(d)]
    ayto = ""
    if plenos:
        rows = "".join(doc_row(d, show_muni=False, depth=1) for d in plenos)
        ayto += f"""<h2 class="tc-block-title">Plenos y acuerdos municipales</h2>
      <div class="tc-news-grid">{rows}</div>"""
    if otros:
        rows = "".join(doc_row(d, show_muni=False, depth=1) for d in otros)
        ayto += f"""<h2 class="tc-block-title">Otros anuncios oficiales</h2>
      <div class="tc-news-grid">{rows}</div>"""
    if not noticias:
        ayto = """<div class="tc-source-box"><span class="tc-section-label">Ayuntamiento en limpio</span>
      <p style="margin:6px 0 0;">Sin anuncios ni plenos nuevos verificados en los últimos días.</p></div>"""

    # Piezas propias desarrolladas desde el radar (scripts/desarrollar_pista.py):
    # bloque aparte porque no son anuncios oficiales, son noticias del pueblo
    # contadas por nosotros. Solo aquí: no van a la portada.
    propias = m.get("_propias", [])
    propias_html = ""
    if propias:
        propias.sort(key=lambda d: d.get("published_at") or "", reverse=True)
        rows = "".join(doc_row(d, show_muni=False, depth=1) for d in propias)
        propias_html = f"""<h2 class="tc-block-title">Lo que pasa en {E(m['name'])}</h2>
      <div class="tc-news-grid">{rows}</div>"""

    # Ayudas y subvenciones reales (BDNS): propias del ayuntamiento, ver scrapers/bdns.py
    ayudas = m.get("_ayudas", [])
    ayudas_html = ""
    if ayudas:
        rows = "".join(doc_row(d, show_muni=False, depth=1) for d in ayudas)
        ayudas_html = f"""<h2 class="tc-block-title">Ayudas y subvenciones</h2>
      <div class="tc-news-grid">{rows}</div>"""

    links = MUNI_LINKS.get(m["slug"], {})
    links_html = "".join(f'<li><a href="{E(u)}" target="_blank" rel="noopener">{E(k)}</a></li>' for k, u in links.items())
    if not links_html:
        links_html = "<li>Enlaces oficiales pendientes de verificar</li>"

    # Agenda: fiestas verificadas del pueblo (fichas municipales / estudio)
    fiestas = proximas_fiestas(m["slug"], hoy)
    if fiestas:
        agenda_html = "".join(f'<li><strong>{E(f["cuando"])}</strong> — {E(f["nombre"])}</li>' for f in fiestas)
    else:
        agenda_html = '<li>Sin fiestas registradas todavía. ¿Falta alguna? Escríbenos.</li>'

    # Sobre el pueblo: contexto evergreen verificado + deporte local
    info = PUEBLOS_INFO.get(m["slug"])
    if info:
        marcador = m.get("_marcador")
        if marcador:
            partes = [f'<strong>Deporte local:</strong> {E(marcador["club"])} ({E(marcador["competicion"])}).']
            if marcador["ultimo"]:
                partes.append(E(marcador["ultimo"]["texto"]))
            if marcador["proximo"]:
                partes.append(E(marcador["proximo"]["texto"]))
            if not marcador["ultimo"] and not marcador["proximo"]:
                partes.append("Sin partidos publicados por ahora (temporada sin empezar).")
            deporte = f'<p style="margin:8px 0 0; font-size:.88rem;">{" ".join(partes)}</p>'
        elif info.get("club"):
            deporte = (f'<p style="margin:8px 0 0; font-size:.88rem;"><strong>Deporte local:</strong> {E(info["club"])}. '
                       f'Resultados y clasificación, próximamente.</p>')
        else:
            deporte = '<p style="margin:8px 0 0; font-size:.82rem; color:rgba(37,31,26,.6);">Sin club de referencia identificado todavía.</p>'
        sobre_html = f"""<div class="tc-side-block tc-sobre"><h3>Sobre {E(m['name'])}</h3>
      <p style="font-size:.9rem;">{E(info['sobre'])}</p>{deporte}</div>"""
    else:
        sobre_html = ""

    # Leyendas e historias populares: solo si está documentada (ver contenido.py LEYENDAS)
    leyenda = leyenda_de(m["slug"])
    if leyenda:
        leyenda_html = f"""<div class="tc-side-block tc-leyenda"><h3>Leyendas e historias populares</h3>
      <p class="tc-leyenda-titulo">{E(leyenda['titulo'])}</p>
      <p style="font-size:.9rem;">{E(leyenda['texto'])}</p>
      <p class="tc-item-meta">Fuente: {E(leyenda['fuente'])}</p></div>"""
    else:
        leyenda_html = ""

    # Directorio de servicios: investigado a mano (data/directorio_servicios.json),
    # agrupado por categoría. Solo aparece si hay datos para este pueblo — nunca
    # una sección vacía con "todavía no hay nada" (a diferencia del tablón, que sí
    # se explica como vacío porque son anuncios que envía la gente).
    directorio = m.get("_directorio", [])
    if directorio:
        por_categoria: dict[str, list[dict]] = {}
        for neg in directorio:
            por_categoria.setdefault(neg.get("categoria", "otros"), []).append(neg)
        bloques = []
        for cat_slug, etiqueta in CATEGORIAS_DIRECTORIO.items():
            negocios = por_categoria.get(cat_slug)
            if not negocios:
                continue
            items = "".join(
                f'<li><strong>{E(neg["nombre"])}</strong>'
                + (f' — <a href="tel:+34{re.sub(r"[^0-9]", "", neg["telefono"])}">{E(neg["telefono"])}</a>'
                   if neg.get("telefono") else "")
                + (f' · {E(neg["direccion"])}' if neg.get("direccion") else "")
                + "</li>"
                for neg in negocios
            )
            bloques.append(f'<h4 style="margin:14px 0 4px;">{E(etiqueta)}</h4><ul class="tc-links-list">{items}</ul>')
        verif = _mes_anio_verificacion()
        sello = f"Datos verificados por última vez en {verif}" if verif else "Datos de fuentes públicas"
        directorio_html = f"""<div class="tc-card"><h3>Servicios y profesionales de {E(m['name'])}</h3>
      {''.join(bloques)}
      <p class="tc-item-meta" style="margin-top:10px;">{E(sello)} (Páginas Amarillas, web del
      ayuntamiento, fichas de negocio) — pueden quedar desactualizados. ¿Ves un error, un negocio cerrado
      o falta el tuyo? <a href="https://wa.me/34695645395" target="_blank" rel="noopener">Dínoslo por WhatsApp</a>.</p></div>"""
    else:
        directorio_html = ""

    # Negocios y tablón: sección honesta. NO se inventan anuncios; los envían vecinos/comercios.
    wa_anuncio = "https://wa.me/34695645395?text=" + quote(
        f"Hola, quiero publicar un anuncio en el tablón de {m['name']}: ")
    tablon_html = f"""<div class="tc-card"><h3>Negocios de aquí · Tablón</h3>
      <p class="tc-pieza-cuerpo">Traspasos, alquiler de locales y de viviendas, aperturas y comercios de {E(m['name'])}. Todavía no hay anuncios publicados.</p>
      <p style="margin:10px 0 6px;"><a class="tc-button" href="{wa_anuncio}" target="_blank" rel="noopener">Publicar un anuncio</a></p>
      <p class="tc-item-meta">Nos lo mandas por WhatsApp y se publica tras revisarlo. No se inventan anuncios.</p></div>"""

    # Esquelas del pueblo (sitegen/almacen_esquelas.py): revisadas a mano, nunca
    # automáticas. Recientes destacadas + archivo "In memoriam".
    esquelas_html = bloque_esquelas_municipio(m.get("_esquelas", []), hoy)

    # Archivo fotográfico: fotos antiguas que aportan los vecinos, revisadas.
    archivo_html = bloque_archivo_municipio(m.get("_archivo", []))

    # Fotos de vecinos, estilo "Destino Tierra de Campos" pero con marco de marca
    # propio: llegan por Telegram, pasan por revisión, se procesan (sitegen/fotos.py)
    # y solo entonces aparecen aquí. Nunca automático.
    fotos = m.get("_fotos", [])
    if fotos:
        tarjetas = "".join(f'''<figure class="tc-foto">
      <img src="../assets/fotos/{E(f['archivo'])}" alt="{E(f['pie'])}" loading="lazy">
      <figcaption>{E(f['pie'])}</figcaption>
    </figure>''' for f in fotos)
        galeria_html = f"""<h2 class="tc-block-title">Fotos de {E(m['name'])}</h2>
    <div class="tc-foto-grid">{tarjetas}</div>"""
    else:
        galeria_html = f"""<div class="tc-card"><h3>Fotos de {E(m['name'])}</h3>
      <p class="tc-pieza-cuerpo">Todavía no hay fotos publicadas de {E(m['name'])}.</p>
      <p style="margin:10px 0 6px;"><a class="tc-button" href="https://t.me/Elterracampinobot" target="_blank" rel="noopener">Manda la primera foto</a></p>
      <p class="tc-item-meta">Se mandan por Telegram, a nuestro buzón de fotos, y se publican tras revisión.</p></div>"""

    w = m.get("weather")
    # Sin temperatura: la de "ahora" la pone en vivo la tarjeta de debajo, y las
    # dos juntas se contradecían en cuanto pasaba un rato desde el build.
    tiempo_titular = f"El tiempo hoy en {E(m['name'])}" if w else f"{E(m['name'])}"

    # Foto de cabecera con licencia libre (scripts/buscar_fotos_libres.py):
    # solo relleno mientras no hay fotos de vecinos propias más abajo. La
    # atribución de autor y licencia es obligatoria (CC-BY/CC-BY-SA), nunca
    # se omite.
    foto_libre = m.get("_foto_libre")
    foto_libre_html = ""
    if foto_libre:
        credito_url = foto_libre.get("licencia_url") or foto_libre["pagina_commons"]
        foto_libre_html = f"""<div class="tc-muni-hero-foto">
    <img src="../assets/fotos-libres/{E(foto_libre['archivo'])}" alt="{E(m['name'])}" loading="lazy">
    <p class="tc-muni-hero-credito">Foto: <a href="{E(foto_libre['pagina_commons'])}" target="_blank" rel="noopener">{E(foto_libre['autor'])}</a>,
      <a href="{E(credito_url)}" target="_blank" rel="noopener">{E(foto_libre['licencia'])}</a>, vía Wikimedia Commons</p>
  </div>"""

    body = f"""<section class="tc-muni-hero"><div class="tc-wrap">
  <span class="tc-section-label">Tu pueblo</span>
  <h1>{E(m['name'])}</h1>
  <div class="tc-muni-meta">{meta_html}</div>
  {foto_libre_html}
</div></section>

{banda_avisos(avisos or [], provincia=m.get("province"))}

<div class="tc-wrap tc-muni-grid">
  <main class="tc-muni-main">
    <h2 class="tc-block-title">A ras de tierra — {tiempo_titular}</h2>
    {weather_block(m)}
    {bloque_patrocinio(m)}
    <div class="tc-channel tc-channel--inline"><div class="tc-channel-inner">
      <div><h3 style="margin:0 0 4px;">Recibe las noticias de la comarca por Telegram</h3>
      <p style="margin:0; font-size:.9rem;">El tiempo y lo que pasa en los pueblos de Tierra de Campos —{E(m['name'])} incluido—: plenos, ayudas, agenda y alguna historia de aquí. Solo cuando hay algo que contar.</p>
      <p style="margin:6px 0 0; font-size:.85rem; color:var(--tc-texto-secundario);">Telegram es una aplicación gratuita, parecida a WhatsApp. Si no la tienes, al pulsar te pedirá instalarla.</p></div>
      <div class="tc-channel-btns"><a class="tc-button" href="https://t.me/elterracampino" target="_blank" rel="noopener">Unirme al canal</a> <a class="tc-button tc-button--ghost" href="https://wa.me/34695645395" target="_blank" rel="noopener">Escribirnos por WhatsApp</a></div>
    </div></div>
    {propias_html}
    {ayto}
    {ayudas_html}
    {esquelas_html}
    {bloque_acompanar(1)}
    {galeria_html}
    {archivo_html}
    {directorio_html}
    {tablon_html}
  </main>
  <aside class="tc-muni-side">
    {sobre_html}
    {leyenda_html}
    <div class="tc-side-block"><h3>Enlaces oficiales</h3><ul class="tc-links-list">{links_html}</ul></div>
    <div class="tc-side-block"><h3>Agenda — fiestas y ferias</h3><ul class="tc-links-list tc-agenda">{agenda_html}</ul></div>
  </aside>
</div>
<script>
// La portada pone primero el último pueblo que el lector ha abierto (bloque
// "Tu pueblo", ver render_home). Sin cookies ni servidor: queda en su navegador.
try {{ localStorage.setItem("tc-pueblo", {json.dumps(m["slug"])}); }} catch (e) {{}}
</script>"""
    desc = w["articulo"][:150] if w else f"Noticias y tiempo de {m['name']}, Tierra de Campos."
    ruta = f"municipio/{m['slug']}.html"
    return shell(f"{m['name']} — El Terracampino", body, depth=1, desc=desc,
                 ruta=ruta, datos=ld_municipio(m, ruta))


def ld_municipio(m: dict, ruta: str) -> list[dict]:
    """La ficha es la página DE un pueblo: WebPage sobre un Place. Solo lo que
    trae data/municipios_tierra_de_campos.csv (nombre, provincia, comarca) y las
    coordenadas con las que ya se pide el tiempo; sin ellas no se pone `geo`."""
    url = url_publica(ruta)
    dentro = []
    if m.get("comarca"):
        dentro.append({"@type": "Place", "name": m["comarca"]})
    if m.get("province"):
        dentro.append({"@type": "AdministrativeArea", "name": f"Provincia de {m['province']}"})
    lugar = {"@type": "Place", "@id": f"{url}#lugar", "name": m["name"]}
    if dentro:
        lugar["containedInPlace"] = dentro
    try:
        lugar["geo"] = {"@type": "GeoCoordinates",
                        "latitude": float(m["lat"]), "longitude": float(m["lon"])}
    except (KeyError, TypeError, ValueError):
        pass
    return [
        {"@type": "WebPage", "@id": url, "url": url, "name": f"{m['name']} — {NOMBRE_MEDIO}",
         "inLanguage": "es-ES", "isPartOf": {"@id": ID_WEB}, "about": {"@id": lugar["@id"]}},
        lugar,
        ld_migas(("Portada", ""), (m["name"], ruta)),
    ]


def render_sitemap(paginas: list[tuple[str, str]]) -> str:
    """sitemap.xml estándar: (ruta relativa a web/, fecha ISO de última
    modificación) para cada página real del sitio — portada, fichas de
    municipio, noticias propias e investigaciones. Los anuncios oficiales
    (plenos/BOCyL/BDNS) no tienen página propia, viven dentro de la ficha de
    su municipio, así que no generan entrada aparte."""
    urls = "".join(f"""  <url>
    <loc>{E(url_publica(ruta))}</loc>
    <lastmod>{E(lastmod)}</lastmod>
  </url>
""" for ruta, lastmod in paginas)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
{urls}</urlset>
"""


def render_robots_txt() -> str:
    # /admin es el panel interno (CRM) y /api las funciones: nada que indexar.
    return f"User-agent: *\nAllow: /\nDisallow: /admin\nDisallow: /api/\n\nSitemap: {SITIO_BASE}/sitemap.xml\n"


GUIA_HUERTA_MESES = [
    ("Enero", "enero", (
        "Es el mes de tocar poco la tierra y planear mucho. La meseta está helada casi a diario y "
        "sacar plantas fuera ahora es tirarlas. Lo que sí se puede: preparar semillero protegido "
        "(alféizar, invernadero casero, un plástico bien puesto) para guisante y haba, revisar y "
        "afilar herramientas, y si hay frutales, aprovechar que están en reposo para podarlos."
    )),
    ("Febrero", "febrero", (
        "Arranca el semillero de tomate, pimiento y berenjena, siempre protegido — aquí no salen al "
        "aire libre hasta bien entrado mayo, así que cuanto antes empiecen dentro, más planta tendrán "
        "cuando llegue su momento. Al aire libre, si el suelo no está encharcado ni helado, ya se "
        "puede sembrar guisante, haba y espinaca, y plantar ajo si no se hizo en otoño."
    )),
    ("Marzo", "marzo", (
        "El suelo empieza a trabajarse mejor, pero las heladas tardías de la meseta no se van todavía "
        "— alguna nevada de marzo no es rara. Se puede sembrar directo zanahoria, remolacha, rábano, "
        "lechuga y acelga en los días buenos. El semillero de tomate y pimiento sigue dentro; aporcar "
        "las habas que ya estén altas."
    )),
    ("Abril", "abril", (
        "Mes de trasplantar lechuga, acelga y cebolla al terreno definitivo, y de sembrar calabacín y "
        "calabaza en semillero. Ojo con las heladas tardías: en años fríos llegan hasta entrado mayo "
        "en esta comarca, así que conviene tener algo con lo que tapar los semilleros por la noche si "
        "se anuncia frío."
    )),
    ("Mayo", "mayo", (
        "El mes clave: cuando ya no hay riesgo real de helada (el dicho de aquí es claro — hasta San "
        "Isidro, 15 de mayo, no te quites el sayo, y en años fríos ni eso), se trasplanta fuera todo "
        "lo que estaba protegido: tomate, pimiento, berenjena, calabacín. Se siembra directo judía "
        "verde, maíz y pepino, y se aporca la patata."
    )),
    ("Junio", "junio", (
        "Con el calor ya instalado, el riego pasa a ser la tarea central — mejor temprano por la "
        "mañana o al atardecer, nunca a pleno sol de mediodía. Se entutoran los tomates para que no se "
        "vengan abajo con el peso, se acolcha el suelo (paja, hierba seca) para que no se seque tan "
        "rápido, y se puede sembrar otra tanda de judía verde escalonada."
    )),
    ("Julio", "julio", (
        "Empieza la recolección fuerte: ajo (se arranca y se pone a secar a la sombra), cebolla "
        "temprana, calabacín, judía verde y los primeros tomates. Es el mes más exigente de riego del "
        "verano castellano — vigilar que el agua llegue de verdad a la raíz, no solo a la superficie. "
        "Buen momento para sembrar en semillero, a resguardo del sol, la lechuga y acelga de otoño."
    )),
    ("Agosto", "agosto", (
        "Recolección plena de tomate, pimiento, pepino, calabacín y judía. Es el mes más seco del año "
        "en la comarca, así que el riego no da tregua. Se empieza a preparar el otoño: trasplantar "
        "puerro y col, y seguir con la lechuga de otoño en semillero a la sombra hasta que baje un "
        "poco el calor."
    )),
    ("Septiembre", "septiembre", (
        "El calor afloja y es un buen momento para trasplantar al terreno lo que se sembró en agosto "
        "(puerro, coles, lechuga de otoño). Se recolecta lo último del verano — tomate, pimiento, "
        "calabaza — antes de que las noches empiecen a refrescar de verdad."
    )),
    ("Octubre", "octubre", (
        "Con las primeras heladas ya posibles en la comarca, toca recoger lo que quede de verano "
        "(calabaza, últimos pimientos) y dejar el terreno preparado para el invierno: limpiar restos "
        "de cosecha y abonar con compost o estiércol bien hecho. Es la época clásica para plantar ajo "
        "de cara a la cosecha del verano que viene."
    )),
    ("Noviembre", "noviembre", (
        "La huerta entra en calma. Poco que sembrar al aire libre con el frío ya asentado — mejor "
        "dejar el terreno descansar con una cubierta (paja, restos vegetales) que lo proteja de la "
        "erosión y el frío directo. Momento de revisar y guardar bien las herramientas."
    )),
    ("Diciembre", "diciembre", (
        "Mes de descanso para la tierra. Si hay frutales, se podan ahora que están parados. Es también "
        "buen momento para planificar el año que viene: qué fue bien, qué no, y dejar listo el rincón "
        "donde en enero arrancará el semillero de guisante y haba."
    )),
]


def render_huerta() -> str:
    """Guía evergreen de huerta amateur, mes a mes, adaptada al clima de la
    meseta de Tierra de Campos (heladas tardías hasta mayo, veranos secos y
    calurosos, suelo arcilloso). Ver docs/secciones-editoriales.md §3.2:
    contenido diferencial, pensado para quien mantiene un huerto familiar,
    NUNCA para agricultura profesional (esa es otra pieza, "Campo y huerta"
    profesional, con sus propias fuentes AEMET/InfoRiego).

    Deliberadamente sin consejos fitosanitarios cerrados ni promesas de
    cosecha — cada suelo, orientación y microclima del pueblo es distinto;
    esto es orientación general, no una receta."""
    secciones_html = "".join(f"""<h2 class="tc-blog-subtitulo" id="{E(anchor)}">{E(nombre)}</h2>
  <p class="tc-articulo-parrafo">{E(texto)}</p>
""" for nombre, anchor, texto in GUIA_HUERTA_MESES)
    indice_html = "".join(
        f'<a href="#{E(anchor)}" class="tc-button tc-button--ghost" style="margin:0 6px 6px 0;">{E(nombre)}</a>'
        for nombre, anchor, _ in GUIA_HUERTA_MESES
    )
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-verde-regadio);">Campo y huerta</span>
  <h1>Guía de huerta, mes a mes, para Tierra de Campos</h1>
  <p class="tc-articulo-entradilla">Qué sembrar, trasplantar y recolectar cada mes en un huerto
  familiar de la meseta — pensada para quien tiene un huerto de recreo o de toda la vida, no para
  agricultura profesional. Es orientación general: cada parcela, orientación y suelo es un mundo, así
  que tómalo como punto de partida, no como receta cerrada.</p>
  <p style="margin:14px 0 22px;">{indice_html}</p>
  {secciones_html}
  <p class="tc-item-meta" style="margin-top:18px;">¿Aviso de helada o de ola de calor esta semana? Mira
  el tiempo de tu pueblo — la lectura práctica para el huerto (cubrir semilleros, regar antes de que
  apriete el calor) va con el parte de cada ficha de municipio.</p>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Guía de huerta — El Terracampino", body, depth=0, ruta="huerta.html",
                 desc="Calendario mensual de siembra y cosecha para un huerto familiar en Tierra de Campos.")


def render_chivatazo(built: list[dict]) -> str:
    """Buzón de chivatazos anónimos (web/api/chivatazo.js + sitegen/almacen_chivatazos.py).
    Nunca se publica un chivatazo tal cual — solo alimenta, tras revisión
    editorial de Daniel, hechos que se verifican aparte para una pieza propia
    (mismo criterio que el radar de pistas)."""
    opciones_pueblo = "".join(f'<option value="{E(m["name"])}">{E(m["name"])}</option>' for m in built)
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">Buzón</span>
  <h1>¿Sabes algo? Cuéntanoslo</h1>
  <p class="tc-articulo-entradilla">Una obra rara, una subvención que no cuadra, algo de un pleno que no
  se explicó bien... Si tienes una pista de la comarca, mándala aquí. <strong>No te pedimos el nombre ni el
  correo</strong>: guardamos solo el texto que escribas y el pueblo, si lo indicas.</p>
  <p class="tc-item-meta">Para ser exactos: como en cualquier web, el servidor que recibe el formulario ve tu
  dirección IP de forma momentánea, y esta página carga una medición de visitas. No lo usamos para saber quién
  eres ni lo guardamos junto a tu aviso, pero no podemos prometerte un anonimato absoluto. Si lo que tienes
  entre manos es delicado de verdad, mejor cuéntanoslo en persona.</p>

  <div class="tc-card">
    <form id="tc-chivatazo-form">
      <p style="margin:0 0 6px;"><label for="tc-chiv-pueblo" style="font-weight:700; font-size:.9rem;">Pueblo (opcional)</label></p>
      <select id="tc-chiv-pueblo" name="pueblo" class="tc-muni-select" style="margin-bottom:14px;">
        <option value="">No lo sé / es de toda la comarca</option>{opciones_pueblo}<option value="_otro">Otro pueblo de la comarca…</option>
      </select>
      <input id="tc-chiv-pueblo-otro" class="tc-input" placeholder="Escribe el nombre del pueblo" maxlength="80" hidden style="width:100%; box-sizing:border-box; margin:-6px 0 14px;" aria-label="Nombre del pueblo">
      <p style="margin:0 0 6px;"><label for="tc-chiv-texto" style="font-weight:700; font-size:.9rem;">Cuéntanoslo</label></p>
      <textarea id="tc-chiv-texto" name="texto" class="tc-input" rows="6" required minlength="20" maxlength="4000"
        placeholder="Cuanto más concreto (dónde, cuándo, qué has visto), más fácil es comprobarlo."
        style="width:100%; box-sizing:border-box; font-family:inherit; resize:vertical;"></textarea>
      <input type="text" name="web" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px;" aria-hidden="true">
      <p style="margin:14px 0 0;"><button class="tc-button" type="submit">Enviar de forma anónima</button></p>
      <p class="tc-item-meta" style="margin:10px 0 0;">Al enviarlo aceptas que tratemos estos datos para publicar la pista si se confirma. Cómo lo hacemos y cómo pedir que se borren, en el <a href="aviso-legal.html#privacidad">aviso legal</a>.</p>
      <p id="tc-chiv-resultado" class="tc-item-meta" style="margin-top:10px;"></p>
    </form>
  </div>

  <p class="tc-item-meta" style="margin-top:14px;">Nada se publica directamente desde aquí: una persona del
  equipo valora cada aviso y, si hay algo que investigar, se hacen las comprobaciones necesarias antes de
  escribir nada — igual que con cualquier otra pieza de este periódico. No es un canal de emergencias: para
  algo urgente, llama al 112.</p>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>
<script>
(function() {{
  var form = document.getElementById("tc-chivatazo-form");
  form.addEventListener("submit", function(e) {{
    e.preventDefault();
    var texto = document.getElementById("tc-chiv-texto").value;
    var pueblo = puebloElegido("tc-chiv-pueblo", "tc-chiv-pueblo-otro");
    var honey = form.querySelector('input[name="web"]');
    var resultado = document.getElementById("tc-chiv-resultado");
    var btn = form.querySelector("button");
    btn.disabled = true; btn.textContent = "Enviando…";
    fetch("api/chivatazo", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ texto: texto, pueblo: pueblo, web: honey.value }}),
    }})
      .then(function(r) {{ return r.json().then(function(d) {{ return {{ ok: r.ok, body: d }}; }}); }})
      .then(function(res) {{
        if (res.ok) {{
          form.style.display = "none";
          resultado.textContent = "Recibido. Gracias — lo revisamos con calma.";
        }} else {{
          resultado.textContent = res.body.error || "No se pudo enviar. Inténtalo más tarde.";
          btn.disabled = false; btn.textContent = "Enviar de forma anónima";
        }}
      }})
      .catch(function() {{
        resultado.textContent = "No se pudo enviar. Inténtalo más tarde.";
        btn.disabled = false; btn.textContent = "Enviar de forma anónima";
      }});
  }});
}})();
</script>"""
    return shell("¿Sabes algo? Cuéntanoslo — El Terracampino", body, depth=0, ruta="chivatazo.html",
                 desc="Buzón anónimo de chivatazos para El Terracampino, periódico hiperlocal de Tierra de Campos.")


_COLOR_AVISO = {
    "amarillo": "#C9A227",
    "naranja": "#D2691E",
    "rojo": "var(--tc-rojo-aviso, #A32C2C)",
}


def _fecha_aviso(iso: str | None) -> str:
    """'2026-07-25T13:00:00' -> 'el sábado a las 13:00'. Cadena vacía si no hay."""
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    return f"el {DIAS[d.weekday()]} a las {d.strftime('%H:%M')}"


def banda_avisos(avisos: list[dict], provincia: str | None = None) -> str:
    """Banda de alerta meteorológica. En la ficha de un pueblo solo se muestran
    los avisos de SU provincia (las zonas de AEMET son 'Meseta de <provincia>',
    ver scrapers/aemet_avisos.py); en portada, todos los de la comarca.

    Es el único elemento del sitio que puede ser urgente, así que va arriba del
    todo — pero sin alarmismo: se dice el nivel, el fenómeno, cuándo y dónde,
    con enlace a AEMET, y nada más."""
    relevantes = [a for a in avisos if provincia is None or a["provincia"] == provincia]
    if not relevantes:
        return ""
    filas = []
    for a in relevantes:
        cuando = _fecha_aviso(a.get("inicio"))
        hasta = _fecha_aviso(a.get("fin"))
        periodo = f" · desde {cuando}" if cuando else ""
        if hasta:
            periodo += f" hasta {hasta}"
        lugar = "" if provincia else f" · {E(a['zona'])}"
        filas.append(
            f'<li><strong>Aviso {E(a["nivel"])}</strong> por {E(a["fenomeno"].lower())}'
            f'{lugar}{E(periodo)}</li>'
        )
    color = _COLOR_AVISO.get(relevantes[0]["nivel"], "#C9A227")
    return f"""<section class="tc-wrap"><div class="tc-card" style="border-left:5px solid {color};">
  <h3 style="margin-top:0;">Avisos de AEMET {'en la comarca' if provincia is None else 'en tu zona'}</h3>
  <ul class="tc-links-list">{''.join(filas)}</ul>
  <p class="tc-item-meta">Fuente: Agencia Estatal de Meteorología (Plan Meteoalerta) ·
  <a href="https://www.aemet.es/es/eltiempo/prediccion/avisos" target="_blank" rel="noopener">ver el detalle en AEMET</a></p>
</div></section>"""


def _fila_lonja(c: dict) -> str:
    """Una fila de la tabla de precios: producto + precio de cada plaza."""
    celdas = []
    for plaza in ("Valladolid", "Palencia"):
        d = c["plazas"].get(plaza)
        if not d:
            celdas.append("<td>—</td>")
            continue
        if not d["vigente"]:
            # Fuera de campaña (típico del girasol): se dice el precio pero se
            # marca con su fecha, para no venderlo como cotización de hoy.
            try:
                f = date.fromisoformat(d["fecha"])
                cuando = f"{f.day} de {MESES[f.month - 1]} de {f.year}"
            except (ValueError, IndexError):
                cuando = d["fecha"]
            celdas.append(f'<td>{d["precio"]:.0f} €/t <span class="tc-item-meta">'
                          f'(último precio, {E(cuando)})</span></td>')
            continue
        v = d["vs_anterior"]
        flecha = ""
        if v and v["euros"]:
            signo = "▲" if v["sube"] else "▼"
            flecha = (f' <span class="tc-item-meta">{signo} {abs(v["euros"]):.0f} €</span>')
        celdas.append(f'<td><strong>{d["precio"]:.0f} €/t</strong>{flecha}</td>')
    return f"<tr><td>{E(c['nombre'])}</td>{''.join(celdas)}</tr>"


def _fecha_lonja(cots: list[dict]) -> str:
    """Fecha de la última sesión con cotización vigente (la más reciente)."""
    fechas = [d["fecha"] for c in cots for d in c["plazas"].values() if d["vigente"]]
    if not fechas:
        return ""
    try:
        return fecha_larga(date.fromisoformat(max(fechas)))
    except ValueError:
        return ""


def bloque_embalses(emb: dict | None) -> str:
    """Situación del agua embalsada en los sistemas que riegan la comarca.
    Se da el porcentaje y, sobre todo, la comparación con el año pasado y con la
    media de diez años: un dato de hm3 suelto no le dice nada a nadie."""
    if not emb or not emb.get("sistemas"):
        return ""
    from scrapers.embalses import resumen as resumen_embalses
    r = resumen_embalses(emb)
    if not r:
        return ""

    def _frase(pct: float | None, referencia: str) -> str:
        if pct is None:
            return ""
        if abs(pct) < 1:
            return f"prácticamente igual que {referencia}"
        return f"un {dec(abs(pct))}% {'más' if pct > 0 else 'menos'} que {referencia}"

    comparativas = [f for f in (
        _frase(r["vs_anio_anterior_pct"], "el año pasado"),
        _frase(r["vs_media_pct"], "la media de los diez últimos años"),
    ) if f]
    filas = "".join(
        f'<tr><td>{E(s["sistema"])}</td>'
        f'<td>{s["total"]["actual_hm3"]:.0f} hm³</td>'
        f'<td>{s["total"]["actual_pct"]:.0f}%</td></tr>'
        for s in emb["sistemas"] if s.get("total")
    )
    fecha = ""
    if emb.get("fecha"):
        try:
            fecha = f" Datos del {fecha_larga(date.fromisoformat(emb['fecha']))}."
        except ValueError:
            pass
    return f"""<h2 class="tc-blog-subtitulo">El agua embalsada</h2>
  <p class="tc-articulo-parrafo">Los embalses que riegan la comarca están al
  <strong>{r['actual_pct']:.0f}%</strong> de su capacidad ({r['actual_hm3']:.0f} hm³ de
  {r['capacidad_hm3']:.0f}){': ' + ' y ' .join(comparativas) if comparativas else ''}.{E(fecha)}</p>
  <div style="overflow-x:auto;">
  <table class="tc-tabla-lonja" style="width:100%; border-collapse:collapse;">
    <thead><tr><th style="text-align:left;">Sistema</th><th style="text-align:left;">Embalsado</th><th style="text-align:left;">Llenado</th></tr></thead>
    <tbody>{filas}</tbody>
  </table>
  </div>
  <p class="tc-item-meta">Sistemas Esla-Órbigo (riega la Tierra de Campos leonesa y, por el Esla,
  Villalpando), Carrión (Carrión, Villada, Paredes, Becerril, Fuentes de Nava) y Pisuerga (que
  alimenta el Canal de Castilla y el Canal de Campos). Fuente:
  <a href="https://sirca.chduero.es/tablas-estaciones/embalses" target="_blank" rel="noopener">SAIH de la
  Confederación Hidrográfica del Duero</a>; datos provisionales sujetos a revisión.</p>"""


def render_lonja(cots: list[dict], emb: dict | None = None) -> str:
    """Página propia con los precios del cereal y su comparativa anual."""
    if not cots:
        cuerpo = '<p class="tc-pieza-cuerpo">Ahora mismo no hay cotizaciones disponibles.</p>'
    else:
        filas = "".join(_fila_lonja(c) for c in cots)
        # Comparativa interanual: solo con los productos vigentes que la tengan.
        comparativas = []
        for c in cots:
            d = c["plazas"].get("Valladolid") or next(iter(c["plazas"].values()), None)
            if not d or not d["vigente"] or not d["vs_hace_un_ano"]:
                continue
            v = d["vs_hace_un_ano"]
            # Concordancia: el artículo, el verbo y la terminación del adjetivo
            # vienen con el producto (ver PRODUCTOS en scrapers/lonja.py).
            adj = ("car" if v["sube"] else "barat") + c.get("adj", "o")
            comparativas.append(
                f'<li>{E(c.get("art", "el").capitalize())} '
                f'<strong>{E(c["nombre"].lower())}</strong> {E(c.get("verbo", "está"))} un '
                f'{dec(abs(v["porcentaje"]))}% más {adj} que hace un año '
                f'({"+" if v["sube"] else ""}{v["euros"]:.0f} €/t)</li>'
            )
        comp_html = ""
        if comparativas:
            comp_html = f"""<h2 class="tc-blog-subtitulo">Comparado con hace un año</h2>
  <ul class="tc-links-list">{''.join(comparativas)}</ul>"""
        cuerpo = f"""<div style="overflow-x:auto;">
  <table class="tc-tabla-lonja" style="width:100%; border-collapse:collapse;">
    <thead><tr><th style="text-align:left;">Producto</th><th style="text-align:left;">Valladolid</th><th style="text-align:left;">Palencia</th></tr></thead>
    <tbody>{filas}</tbody>
  </table>
  </div>
  <p class="tc-item-meta">Precio pagado a la salida del almacén del agricultor, sin transporte,
  subvenciones ni impuestos indirectos. La flecha compara con la sesión anterior.</p>
  {comp_html}"""

    fecha = _fecha_lonja(cots)
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-verde-regadio);">Campo y huerta</span>
  <h1>El campo: precios y agua</h1>
  <p class="tc-articulo-entradilla">Cómo va la campaña en Tierra de Campos: lo que se paga por el
  cereal en la Lonja de Valladolid y Palencia{f', sesión del {E(fecha)}' if fecha else ''}, y cuánta
  agua queda en los embalses que riegan la comarca.</p>
  <h2 class="tc-blog-subtitulo">Precios del cereal</h2>
  {cuerpo}
  <p class="tc-item-meta" style="margin-top:12px;">Fuente:
  <a href="https://lonjavalladolidpalencia.com/cereales/" target="_blank" rel="noopener">Lonja de Valladolid y Palencia</a>.
  Los precios son orientativos y no sustituyen a la cotización oficial de cada sesión.</p>
  {bloque_embalses(emb)}
  <p class="tc-item-meta" style="margin-top:18px;"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("El campo: precios y agua — El Terracampino", body, depth=0, ruta="campo.html",
                 desc="Precios del cereal en la Lonja de Valladolid y Palencia y situación de los "
                      "embalses que riegan Tierra de Campos.")


def render_leyendas(built: list[dict]) -> str:
    """Recopilatorio de todas las leyendas e historias populares (sitegen/contenido.py:LEYENDAS),
    hasta ahora escondidas dentro de la barra lateral de cada ficha de municipio —
    sin un sitio propio, nadie que no visitara pueblo a pueblo las encontraba."""
    nombre_por_slug = {m["slug"]: m["name"] for m in built}
    tarjetas = "".join(f"""<article class="tc-card" style="margin-bottom:var(--tc-space-3);">
      <span class="tc-item-meta">{E(nombre_por_slug.get(slug, slug))}</span>
      <h2 class="tc-blog-subtitulo" style="margin-top:4px;">{E(l['titulo'])}</h2>
      <p class="tc-articulo-parrafo">{E(l['texto'])}</p>
      <p class="tc-item-meta">Fuente: {E(l['fuente'])}
      · <a href="municipio/{E(slug)}.html">Ver la ficha de {E(nombre_por_slug.get(slug, slug))} →</a></p>
    </article>""" for slug, l in LEYENDAS.items() if slug in nombre_por_slug)
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">La comarca</span>
  <h1>Leyendas e historias populares de Tierra de Campos</h1>
  <p class="tc-articulo-entradilla">Cuentos de cautivos y milagros, torres que caen, indianos que vuelven a
  probar a los suyos. Solo se cuentan aquí las leyendas que se pueden rastrear a una fuente real —
  tradición oral recogida por turismo oficial, crónicas o estudios locales — nunca inventadas para rellenar.</p>
  {tarjetas}
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Leyendas e historias populares — El Terracampino", body, depth=0, ruta="leyendas.html",
                 desc="Leyendas y tradiciones documentadas de los pueblos de Tierra de Campos.")


# Una esquela se considera "reciente" (con el funeral aún próximo o recién
# pasado) durante estos días; después pasa al archivo "In memoriam".
DIAS_ESQUELA_RECIENTE = 30


def _fecha_esquela(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return fecha_larga(date.fromisoformat(iso[:10]))
    except ValueError:
        return ""


def _tarjeta_esquela(e: dict, *, con_pueblo: str = "", depth: int = 1) -> str:
    """Una esquela, siempre sobria. `con_pueblo` añade el nombre del pueblo
    (para la página comarcal); `depth` ajusta la ruta de la foto."""
    up = "../" * depth
    foto = ""
    if e.get("archivo"):
        foto = (f'<img class="tc-esquela-foto" src="{up}assets/esquelas/{E(e["archivo"])}" '
                f'alt="{E(e["nombre"])}" loading="lazy">')
    linea_pueblo = f'<span class="tc-item-meta">{E(con_pueblo)}</span>' if con_pueblo else ""
    edad = f", {E(str(e['edad']))} años" if e.get("edad") else ""
    fall = _fecha_esquela(e.get("fecha_fallecimiento"))
    fall_html = f'<p class="tc-esquela-fecha">Falleció el {E(fall)}</p>' if fall else ""
    funeral = f'<p class="tc-esquela-funeral">{E(e["funeral"])}</p>' if e.get("funeral") else ""
    texto = f'<p class="tc-esquela-texto">{E(e["texto"])}</p>' if e.get("texto") else ""
    return f"""<article class="tc-esquela">
    {foto}
    <div class="tc-esquela-cuerpo">
      {linea_pueblo}
      <h3 class="tc-esquela-nombre">{E(e['nombre'])}{edad}</h3>
      {fall_html}
      {funeral}
      {texto}
    </div>
  </article>"""


def _particion_esquelas(esquelas: list[dict], hoy: date) -> tuple[list[dict], list[dict]]:
    """Separa (recientes, in_memoriam) por la fecha de referencia de cada una."""
    recientes, memoriam = [], []
    for e in esquelas:
        ref = e.get("_fecha_orden") or ""
        es_reciente = False
        try:
            es_reciente = (hoy - date.fromisoformat(ref[:10])).days <= DIAS_ESQUELA_RECIENTE
        except ValueError:
            pass
        (recientes if es_reciente else memoriam).append(e)
    return recientes, memoriam


def bloque_esquelas_municipio(esquelas: list[dict], hoy: date) -> str:
    """Sección de esquelas dentro de la ficha de un pueblo. Sobria, sin foto de
    portada llamativa, sin publicidad. Recientes arriba; el resto, en un archivo
    'In memoriam' plegado."""
    if not esquelas:
        return ""
    recientes, memoriam = _particion_esquelas(esquelas, hoy)
    partes = ['<div class="tc-card tc-esquelas"><h3>Esquelas</h3>']
    if recientes:
        partes.append("".join(_tarjeta_esquela(e, depth=1) for e in recientes))
    if memoriam:
        items = "".join(
            f'<li>{E(e["nombre"])}'
            + (f' <span class="tc-item-meta">· {E(_fecha_esquela(e.get("fecha_fallecimiento")))}</span>'
               if _fecha_esquela(e.get("fecha_fallecimiento")) else "")
            + "</li>"
            for e in memoriam
        )
        partes.append(f"""<details class="tc-memoriam"><summary>In memoriam · quienes nos dejaron</summary>
      <ul class="tc-links-list">{items}</ul></details>""")
    partes.append(
        '<p class="tc-item-meta">¿Quieres publicar el fallecimiento de un familiar? '
        '<a href="../esquela.html">Mándanos el aviso</a>. Cada esquela se revisa antes de publicarse.</p>'
    )
    partes.append("</div>")
    return "".join(partes)


def render_esquelas_pagina(por_slug: dict[str, list[dict]], nombre_por_slug: dict[str, str],
                            hoy: date) -> str:
    """Página comarcal de esquelas: las recientes de todos los pueblos juntas
    (lo que busca la diáspora), y el acceso al archivo de cada pueblo."""
    todas = []
    for slug, lista in por_slug.items():
        for e in lista:
            e = dict(e)
            e["_pueblo_nombre"] = nombre_por_slug.get(slug, slug)
            todas.append(e)
    recientes, memoriam = _particion_esquelas(
        sorted(todas, key=lambda x: x.get("_fecha_orden", ""), reverse=True), hoy)

    if recientes:
        cuerpo = "".join(_tarjeta_esquela(e, con_pueblo=e["_pueblo_nombre"], depth=0) for e in recientes)
    else:
        cuerpo = ('<p class="tc-pieza-cuerpo">No hay esquelas recientes. Cuando una familia nos '
                  'haga llegar un aviso y lo revisemos, aparecerá aquí y en la ficha de su pueblo.</p>')
    memoriam_html = ""
    if memoriam:
        items = "".join(
            f'<li>{E(e["nombre"])} <span class="tc-item-meta">· {E(e["_pueblo_nombre"])}'
            + (f' · {E(_fecha_esquela(e.get("fecha_fallecimiento")))}'
               if _fecha_esquela(e.get("fecha_fallecimiento")) else "")
            + "</span></li>"
            for e in memoriam
        )
        memoriam_html = f"""<h2 class="tc-blog-subtitulo">In memoriam</h2>
  <p class="tc-item-meta">Quienes nos dejaron en los pueblos de la comarca.</p>
  <ul class="tc-links-list">{items}</ul>"""

    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">La comarca</span>
  <h1>Esquelas</h1>
  <p class="tc-articulo-entradilla">Los fallecimientos recientes en los pueblos de Tierra de Campos.
  Cada esquela la envía un familiar o allegado y se revisa antes de publicarse; no recogemos avisos de
  otras webs. Para quien vive lejos y quiere estar al tanto de su pueblo.</p>
  {cuerpo}
  {memoriam_html}
  <div class="tc-card" style="margin-top:var(--tc-space-3);">
    <h3 style="margin-top:0;">Publicar una esquela</h3>
    <p class="tc-pieza-cuerpo">Si quieres que publiquemos el fallecimiento de un familiar, con la
    información del funeral, puedes enviárnoslo. Es gratis y se revisa antes de aparecer.</p>
    <p><a class="tc-button" href="esquela.html">Enviar un aviso</a></p>
  </div>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Esquelas — El Terracampino", body, depth=0, ruta="esquelas.html",
                 desc="Esquelas y fallecimientos recientes en los pueblos de Tierra de Campos.")


def render_esquela_form(built: list[dict]) -> str:
    """Formulario para que una familia envíe una esquela (web/api/esquela.js).
    Nada se publica al enviarlo: entra en una cola de revisión humana."""
    opciones = "".join(f'<option value="{E(m["slug"])}">{E(m["name"])}</option>' for m in built)
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">Esquelas</span>
  <h1>Enviar una esquela</h1>
  <p class="tc-articulo-entradilla">Si ha fallecido un familiar o un allegado y quieres que lo
  publiquemos, rellena estos datos. Lo revisamos antes de publicarlo —puede que te llamemos para
  confirmarlo— y no cuesta nada. Solo publicamos avisos que nos llegan de la familia o allegados.</p>
  <div class="tc-card">
    <form id="tc-esquela-form">
      <p style="margin:0 0 6px;"><label style="font-weight:700; font-size:.9rem;">Nombre de la persona fallecida *</label></p>
      <input id="es-nombre" name="nombre" class="tc-input" required maxlength="120" style="width:100%; box-sizing:border-box;">
      <p style="margin:12px 0 6px;"><label for="es-pueblo" style="font-weight:700; font-size:.9rem;">Pueblo *</label></p>
      <select id="es-pueblo" name="pueblo" class="tc-muni-select" required><option value="">Elige el pueblo…</option>{opciones}<option value="_otro">Otro pueblo de la comarca…</option></select>
      <input id="es-pueblo-otro" class="tc-input" placeholder="Escribe el nombre del pueblo" maxlength="80" hidden style="width:100%; box-sizing:border-box; margin-top:8px;" aria-label="Nombre del pueblo">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Edad (opcional)</label></p>
      <input id="es-edad" name="edad" class="tc-input" inputmode="numeric" maxlength="3" style="width:120px;">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Fecha del fallecimiento (opcional)</label></p>
      <input id="es-fecha" name="fecha_fallecimiento" class="tc-input" type="date" style="width:200px;">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Funeral: día, hora y lugar (opcional)</label></p>
      <input id="es-funeral" name="funeral" class="tc-input" maxlength="200" placeholder="p. ej. Misa el jueves 12 a las 17:00 en la iglesia de Santa María" style="width:100%; box-sizing:border-box;">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Unas palabras (opcional)</label></p>
      <textarea id="es-texto" name="texto" class="tc-input" rows="3" maxlength="1000" style="width:100%; box-sizing:border-box; font-family:inherit; resize:vertical;"></textarea>
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Foto (opcional)</label></p>
      <input id="es-foto" type="file" accept="image/*">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Tu contacto (teléfono o correo) *</label></p>
      <input id="es-contacto" name="contacto" class="tc-input" required maxlength="200" style="width:100%; box-sizing:border-box;">
      <p class="tc-item-meta">Tu contacto es solo para que podamos verificar el aviso contigo. No se publica.</p>
      <input type="text" name="web" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px;" aria-hidden="true">
      <p style="margin:16px 0 0;"><button class="tc-button" type="submit">Enviar</button></p>
      <p class="tc-item-meta" style="margin:10px 0 0;">Al enviarlo aceptas que tratemos estos datos para revisar y publicar la esquela. Cómo lo hacemos y cómo pedir que se borren, en el <a href="aviso-legal.html#privacidad">aviso legal</a>.</p>
      <p id="es-resultado" class="tc-item-meta" style="margin-top:10px;"></p>
    </form>
  </div>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>
<script>
(function() {{
  var form = document.getElementById("tc-esquela-form");
  var fileInput = document.getElementById("es-foto");

  // Reduce la foto en el propio navegador antes de enviarla (máx. 1000px de
  // lado, JPEG), para no mandar megas ni depender de la conexión del pueblo.
  function leerFoto() {{
    return new Promise(function(resolve) {{
      var f = fileInput.files && fileInput.files[0];
      if (!f) return resolve(null);
      var img = new Image();
      img.onload = function() {{
        var max = 1000, w = img.width, h = img.height;
        if (w > max || h > max) {{ var r = Math.min(max/w, max/h); w = Math.round(w*r); h = Math.round(h*r); }}
        var c = document.createElement("canvas"); c.width = w; c.height = h;
        c.getContext("2d").drawImage(img, 0, 0, w, h);
        resolve(c.toDataURL("image/jpeg", 0.82));
      }};
      img.onerror = function() {{ resolve(null); }};
      var fr = new FileReader();
      fr.onload = function(e) {{ img.src = e.target.result; }};
      fr.readAsDataURL(f);
    }});
  }}

  form.addEventListener("submit", function(e) {{
    e.preventDefault();
    var res = document.getElementById("es-resultado");
    var btn = form.querySelector("button");
    btn.disabled = true; btn.textContent = "Enviando…";
    leerFoto().then(function(fotoB64) {{
      return fetch("api/esquela", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{
          nombre: document.getElementById("es-nombre").value,
          pueblo: puebloElegido("es-pueblo", "es-pueblo-otro"),
          edad: document.getElementById("es-edad").value,
          fecha_fallecimiento: document.getElementById("es-fecha").value,
          funeral: document.getElementById("es-funeral").value,
          texto: document.getElementById("es-texto").value,
          contacto: document.getElementById("es-contacto").value,
          foto_base64: fotoB64,
          web: form.querySelector('input[name="web"]').value
        }})
      }});
    }}).then(function(r) {{ return r.json().then(function(d) {{ return {{ ok: r.ok, body: d }}; }}); }})
      .then(function(out) {{
        if (out.ok) {{
          form.style.display = "none";
          res.textContent = "Recibido. Gracias — lo revisamos y, si hace falta, te llamamos antes de publicarlo. Te acompañamos en el sentimiento.";
        }} else {{
          res.textContent = out.body.error || "No se pudo enviar. Inténtalo más tarde.";
          btn.disabled = false; btn.textContent = "Enviar";
        }}
      }})
      .catch(function() {{
        res.textContent = "No se pudo enviar. Inténtalo más tarde.";
        btn.disabled = false; btn.textContent = "Enviar";
      }});
  }});
}})();
</script>"""
    return shell("Enviar una esquela — El Terracampino", body, depth=0, ruta="esquela.html",
                 desc="Envía el aviso de fallecimiento de un familiar para publicarlo en El Terracampino.")


def _tarjeta_archivo(f: dict, *, con_pueblo: str = "", depth: int = 1) -> str:
    up = "../" * depth
    anio = f'<span class="tc-archivo-anio">{E(str(f["anio"]))}</span>' if f.get("anio") else ""
    pueblo = f'<span class="tc-item-meta">{E(con_pueblo)}</span>' if con_pueblo else ""
    desc = f'<p class="tc-archivo-desc">{E(f["descripcion"])}</p>' if f.get("descripcion") else ""
    credito = (f'<p class="tc-item-meta">Aportada por {E(f["autor"])}</p>'
               if f.get("autor") else '<p class="tc-item-meta">Aportada por un vecino</p>')
    return f"""<figure class="tc-archivo-foto">
    <img src="{up}assets/archivo/{E(f['archivo'])}" alt="{E(f.get('descripcion') or 'Foto antigua')}" loading="lazy">
    <figcaption>{anio}{pueblo}{desc}{credito}</figcaption>
  </figure>"""


def bloque_archivo_municipio(fotos: list[dict]) -> str:
    """Sección 'Fotos de antes' dentro de la ficha de un pueblo."""
    if not fotos:
        return ""
    tarjetas = "".join(_tarjeta_archivo(f, depth=1) for f in fotos)
    return f"""<div class="tc-card"><h3>Fotos de antes</h3>
    <div class="tc-archivo-grid">{tarjetas}</div>
    <p class="tc-item-meta">¿Tienes fotos antiguas del pueblo en un cajón? <a href="../archivo-enviar.html">Compártelas
    con el archivo</a>. ¿Reconoces a alguien o sabes de cuándo es una foto?
    <a href="https://wa.me/34695645395" target="_blank" rel="noopener">Cuéntanoslo por WhatsApp</a>.</p></div>"""


def render_archivo_pagina(por_slug: dict[str, list[dict]], nombre_por_slug: dict[str, str]) -> str:
    """Página comarcal del archivo fotográfico: todas las fotos, por pueblo."""
    bloques = []
    for slug in sorted(por_slug, key=lambda s: nombre_por_slug.get(s, s)):
        fotos = por_slug[slug]
        if not fotos:
            continue
        tarjetas = "".join(_tarjeta_archivo(f, depth=0) for f in fotos)
        bloques.append(f'<h2 class="tc-blog-subtitulo">{E(nombre_por_slug.get(slug, slug))}</h2>'
                       f'<div class="tc-archivo-grid">{tarjetas}</div>')
    if bloques:
        cuerpo = "".join(bloques)
    else:
        cuerpo = ('<p class="tc-pieza-cuerpo">El archivo todavía está vacío. Si tienes fotos antiguas de '
                  'tu pueblo, eres de los primeros: compártelas y empezamos a llenarlo.</p>')
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">La comarca</span>
  <h1>El archivo: fotos de antes</h1>
  <p class="tc-articulo-entradilla">La plaza en los años sesenta, una matanza, la escuela llena de niños, las
  fiestas de hace medio siglo. Fotos antiguas de los pueblos de Tierra de Campos que traen los propios vecinos.
  Si tienes alguna en un cajón, aquí tiene sitio.</p>
  <p><a class="tc-button" href="archivo-enviar.html">Compartir una foto antigua</a></p>
  {cuerpo}
  <p class="tc-item-meta" style="margin-top:18px;">¿Reconoces a alguien en una foto, o sabes de qué año es?
  <a href="https://wa.me/34695645395" target="_blank" rel="noopener">Cuéntanoslo por WhatsApp</a> y lo añadimos.</p>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("El archivo: fotos de antes — El Terracampino", body, depth=0, ruta="archivo.html",
                 desc="Archivo de fotos antiguas de los pueblos de Tierra de Campos, aportadas por los vecinos.")


def render_archivo_form(built: list[dict]) -> str:
    """Formulario para aportar una foto antigua (web/api/archivo.js)."""
    opciones = "".join(f'<option value="{E(m["slug"])}">{E(m["name"])}</option>' for m in built)
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">El archivo</span>
  <h1>Compartir una foto antigua</h1>
  <p class="tc-articulo-entradilla">Escanéala o hazle una foto con el móvil y súbela. La revisamos antes de
  publicarla y aparecerá en el archivo de tu pueblo, con el año y tu nombre como quien la aporta. Solo sube
  fotos que sean tuyas o que puedas compartir.</p>
  <div class="tc-card">
    <form id="tc-archivo-form">
      <p style="margin:0 0 6px;"><label style="font-weight:700; font-size:.9rem;">Pueblo *</label></p>
      <select id="ar-pueblo" name="pueblo" class="tc-muni-select" required><option value="">Elige el pueblo…</option>{opciones}<option value="_otro">Otro pueblo de la comarca…</option></select>
      <input id="ar-pueblo-otro" class="tc-input" placeholder="Escribe el nombre del pueblo" maxlength="80" hidden style="width:100%; box-sizing:border-box; margin-top:8px;" aria-label="Nombre del pueblo">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Año aproximado</label></p>
      <input id="ar-anio" name="anio" class="tc-input" maxlength="30" placeholder="p. ej. 1965, o 'años 70'" style="width:260px;">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">¿Qué es o quién sale?</label></p>
      <textarea id="ar-desc" name="descripcion" class="tc-input" rows="3" maxlength="600" style="width:100%; box-sizing:border-box; font-family:inherit; resize:vertical;"></textarea>
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Tu nombre (para el crédito)</label></p>
      <input id="ar-autor" name="autor" class="tc-input" maxlength="120" placeholder="Cómo quieres que figure: 'Aportada por…'" style="width:100%; box-sizing:border-box;">
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">La foto *</label></p>
      <input id="ar-foto" type="file" accept="image/*" required>
      <p style="margin:12px 0 6px;"><label style="font-weight:700; font-size:.9rem;">Tu contacto (opcional, no se publica)</label></p>
      <input id="ar-contacto" name="contacto" class="tc-input" maxlength="200" style="width:100%; box-sizing:border-box;">
      <input type="text" name="web" tabindex="-1" autocomplete="off" style="position:absolute;left:-9999px;" aria-hidden="true">
      <p style="margin:16px 0 0;"><button class="tc-button" type="submit">Enviar la foto</button></p>
      <p class="tc-item-meta" style="margin:10px 0 0;">Al enviarlo aceptas que tratemos estos datos para revisar y publicar la foto con tu nombre como autor. Cómo lo hacemos y cómo pedir que se borren, en el <a href="aviso-legal.html#privacidad">aviso legal</a>.</p>
      <p id="ar-resultado" class="tc-item-meta" style="margin-top:10px;"></p>
    </form>
  </div>
  <p class="tc-item-meta"><a href="archivo.html">← Ver el archivo</a></p>
</div></article>
<script>
(function() {{
  var form = document.getElementById("tc-archivo-form");
  var fileInput = document.getElementById("ar-foto");
  // Reduce la foto en el navegador (máx 1600px: es archivo, se quiere resolución
  // pero sin mandar 8 MB desde el móvil del pueblo).
  function leerFoto() {{
    return new Promise(function(resolve, reject) {{
      var f = fileInput.files && fileInput.files[0];
      if (!f) return reject();
      var img = new Image();
      img.onload = function() {{
        var max = 1600, w = img.width, h = img.height;
        if (w > max || h > max) {{ var r = Math.min(max/w, max/h); w = Math.round(w*r); h = Math.round(h*r); }}
        var c = document.createElement("canvas"); c.width = w; c.height = h;
        c.getContext("2d").drawImage(img, 0, 0, w, h);
        resolve(c.toDataURL("image/jpeg", 0.85));
      }};
      img.onerror = reject;
      var fr = new FileReader();
      fr.onload = function(e) {{ img.src = e.target.result; }};
      fr.readAsDataURL(f);
    }});
  }}
  form.addEventListener("submit", function(e) {{
    e.preventDefault();
    var res = document.getElementById("ar-resultado");
    var btn = form.querySelector("button");
    btn.disabled = true; btn.textContent = "Enviando…";
    leerFoto().then(function(fotoB64) {{
      return fetch("api/archivo", {{
        method: "POST", headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{
          pueblo: puebloElegido("ar-pueblo", "ar-pueblo-otro"),
          anio: document.getElementById("ar-anio").value,
          descripcion: document.getElementById("ar-desc").value,
          autor: document.getElementById("ar-autor").value,
          contacto: document.getElementById("ar-contacto").value,
          foto_base64: fotoB64,
          web: form.querySelector('input[name="web"]').value
        }})
      }});
    }}).then(function(r) {{ return r.json().then(function(d) {{ return {{ ok: r.ok, body: d }}; }}); }})
      .then(function(out) {{
        if (out.ok) {{ form.style.display = "none"; res.textContent = "Recibida. Gracias — la revisamos y la añadimos al archivo del pueblo."; }}
        else {{ res.textContent = out.body.error || "No se pudo enviar."; btn.disabled = false; btn.textContent = "Enviar la foto"; }}
      }})
      .catch(function() {{ res.textContent = "Elige una foto y vuelve a intentarlo."; btn.disabled = false; btn.textContent = "Enviar la foto"; }});
  }});
}})();
</script>"""
    return shell("Compartir una foto antigua — El Terracampino", body, depth=0, ruta="archivo-enviar.html",
                 desc="Comparte fotos antiguas de tu pueblo con el archivo fotográfico de El Terracampino.")


def render_gente(built: list[dict], blog_articulos: list[dict]) -> str:
    """Serie 'Gente de Campos': perfiles de personas reales de la comarca.

    Los perfiles NO se generan solos: son de personas reales, con sus palabras
    reales, y se escriben a partir de una entrevista o unas notas de verdad
    (ver docs/ideas-mundo.md). Esta página presenta la serie, lista los perfiles
    ya publicados (artículos de blog con tema 'gente') e invita a proponer
    candidatos. Mientras no haya perfiles reales, no se inventa ninguno."""
    perfiles = [a for a in blog_articulos if a.get("tema") == "gente"]
    if perfiles:
        tarjetas = "".join(f'''<a class="tc-blog-tarjeta" href="blog/{E(a["slug"])}.html">
      {f'<img src="assets/blog/{E(a["slug"])}.jpg" alt="" loading="lazy">' if a.get("tiene_imagen") else ""}
      <span class="tc-news-titular">{E(a["titular"])}</span>
      <span class="tc-news-entradilla">{E(a["entradilla"])}</span>
    </a>''' for a in perfiles)
        lista = f'<div class="tc-blog-grid">{tarjetas}</div>'
    else:
        lista = ('<p class="tc-pieza-cuerpo">Todavía no hay perfiles publicados. El primero está por llegar: '
                 'si conoces a alguien de la comarca cuya historia merezca contarse, dínoslo.</p>')
    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-tinta-tierra);">La comarca</span>
  <h1>Gente de Campos</h1>
  <p class="tc-articulo-entradilla">El último pastor, la panadera de toda la vida, el que se fue a la ciudad y
  volvió, la maestra que conoció a varias generaciones. Retratos de personas de carne y hueso de Tierra de
  Campos, contados con sus propias palabras.</p>
  {lista}
  <div class="tc-card" style="margin-top:var(--tc-space-3);">
    <h3 style="margin-top:0;">¿Conoces a alguien que merezca un reportaje?</h3>
    <p class="tc-pieza-cuerpo">Un oficio que se pierde, una vida que da para una historia, alguien a quien el
    pueblo entero conoce. Propónnoslo y vamos a conocerlo.</p>
    <p><a class="tc-button" href="https://wa.me/34695645395" target="_blank" rel="noopener">Proponer por WhatsApp</a></p>
  </div>
  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Gente de Campos — El Terracampino", body, depth=0, ruta="gente.html",
                 desc="Retratos de personas de los pueblos de Tierra de Campos, contados con sus propias palabras.")


def escribir_resumen_dia(built: list[dict], feed: list[dict], blog_articulos: list[dict],
                          avisos: list[dict], hoy: date) -> None:
    """Deja en data/boletin_hoy.json lo publicable del día, para que
    scripts/boletin_telegram.py componga el boletín sin repetir el trabajo del
    build (scrapers + IA). Solo escribe datos: no envía nada.

    Se guardan los titulares y entradillas YA redactados y revisados por la
    cadena de redactor.py — el boletín no vuelve a pasar nada por la IA, así que
    no puede introducir texto nuevo ni inventar."""
    r = resumen_tiempo(built)

    # Una misma resolución del BOCyL puede afectar a varios municipios y aparece
    # UNA VEZ POR CADA UNO en el feed. Sin agrupar, el boletín repetía cinco
    # veces seguidas el anuncio de la línea de 132 kV: de 8 "noticias", 3
    # distintas.
    por_hash: dict[str, dict] = {}
    for d in feed:
        e = por_hash.get(d["hash"])
        if e:
            if d.get("municipality_name") and d["municipality_name"] not in e["municipios"]:
                e["municipios"].append(d["municipality_name"])
        else:
            por_hash[d["hash"]] = {"doc": d,
                                   "municipios": [d["municipality_name"]] if d.get("municipality_name") else []}

    # Lo NUEVO primero. Antes esto se ordenaba por relevancia, que puntúa por
    # palabras clave y NO mira la fecha: un anuncio jugoso de hace semanas ganaba
    # siempre, así que el boletín mandaba día tras día las mismas noticias en vez
    # de las últimas. La relevancia queda solo para desempatar dentro del día.
    ordenadas = sorted(por_hash.values(),
                       key=lambda e: (e["doc"].get("published_at") or "", relevancia(e["doc"])),
                       reverse=True)
    # Tope por pueblo: una web municipal que publica cinco cosas el mismo día
    # copaba el boletín entero (pasó con Carrión el 2026-08-05) y a un vecino de
    # Villalón le llegaba un boletín sobre otro pueblo. Es un periódico comarcal:
    # mejor repartir.
    MAX_POR_PUEBLO = 2
    por_pueblo: dict[str, int] = {}
    seleccion = []
    for e in ordenadas:
        clave = e["municipios"][0] if len(e["municipios"]) == 1 else "_comarcal"
        if clave != "_comarcal" and por_pueblo.get(clave, 0) >= MAX_POR_PUEBLO:
            continue
        por_pueblo[clave] = por_pueblo.get(clave, 0) + 1
        seleccion.append(e)
        if len(seleccion) >= 8:
            break

    noticias = []
    for e in seleccion:
        d = e["doc"]
        red = redactar(d)
        munis = e["municipios"]
        if len(munis) > 2:
            donde = f"{len(munis)} pueblos de la comarca"
        else:
            donde = " y ".join(munis)
        noticias.append({
            "hash": d["hash"],
            "titular": red["titular"],
            "municipio": donde,
            "fecha": d.get("published_at", ""),
            "fuente": fuente_label(d),
            "url": url_publica(articulo_path(d)) if red.get("cuerpo") else url_segura(d.get("url_original", "")),
        })
    datos = {
        "fecha": hoy.isoformat(),
        "tiempo": r,
        "avisos": [{"nivel": a.get("nivel"), "zona": a.get("zona"),
                    "fenomeno": a.get("fenomeno", "")} for a in avisos],
        "noticias": noticias,
        "investigaciones": [
            {"titular": a["titular"], "url": url_publica(f"blog/{a['slug']}"), "fecha": a.get("fecha", "")}
            for a in blog_articulos[:3]
        ],
    }
    ruta = ROOT / "data" / "boletin_hoy.json"
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"  resumen del día para el boletín: {len(noticias)} noticias, "
          f"{len(datos['avisos'])} avisos")


def bloque_acompanar(depth: int) -> str:
    """Bloque compacto de "Acompañar" para la ficha de cada municipio.

    Por qué está aquí y no solo en su sección: la persona mayor y sola no nos
    lee en el móvil; nos leen sus hijos, que se fueron, y sus vecinos. A esos
    los tenemos en la ficha de su pueblo —la página más visitada del sitio—, no
    en un enlace del menú que no tienen motivo para pulsar. El papel del
    periódico aquí es armar a quien lo tiene cerca (docs/acompanar.md).

    LÍNEA ROJA, igual que en la sección: aquí no se dice nunca que nadie viva
    solo, ni se nombra a ninguna persona. Solo teléfonos verificados y qué
    puede hacer quien lea esto."""
    up = "../" * depth
    # Cada teléfono va con su nombre en una sola pieza, para que al partir
    # línea en el móvil nunca quede un número separado de a quién llama.
    telefonos = "".join(
        f'<span class="tc-acompanar-mini-tel"><a href="tel:{r["tel_href"]}">{E(r["tel"])}</a>'
        f' <span>{E(r["nombre"])}</span></span>'
        for r in TELEFONOS_ACOMPANAR
    )
    # Sin tc-side-block a propósito: esa clase pone los h3 en mayúsculas de
    # etiqueta, y aquí la pregunta tiene que leerse como una frase, no un rótulo.
    return f"""<section class="tc-acompanar-mini">
  <span class="tc-section-label" style="color:var(--tc-verde-regadio);">Acompañar</span>
  <h3>¿Tienes cerca a alguien que pasa mucho tiempo solo?</h3>
  <p style="margin:0 0 .6rem; font-size:.92rem;">Una llamada corta también acompaña. Y si hace falta más,
  estos teléfonos son gratuitos y al otro lado hay alguien que escucha:</p>
  <p class="tc-acompanar-mini-tels">{telefonos}</p>
  <p style="margin:.6rem 0 0; font-size:.85rem; color:var(--tc-texto-secundario);">Para la teleasistencia o la
  ayuda a domicilio, pregunta en el ayuntamiento por los Servicios Sociales (CEAS) de la zona.
  <a href="{up}acompanar.html">Más, en Acompañar</a> · <a href="{up}acompanar-hoja.html">hoja para imprimir y colgar en el pueblo</a>.</p>
</section>"""


def render_acompanar() -> str:
    """Sección "Acompañar" (Fase 1) — servicio público contra la soledad no
    deseada de los mayores. Ver docs/acompanar.md.

    LÍNEA ROJA: esta sección NUNCA publica que una persona concreta vive sola
    ni datos personales de nadie. Solo recursos verificados a los que llamar,
    dónde encontrarse, y cómo puede ayudar quien tiene cerca a alguien solo.
    Todos los teléfonos están verificados (Cruz Roja, Teléfono de la Esperanza,
    112) — antes de tocar un número, re-verificar."""
    # Tarjetas de "a quién llamar": teléfonos verificados (TELEFONOS_ACOMPANAR,
    # fuente única). tel: para que en el móvil se pueda llamar con un toque.
    tarjetas = "".join(f"""<div class="tc-card tc-acompanar-tarjeta">
    <h3 style="margin-top:0;">{E(r['nombre'])}</h3>
    <p class="tc-acompanar-tel"><a href="tel:{r['tel_href']}">{E(r['tel'])}</a></p>
    <p class="tc-acompanar-coste">{E(r['coste'])}</p>
    <p class="tc-pieza-cuerpo">{E(r['desc'])}</p>
  </div>""" for r in TELEFONOS_ACOMPANAR)

    body = f"""<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-verde-regadio);">Acompañar</span>
  <h1>No estás solo. No estás sola.</h1>
  <p class="tc-articulo-entradilla">En nuestros pueblos hay mucha gente mayor que vive sola. La soledad no
  se cuenta en el periódico, pero sí podemos poner a mano los teléfonos donde escuchan, recordar dónde
  encontrarse con otros, y pedirte —si tienes cerca a alguien solo— que le eches una mano. Se hace entre todos.</p>

  <h2 class="tc-blog-subtitulo">¿A quién llamar?</h2>
  <p class="tc-pieza-cuerpo">Teléfonos de verdad, gratuitos, donde hay alguien al otro lado. Llamar no es molestar.</p>
  <div class="tc-acompanar-grid">{tarjetas}</div>

  <h2 class="tc-blog-subtitulo">La ayuda pública, tu ayuntamiento</h2>
  <p class="tc-pieza-cuerpo">La puerta de entrada a la teleasistencia, la ayuda a domicilio y los programas
  contra la soledad (como <strong>«Siempre Acompañados»</strong> de la Junta de Castilla y León) son los
  <strong>Servicios Sociales</strong> de tu zona. Pregunta en tu ayuntamiento por el <strong>CEAS</strong> que
  te corresponde: te explican qué hay y cómo pedirlo. Es un derecho, no un favor.</p>

  <h2 class="tc-blog-subtitulo">¿Tienes cerca a alguien que pasa mucho tiempo solo?</h2>
  <p class="tc-pieza-cuerpo">Casi siempre, lo que más ayuda no es un servicio: es un vecino. Si conoces a
  alguien mayor que vive solo —un padre, una madre que se quedó, el vecino del final de la calle—:</p>
  <ul class="tc-links-list">
    <li>Llámale hoy, aunque sea un momento. Una llamada corta también acompaña.</li>
    <li>Pásate a verle, o dile a quién puede llamar si un día se encuentra mal.</li>
    <li>Si hay actividades en el pueblo (el hogar, una merienda, misa, el mercado), anímale a ir y, si puedes, llévale.</li>
    <li>Si ves que algo va mal —no come, está muy decaído, no sale—, avisa a los Servicios Sociales del ayuntamiento.</li>
  </ul>

  <h2 class="tc-blog-subtitulo">Dónde encontrarse</h2>
  <p class="tc-pieza-cuerpo">Queremos ir armando, pueblo a pueblo, la agenda de dónde y cuándo se junta la
  gente: el hogar del jubilado, las actividades de la Diputación, las meriendas, el mercado. Si en tu pueblo
  hay algo así y quieres que lo publiquemos para que nadie se quede sin enterarse,
  <a href="chivatazo.html">cuéntanoslo aquí</a>.</p>

  <div class="tc-card" style="margin-top:var(--tc-space-3);">
    <h3 style="margin-top:0;">Una hoja para colgar en el pueblo</h3>
    <p class="tc-pieza-cuerpo">No todo el mundo está en el móvil. Hemos preparado una hoja con estos teléfonos,
    en letra grande, para imprimir y colgar donde pueda verla quien lo necesite: la farmacia, el consultorio,
    el hogar del jubilado, la iglesia, el ayuntamiento.</p>
    <p><a class="tc-button" href="acompanar-hoja.html">Ver e imprimir la hoja</a></p>
  </div>

  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Acompañar — El Terracampino", body, depth=0, ruta="acompanar.html",
                 desc="Teléfonos y recursos contra la soledad de los mayores en Tierra de Campos: a quién llamar y cómo ayudar a quien tienes cerca.")


def render_acompanar_hoja() -> str:
    """Hoja A4 imprimible con los teléfonos, en letra grande, para colgar en
    farmacias, consultorios, hogares del jubilado, iglesias. Página autónoma
    (no usa shell): pensada para imprimirse limpia, no para navegar. Ver
    docs/acompanar.md. Los teléfonos salen de TELEFONOS_ACOMPANAR, la misma
    fuente que la web: aquí no se escribe ningún número a mano."""
    # En la hoja manda primero el teléfono de escuchar —es a quien va dirigida—
    # y el 112 al final, en otro color. La web los ordena al revés.
    escucha = [r for r in TELEFONOS_ACOMPANAR if not r["emergencia"]]
    escucha.sort(key=lambda r: "24 horas" not in r["coste_hoja"])  # el de 24 h, primero
    bloques_tel = "\n\n".join(
        f"""<div class="tel-bloque{' emerg' if r['emergencia'] else ''}">
    <p class="tel-nombre">{E(r['nombre_hoja'])}</p>
    <p class="tel-num">{E(r['tel'])}</p>
    <p class="tel-cost">{E(r['coste_hoja'])}</p>
  </div>"""
        for r in escucha + [r for r in TELEFONOS_ACOMPANAR if r["emergencia"]]
    )
    # .replace en vez de f-string: el bloque lleva CSS con llaves y convertirlo
    # en f-string obligaría a duplicarlas todas.
    return """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Si te sientes solo, llama — El Terracampino</title>
<link rel="icon" href="/assets/favicon-32.png" type="image/png" sizes="32x32">
<style>
  :root { --verde:#5F7C52; --tinta:#131313; --terr:#A65F2A; }
  * { box-sizing:border-box; }
  body { font-family: Georgia,'PT Serif',serif; color:var(--tinta); background:#fff; margin:0; padding:2.5rem; line-height:1.35; }
  .hoja { max-width: 800px; margin:0 auto; }
  h1 { font-size: 2.6rem; line-height:1.15; margin:0 0 .3em; }
  .sub { font-size:1.35rem; margin:0 0 1.6rem; }
  .tel-bloque { border:3px solid var(--verde); border-radius:14px; padding:1.1rem 1.4rem; margin:0 0 1.1rem; }
  .tel-nombre { font-size:1.3rem; font-weight:bold; margin:0 0 .1em; }
  .tel-num { font-size:2.7rem; font-weight:bold; letter-spacing:.02em; margin:.1em 0; font-family:Arial,Helvetica,sans-serif; }
  .tel-cost { font-size:1.1rem; color:#444; margin:0; }
  .emerg { border-color:var(--terr); }
  .pie { margin-top:1.8rem; font-size:1.05rem; color:#333; border-top:1px solid #ccc; padding-top:1rem; }
  .pie strong { color:var(--verde); }
  .volver { font-family:Arial,sans-serif; font-size:.95rem; }
  @media print {
    body { padding:1.2cm; }
    .no-print { display:none; }
    .tel-bloque { break-inside:avoid; }
  }
</style>
</head>
<body>
<div class="hoja">
  <p class="no-print volver"><a href="acompanar.html">← Volver</a> ·
  <button type="button" onclick="window.print()" style="font:inherit; padding:6px 12px; min-height:44px; cursor:pointer;">Imprimir esta hoja</button>
  y cuélgala donde pueda verla quien la necesite.</p>
  <h1>¿Te sientes solo?<br>No estás solo.</h1>
  <p class="sub">Llamar es gratis. Al otro lado hay alguien que escucha.</p>

  {bloques_tel}

  <p class="pie">Y para la teleasistencia o la ayuda a domicilio, pregunta en tu <strong>ayuntamiento</strong>
  por los Servicios Sociales (CEAS) de tu zona.</p>
  <p class="pie" style="border:0;padding-top:.3rem;"><strong>El Terracampino</strong> · el periódico de los pueblos de Tierra de Campos · elterracampino.es</p>
</div>
</body>
</html>
""".replace("{bloques_tel}", bloques_tel)


def _qr_svg(url: str) -> str:
    """QR en SVG, escalable por CSS (viewBox, sin tamaño fijo). Corrección de
    errores media: aguanta una esquina doblada o una mancha en el cartel."""
    import segno
    return segno.make(url, error="m").svg_inline(scale=1, omitsize=True, dark="#131313", border=2)


def _patrocinio_cartel(m: dict) -> str:
    a = patrocinador_de(m["slug"])
    if not a:
        return ""
    return (f'<p class="patrocinio">Este cartel llega a {E(m["name"])} con la colaboración de '
            f'<strong>{E(a["nombre"])}</strong>.</p>')


def render_cartel(m: dict) -> str:
    """Cartel A4 imprimible de un pueblo, con un QR a su ficha, para colgar en
    el bar, la farmacia, el consultorio o el tablón del ayuntamiento. Es la
    herramienta de la salida al mercado "lectores primero" (ver docs/mercado.md):
    en estos pueblos mucha gente no busca un periódico en internet, pero sí
    apunta el móvil a un cartel que lleva el nombre de su pueblo.

    El QR lleva utm_source=cartel y el pueblo en utm_campaign: así Vercel
    Analytics distingue quién entra por el cartel de cada pueblo. La URL impresa
    va sin ellos, para que se pueda teclear.

    Página autónoma, sin shell(): está pensada para imprimirse limpia."""
    url = url_publica(f"municipio/{m['slug']}.html")
    url_corta = url.replace("https://www.", "")
    nombre = E(m["name"])
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="robots" content="noindex">
<title>Cartel de {nombre} — El Terracampino</title>
<link rel="icon" href="../assets/favicon-32.png" type="image/png" sizes="32x32">
<style>
  @page {{ size: A4; margin: 14mm; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: Georgia, 'PT Serif', serif; color: #131313; background: #fff; }}
  .hoja {{ max-width: 182mm; min-height: 269mm; margin: 0 auto; padding: 10mm 0; display: flex; flex-direction: column; gap: 9mm; }}
  .marca {{ display: flex; align-items: center; gap: 12px; border-bottom: 3px solid #131313; padding-bottom: 6mm; }}
  .marca img {{ height: 22mm; width: auto; }}
  .marca span {{ font-family: Arial, Helvetica, sans-serif; font-size: 11pt; letter-spacing: .14em; text-transform: uppercase; color: #1F3F5C; }}
  h1 {{ margin: 0; font-size: 40pt; line-height: 1.05; }}
  .pueblo {{ color: #A65F2A; }}
  .sub {{ margin: 0; font-size: 17pt; line-height: 1.35; }}
  .qr {{ display: flex; align-items: center; gap: 9mm; border: 2px solid #131313; padding: 7mm; }}
  .qr svg {{ width: 80mm; height: 80mm; flex: 0 0 auto; }}
  .qr-txt {{ font-family: Arial, Helvetica, sans-serif; font-size: 15pt; line-height: 1.4; }}
  .qr-txt strong {{ display: block; font-size: 19pt; margin-bottom: 3mm; }}
  .url {{ font-family: 'Courier New', monospace; font-size: 13pt; margin-top: 4mm; display: block; }}
  .pie {{ font-family: Arial, Helvetica, sans-serif; font-size: 12.5pt; line-height: 1.45; border-top: 1px solid #ccc; padding-top: 5mm; margin: auto 0 0; }}
  .patrocinio {{ font-family: Arial, Helvetica, sans-serif; font-size: 12pt; margin: 0; color: #444; }}
  .volver {{ font-family: Arial, sans-serif; font-size: 11pt; }}
  .volver button {{ font: inherit; padding: 8px 14px; min-height: 44px; cursor: pointer; }}
  @media print {{ .volver {{ display: none; }} .hoja {{ padding: 0; min-height: 267mm; }} }}
</style>
</head>
<body>
<div class="hoja">
  <p class="volver"><a href="../carteles.html">← Todos los carteles</a> ·
  <button type="button" onclick="window.print()">Imprimir este cartel</button></p>
  <div class="marca"><img src="../{LOGO_RUTA}" alt=""><span>El Terracampino · el periódico de los pueblos</span></div>
  <h1>Lo que pasa en <span class="pueblo">{nombre}</span>, cada día</h1>
  <p class="sub">El tiempo, los plenos del ayuntamiento, las ayudas, las fiestas y las noticias del pueblo. Gratis y sin registrarse.</p>
  <div class="qr">
    {_qr_svg(url + "?utm_source=cartel&utm_medium=qr&utm_campaign=" + m["slug"])}
    <div class="qr-txt"><strong>Apunta aquí con la cámara del móvil</strong>
    Se abre sola la página de {nombre}.
    <span class="url">{E(url_corta).replace("/", "/<wbr>")}</span></div>
  </div>
  {_patrocinio_cartel(m)}
  <p class="pie">También en Facebook, Instagram y Telegram: busca <strong>El Terracampino</strong>. ¿Sabes algo que debería contarse? Escríbenos desde la web.</p>
</div>
</body>
</html>
"""


def render_carteles(built: list[dict]) -> str:
    """Índice de carteles: uno por pueblo, para imprimir y repartir."""
    filas = "".join(
        f'<li><a href="cartel/{E(m["slug"])}.html">{E(m["name"])}</a> '
        f'<span class="tc-agenda-pueblo">{E(m.get("province", ""))}</span></li>'
        for m in sorted(built, key=lambda m: strip_accents(m["name"]).lower()))
    body = f"""<article class="tc-wrap tc-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label">Para repartir</span>
  <h1>Carteles para cada pueblo</h1>
  <p class="tc-articulo-entradilla">Un cartel por pueblo, en A4, con un código QR que abre directamente
  la página de ese pueblo. Para colgar en el bar, la farmacia, el consultorio, la tienda o el tablón del
  ayuntamiento: donde la gente se para y mira.</p>
  <ul class="tc-links-list">{filas}</ul>
</div></article>"""
    return shell("Carteles para cada pueblo — El Terracampino", body, depth=0, ruta="carteles.html",
                 desc="Carteles imprimibles con código QR para cada pueblo de Tierra de Campos.")


def render_aviso_legal() -> str:
    """Aviso legal / titularidad del medio (LSSI-CE art. 10). Deja constancia de
    quién es la propietaria del periódico y quién lo desarrolla y mantiene. No se
    publica ningún DNI personal: la propietaria figura por nombre (es lo que exige
    la ley para el titular) y la empresa de desarrollo con su CIF, que sí es un
    identificador público de sociedad."""
    body = """<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">Información legal</span>
  <h1>Aviso legal</h1>
  <p class="tc-articulo-entradilla">Quién es responsable de El Terracampino y quién lo ha construido, en cumplimiento del artículo 10 de la Ley 34/2002 de Servicios de la Sociedad de la Información (LSSI-CE).</p>

  <h2 class="tc-blog-subtitulo">Titularidad del medio</h2>
  <p class="tc-articulo-parrafo">El Terracampino (elterracampino.es) es un medio de comunicación digital propiedad de <strong>María Vega Blanco</strong>, responsable de su línea editorial y de los contenidos publicados.</p>

  <h2 class="tc-blog-subtitulo">Desarrollo y mantenimiento técnico</h2>
  <p class="tc-articulo-parrafo">El diseño, desarrollo y mantenimiento técnico del sitio corre a cargo de <strong>Naraya Services Cloud Consulting, S.L.</strong>, con los siguientes datos identificativos:</p>
  <ul class="tc-links-list">
    <li>Denominación social: Naraya Services Cloud Consulting, S.L.</li>
    <li>NIF: B-42792101</li>
    <li>Domicilio: Calle Real 212 B, Villaobispo de las Regueras, 24193 Villaquilambre (León), España.</li>
    <li>Actividad (CNAE 7020): otras actividades de consultoría de gestión empresarial.</li>
  </ul>

  <h2 class="tc-blog-subtitulo">Contacto</h2>
  <p class="tc-articulo-parrafo">Para cualquier consulta, corrección o solicitud relacionada con los contenidos puedes escribirnos por WhatsApp al <a href="https://wa.me/34695645395" target="_blank" rel="noopener">695 645 395</a> o a través del <a href="chivatazo.html">formulario de contacto</a>.</p>

  <h2 class="tc-blog-subtitulo" id="privacidad">Privacidad: qué datos recogemos y para qué</h2>
  <p class="tc-articulo-parrafo">Responsable del tratamiento: <strong>María Vega Blanco</strong> (ver arriba).
  Solo pedimos datos cuando tú decides enviarlos, y siempre para lo mínimo:</p>
  <ul class="tc-links-list">
    <li><strong>Newsletter</strong>: tu correo, para mandarte el boletín. Base legal: tu consentimiento, que
    confirmas pinchando el enlace del primer correo. Se gestiona con MailerLite. Puedes darte de baja desde
    cualquier envío, y con eso se borra.</li>
    <li><strong>Esquelas</strong>: el nombre de la persona fallecida y los datos del aviso, más un teléfono o
    correo de contacto que usamos <em>solo</em> para verificar contigo que el aviso es real. El contacto no se
    publica nunca. Base legal: tu consentimiento al enviarlo.</li>
    <li><strong>Archivo de fotos</strong>: la foto, su descripción y el nombre de quien la aporta, que sí se
    publica como crédito de autoría (por eso te lo pedimos).</li>
    <li><strong>Chivatazos</strong>: solo el texto y el pueblo. No pedimos identidad.</li>
    <li><strong>Visitas</strong>: una medición agregada de páginas vistas (Vercel Analytics), sin perfiles ni
    seguimiento entre webs.</li>
  </ul>
  <p class="tc-articulo-parrafo">Lo que nos envías se guarda en almacenamiento privado (Supabase) y no se
  cede a terceros ni se usa con fines comerciales. Puedes pedirnos acceder, corregir o borrar tus datos —o
  retirar tu consentimiento— escribiendo por
  <a href="https://wa.me/34695645395" target="_blank" rel="noopener">WhatsApp al 695 645 395</a>;
  atendemos la petición sin más trámite. Si no quedas conforme, puedes reclamar ante la Agencia Española de
  Protección de Datos (aepd.es).</p>

  <h2 class="tc-blog-subtitulo">Sobre los contenidos</h2>
  <p class="tc-articulo-parrafo">Este medio resume y enlaza información pública procedente de fuentes oficiales y abiertas (boletines oficiales, portales de transparencia, organismos públicos). Los resúmenes no sustituyen al documento original: ante cualquier trámite, plazo, ayuda o acuerdo municipal, consulta siempre la fuente oficial enlazada. Si detectas un error, dínoslo y lo corregimos.</p>

  <p class="tc-item-meta"><a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Aviso legal — El Terracampino", body, depth=0, ruta="aviso-legal.html",
                 desc="Titularidad de El Terracampino: propiedad de María Vega Blanco, desarrollado por Naraya Services Cloud Consulting S.L.")


def render_subvenciones() -> str:
    """Publicidad obligatoria de la ayuda de autoempleo (Anexo I de la convocatoria
    de 2026). El texto del recuadro reproduce el cartel oficial tal cual. A
    propósito NO se publica el importe (no consta en la documentación del
    proyecto), ni el número de expediente, DNI, domicilio o cuentas, que sí
    aparecen en los papeles de la solicitud."""
    body = """<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">Transparencia</span>
  <h1>Ayudas públicas recibidas</h1>
  <p class="tc-articulo-entradilla">El Terracampino ha recibido una subvención pública para el inicio de la actividad. Aquí explicamos cuál es, quién la concede y para qué sirve.</p>

  <div class="tc-subvencion-cartel">
    <div class="tc-subvencion-logos">
      <img src="assets/ayudas/ministerio-trabajo-sepe.jpg" alt="Ministerio de Trabajo y Economía Social · Servicio Público de Empleo Estatal (SEPE)" width="465" height="135">
      <img src="assets/ayudas/junta-castilla-y-leon.png" alt="Junta de Castilla y León" width="214" height="119">
    </div>
    <p class="tc-subvencion-anexo">Anexo I</p>
    <p class="tc-subvencion-titulo">Fomento del autoempleo en Castilla y León, para el año 2026</p>
    <div class="tc-subvencion-recuadro">
      <p>Esta actividad económica ha sido subvencionada al amparo de la Orden IEM/757/2025, de 10 de julio, de la Consejería de Industria, Comercio y Empleo, por la que se establecen las bases reguladoras de las subvenciones destinadas a fomentar el autoempleo, en la Comunidad de Castilla y León.</p>
      <p><strong><u>Objetivo</u>:</strong> Conseguir un empleo y formación de calidad.</p>
    </div>
  </div>

  <h2 class="tc-blog-subtitulo">Qué es esta ayuda</h2>
  <p class="tc-articulo-parrafo">Es una subvención del programa de <strong>Fomento del autoempleo en la Comunidad de Castilla y León</strong>, pensada para que personas que se dan de alta como trabajadoras autónomas puedan poner en marcha su propio negocio. La beneficiaria es la titular de El Terracampino, <strong>María Vega Blanco</strong>, por la puesta en marcha del periódico como actividad por cuenta propia.</p>

  <h2 class="tc-blog-subtitulo">Quién la concede</h2>
  <ul class="tc-links-list">
    <li><strong>Convocatoria</strong>: Resolución de 1 de julio de 2026, del Servicio Público de Empleo de Castilla y León (ECYL), publicada en el BOCyL n.º 128, de 6 de julio de 2026.</li>
    <li><strong>Bases reguladoras</strong>: Orden IEM/757/2025, de 10 de julio, de la Consejería de Industria, Comercio y Empleo de la Junta de Castilla y León.</li>
    <li><strong>Financiación</strong>: Junta de Castilla y León y Ministerio de Trabajo y Economía Social, a través del Servicio Público de Empleo Estatal (SEPE).</li>
  </ul>
  <p class="tc-articulo-parrafo">Más información sobre el programa en la web del <a href="https://empleo.jcyl.es/" target="_blank" rel="noopener">Servicio Público de Empleo de Castilla y León</a>.</p>

  <h2 class="tc-blog-subtitulo">¿Condiciona lo que publicamos?</h2>
  <p class="tc-articulo-parrafo">No. Es una ayuda al empleo por cuenta propia, igual que la que recibe cualquier autónomo que arranca un negocio. No compra contenidos ni da a ninguna administración voz sobre la línea editorial: seguimos informando de la Junta, del Estado y de los ayuntamientos con las mismas reglas que de todo lo demás.</p>

  <p class="tc-item-meta"><a href="aviso-legal.html">Aviso legal</a> · <a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Ayudas públicas recibidas — El Terracampino", body, depth=0, ruta="subvenciones.html",
                 desc="El Terracampino ha recibido una subvención de Fomento del autoempleo en Castilla y León 2026 (Junta de Castilla y León y SEPE).")


def render_como_lo_hacemos() -> str:
    """Cómo se hace el periódico: fuentes, qué hace la IA, qué se publica sin
    que nadie lo lea y qué revisa siempre una persona.

    Existe por dos motivos. Uno, que es lo primero que pregunta un vecino o un
    periodista. Dos, el Reglamento europeo de IA (art. 50.4, aplicable desde el
    2/8/2026): quien publica texto generado con IA para informar sobre asuntos
    de interés público debe decirlo, salvo que lo revise una persona con
    responsabilidad editorial, y aquí buena parte se publica sin revisión.

    Cada afirmación describe lo que hace el código de verdad. Si cambia el
    circuito (qué se publica solo, qué se revisa), hay que cambiar esta página."""
    body = """<article class="tc-wrap tc-articulo tc-blog-articulo"><div class="tc-articulo-ancho">
  <span class="tc-section-label" style="color:var(--tc-azul-bop);">Transparencia</span>
  <h1>Cómo hacemos El Terracampino</h1>
  <p class="tc-articulo-entradilla">El Terracampino se escribe con ayuda de inteligencia artificial a partir de documentos públicos. Aquí contamos de dónde sale la información, qué hace la IA, qué revisa una persona y cómo avisarnos de un error.</p>

  <h2 class="tc-blog-subtitulo">De dónde sale la información</h2>
  <ul class="tc-links-list">
    <li><strong>Boletines oficiales</strong>: el de Castilla y León (BOCyL) y el de la provincia de Valladolid.</li>
    <li><strong>Ayudas y subvenciones</strong>: la Base de Datos Nacional de Subvenciones.</li>
    <li><strong>Ayuntamientos</strong>: sus webs y, cuando el ayuntamiento nos da permiso, las actas de pleno de su sede electrónica.</li>
    <li><strong>El tiempo</strong>: la previsión de Open-Meteo y los avisos de la AEMET.</li>
    <li><strong>Campo y datos</strong>: los precios de la Lonja de Valladolid y Palencia, el estado de los embalses y el paro registrado del SEPE.</li>
    <li><strong>Fútbol</strong>: resultados y clasificaciones de las ligas regionales.</li>
    <li><strong>Otros medios</strong>: cuando un medio publica algo de un pueblo de la comarca, podemos contarlo con nuestras palabras, citando y enlazando a quien lo publicó primero. No copiamos su texto.</li>
    <li><strong>Los vecinos</strong>: los avisos, las fotos y las esquelas que nos mandáis.</li>
  </ul>
  <p class="tc-articulo-parrafo">Cada pieza enlaza el documento original. Nuestro resumen no lo sustituye: ante un plazo, un trámite o una ayuda, lo que vale es el documento oficial.</p>

  <h2 class="tc-blog-subtitulo">Qué hace la inteligencia artificial</h2>
  <p class="tc-articulo-parrafo">Usamos modelos de IA (Claude, de la empresa Anthropic) para convertir esos documentos en texto que se entienda: resumir un pleno, explicar una ayuda, contar el parte del tiempo o redactar reportajes con datos públicos. Trabajan con reglas fijas:</p>
  <ul class="tc-links-list">
    <li>No inventar personas, declaraciones ni datos. Si un dato no es fiable, se deja fuera.</li>
    <li>Citar siempre la fuente y enlazar el original.</li>
    <li>Si la IA no está disponible, el texto sale de plantillas a partir de los datos, sin redacción libre.</li>
  </ul>
  <p class="tc-articulo-parrafo">Las ilustraciones de los reportajes también están hechas con IA (de la empresa OpenAI) y así se indica debajo de cada una: no son fotografías. Las fotos de vecinos y del archivo sí son reales.</p>

  <h2 class="tc-blog-subtitulo">Qué se publica solo y qué revisa una persona</h2>
  <p class="tc-articulo-parrafo">Para contar lo de 63 pueblos cada día, buena parte se publica de forma automática, sin que nadie lo lea antes:</p>
  <ul class="tc-links-list">
    <li>el tiempo, los resúmenes de boletines, ayudas y plenos, el fútbol y los precios del campo;</li>
    <li>hasta dos noticias al día a partir de lo que publican otros medios. Nunca de sucesos, fallecimientos, menores ni personas vulnerables: un filtro las descarta antes, y si el filtro falla, no se publica nada;</li>
    <li>los reportajes de investigación que prepara el sistema cada semana esperan 48 horas antes de salir, para que podamos revisarlos o pararlos.</li>
  </ul>
  <p class="tc-articulo-parrafo">Lo que <strong>siempre</strong> revisa una persona, uno a uno, antes de publicarlo:</p>
  <ul class="tc-links-list">
    <li>las esquelas;</li>
    <li>las fotos y documentos que nos mandáis para el archivo;</li>
    <li>los avisos que nos hacéis llegar.</li>
  </ul>
  <p class="tc-articulo-parrafo">Los comentarios los filtra una IA; si no puede evaluar uno, no se publica. Y hay cosas que no publicamos nunca, ni a mano ni de forma automática: que una persona concreta vive sola, o listas de mayores que viven solos.</p>

  <h2 class="tc-blog-subtitulo">Si ves un error</h2>
  <p class="tc-articulo-parrafo">La IA se equivoca, y nosotros también. Si algo está mal, escríbenos desde <a href="chivatazo.html">¿Sabes algo? Cuéntanoslo</a> con el enlace a la página. Lo revisamos y, si hay un error, lo corregimos.</p>

  <h2 class="tc-blog-subtitulo">Quién está detrás</h2>
  <p class="tc-articulo-parrafo">El Terracampino es un medio propiedad de María Vega Blanco. Los patrocinios van marcados como «Publicidad» y no deciden qué se cuenta. Las ayudas públicas que hemos recibido están en <a href="subvenciones.html">Ayudas públicas recibidas</a>.</p>

  <p class="tc-item-meta"><a href="aviso-legal.html">Aviso legal</a> · <a href="index.html">← Volver a portada</a></p>
</div></article>"""
    return shell("Cómo hacemos El Terracampino", body, depth=0, ruta="como-lo-hacemos.html",
                 desc="De dónde sale la información de El Terracampino, qué hace la inteligencia artificial, qué revisa una persona y cómo avisar de un error.")


def render_404() -> str:
    """Página de error 404. NO puede usar shell() (que resuelve assets con
    rutas relativas tipo '../assets/...' según la profundidad de la página):
    Vercel sirve este mismo fichero para cualquier ruta rota, a cualquier
    profundidad, así que el navegador resuelve las rutas relativas contra la
    URL que el visitante pidió, no contra donde vive 404.html realmente.
    Hacen falta rutas absolutas ('/assets/...')."""
    return """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Página no encontrada — El Terracampino</title>
<link rel="icon" href="/assets/favicon-32.png" type="image/png" sizes="32x32">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=PT+Serif:wght@400;700&family=Atkinson+Hyperlegible:wght@400;700&family=IBM+Plex+Mono:wght@400;500&display=swap" rel="stylesheet">
<link rel="stylesheet" href="/assets/brand-tokens.css">
<link rel="stylesheet" href="/assets/site.css">
</head>
<body>
<section class="tc-muni-hero"><div class="tc-wrap">
  <span class="tc-section-label">Vaya</span>
  <h1>Esta página no existe</h1>
  <p style="margin:8px 0 0;">El enlace puede estar mal escrito, o la página ya no está aquí.</p>
  <p style="margin-top:18px;">
    <a class="tc-button" href="/">Portada</a>
    <a class="tc-button tc-button--ghost" href="/index.html#pueblos">Elige tu pueblo</a>
  </p>
  <!-- Sin el menú de siempre, esta página dejaba al visitante en un callejón con
       dos salidas en vez de diez. Rutas absolutas porque Vercel sirve este mismo
       fichero para cualquier ruta rota, a cualquier profundidad. -->
  <p style="margin-top:22px; font-size:.95rem;">O ve directamente a:
    <a href="/esquelas.html">Esquelas</a> ·
    <a href="/acompanar.html">Acompañar</a> ·
    <a href="/huerta.html">Huerta</a> ·
    <a href="/campo.html">El campo</a> ·
    <a href="/leyendas.html">Leyendas</a> ·
    <a href="/archivo.html">Archivo</a> ·
    <a href="/gente.html">Gente de Campos</a>
  </p>
</div></section>
</body>
</html>
"""


# --------------------------------------------------------------- build

def lonja_o_fallo(hoy: date) -> list[dict]:
    """La lonja no lanza cuando está caída: devuelve una lista vacía."""
    cots = lonja_cotizaciones(hoy)
    if not cots:
        raise ScraperError("source_unavailable", "ningún producto con cotización")
    return cots


def tiempo_de_todos(munis: list[dict]) -> dict[str, dict]:
    """{slug: {'lat','lon','weather'}} pidiendo la previsión por lotes. Lo que
    falle se queda sin 'weather' y main() lo reintenta pueblo a pueblo."""
    out: dict[str, dict] = {}
    for m in munis:
        lat, lon = m.get("lat"), m.get("lon")
        if not lat or not lon:
            # Las coordenadas de un pueblo no cambian: se buscan una sola vez.
            clave = f"{m['name']}|{m['province']}"
            geo = cache.get("coordenadas", clave)
            if not geo:
                try:
                    geo = geocode(m["name"], m["province"])
                except ScraperError as exc:
                    print(f"  aviso: sin tiempo para {m['name']} ({exc})", file=sys.stderr)
                    continue
                if not geo:
                    print(f"  aviso: sin coordenadas para {m['name']} ({m['province']}): "
                          f"su ficha sale sin el tiempo", file=sys.stderr)
                    continue
                cache.set("coordenadas", clave, list(geo))
            lat, lon = geo
        out[m["slug"]] = {"lat": float(lat), "lon": float(lon)}
    slugs = list(out)
    for slug, fc in zip(slugs, fetch_forecasts([(out[s]["lat"], out[s]["lon"]) for s in slugs])):
        nombre = next(m["name"] for m in munis if m["slug"] == slug)
        if fc:
            out[slug]["weather"] = build_article(nombre, fc)
    return out


def main() -> int:
    hoy = date.today()
    municipios = load_municipios()
    copy_assets()
    fotos_por_slug = cargar_fotos_aprobadas()
    propias_por_slug = cargar_noticias_propias()
    directorio_por_slug = cargar_directorio_servicios()
    esquelas_por_slug = cargar_esquelas()
    archivo_por_slug = cargar_archivo_fotografico()

    # Foto de cabecera con licencia libre (scripts/buscar_fotos_libres.py):
    # solo relleno honesto mientras no hay fotos de vecinos, con su autor y
    # licencia siempre visibles (obligatorio en CC-BY/CC-BY-SA). Nunca se
    # mezcla con la galería de vecinos, que sigue siendo la sección principal.
    fotos_libres_path = ROOT / "data" / "fotos_libres.json"
    fotos_libres = (json.loads(fotos_libres_path.read_text(encoding="utf-8"))
                     if fotos_libres_path.exists() else {})

    # Avisos meteorológicos y precios del cereal: ninguno de los dos es crítico
    # para el sitio, así que si fallan se sigue sin ellos (mismo criterio que
    # el resto de fuentes).
    print("· Avisos de AEMET…", flush=True)
    try:
        avisos_meteo = aemet_avisos()
    except Exception as exc:  # noqa: BLE001 — una alerta caída no tumba el build
        print(f"  aviso: sin avisos de AEMET ({exc})", file=sys.stderr)
        avisos_meteo = []
    print(f"  {len(avisos_meteo)} aviso(s) vigentes en la comarca")

    print("· Lonja de Valladolid y Palencia…", flush=True)
    try:
        cots_lonja, de_dia = cache.o_ultimo_bueno("ultimo_bueno", "lonja", lambda: lonja_o_fallo(hoy), 10)
        if de_dia:
            print(f"  aviso: lonja sin respuesta; se usan los precios guardados el {de_dia}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"  aviso: sin precios de lonja ({exc})", file=sys.stderr)
        cots_lonja = []
    print(f"  {len(cots_lonja)} productos con cotización")

    print("· Embalses del Duero…", flush=True)
    try:
        emb_datos, de_dia = cache.o_ultimo_bueno("ultimo_bueno", "embalses", situacion_embalses, 10)
        if de_dia:
            print(f"  aviso: embalses sin respuesta; se usan los datos guardados el {de_dia}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"  aviso: sin datos de embalses ({exc})", file=sys.stderr)
        emb_datos = None
    if emb_datos:
        print(f"  {len(emb_datos['sistemas'])} sistemas de riego de la comarca")

    print("· Paro registrado (SEPE)…", flush=True)
    try:
        paro_datos = paro_comarca_cacheado(hoy)
    except Exception as exc:  # noqa: BLE001
        print(f"  aviso: sin datos de paro ({exc})", file=sys.stderr)
        paro_datos = None
    if paro_datos:
        print(f"  {paro_datos['mes_nombre']} {paro_datos['anio']}: {paro_datos['total']} personas")

    print("· BOP Valladolid…", flush=True)
    try:
        anuncios = parse_sumario(fetch(SUMARIO_URL))
    except ScraperError as exc:
        print(f"  aviso: BOP no disponible ({exc}); se sigue sin anuncios", file=sys.stderr)
        anuncios = []
    print(f"  {len(anuncios)} anuncios de la comarca")

    por_muni: dict[str, list[dict]] = {}
    for a in anuncios:
        por_muni.setdefault(a["municipality_slug"], []).append(a)

    # Un pueblo tiene ficha si es piloto, si el BOP trae algo suyo, o si hemos
    # publicado una pieza propia sobre él (radar → scripts/desarrollar_pista.py).
    # Así la cobertura crece donde hay contenido, sin páginas vacías: el tiempo
    # se resuelve solo (geocode más abajo) y el BOCyL funciona para cualquiera.
    # Un pueblo que YA tuvo ficha se sigue regenerando aunque hoy no tenga
    # noticias. Si no, pasaba esto: un pueblo pequeño sale una vez en el BOP, se
    # le genera la ficha, y al día siguiente cae de la lista y su página queda
    # CONGELADA en producción — con la plantilla de aquel día, sin el tiempo y
    # sin los avisos de privacidad. Había 8 así, algunas del 12 de julio.
    # La cobertura solo crece, que es justo lo que dice el comentario de arriba.
    ya_publicados = sorted(p.stem for p in (WEB / "municipio").glob("*.html")) \
        if (WEB / "municipio").exists() else []
    slugs = list(dict.fromkeys(PILOTS + list(por_muni.keys()) + list(propias_por_slug.keys())
                               + list(esquelas_por_slug.keys()) + list(archivo_por_slug.keys())
                               + ya_publicados))

    print("· Ayudas y subvenciones (BDNS)…", flush=True)
    try:
        pilotos_nombre_slug = [(municipios[s]["name"], s) for s in PILOTS if s in municipios]
        ayudas_por_slug = fetch_ayudas(pilotos_nombre_slug)
    except ScraperError as exc:
        print(f"  aviso: BDNS no disponible ({exc}); se sigue sin ayudas", file=sys.stderr)
        ayudas_por_slug = {}
    print(f"  {sum(len(v) for v in ayudas_por_slug.values())} ayudas relevantes")

    print("· El tiempo…", flush=True)
    tiempo_por_slug = tiempo_de_todos([municipios[s] for s in slugs if s in municipios])
    print(f"  {sum(1 for t in tiempo_por_slug.values() if t.get('weather'))} pueblos con previsión")

    plenos_path = ROOT / "data" / "plenos.json"
    plenos_redactados = json.loads(plenos_path.read_text(encoding="utf-8")) if plenos_path.exists() else {}

    built = []
    for slug in slugs:
        if slug not in municipios:
            continue
        m = dict(municipios[slug])
        m.update(tiempo_por_slug.get(slug, {}))
        try:
            if m.get("lat") and m.get("lon"):
                if not m.get("weather"):  # no vino en el lote: se reintenta suelto
                    m["weather"] = weather_for(m["name"], m["lat"], m["lon"])
                # Modo ahorro (2026-11-23): el parte redactado con IA solo en
                # los 12 pueblos piloto. Los demás (~60) usan el texto que ya
                # trae weather_for: para dar temperaturas y cielo basta, y eran
                # unas 120 llamadas diarias a la IA.
                if slug in PILOTS:
                    tiempo_ia(m["weather"], hoy)
                print(f"· {m['name']}: {m['weather']['ahora']['temp']}° {m['weather']['ahora']['desc']}", flush=True)
        except ScraperError as exc:
            print(f"  aviso: sin tiempo para {m['name']} ({exc})", file=sys.stderr)
        # BOCyL: expedientes regionales que citan el municipio (cubre las 4 provincias)
        try:
            m["_bocyl"] = bocyl_docs(m["name"], slug, m["province"], bocyl_buscar(m["name"], m["province"], limit=5))
        except ScraperError as exc:
            print(f"  aviso: sin BOCyL para {m['name']} ({exc})", file=sys.stderr)
            m["_bocyl"] = []
        # Noticias municipales propias (solo pueblos con web en WordPress cubierta, ver scrapers/municipal_wp.py)
        try:
            m["_municipal"] = municipal_noticias(slug)
        except ScraperError as exc:
            print(f"  aviso: sin noticias municipales para {m['name']} ({exc})", file=sys.stderr)
            m["_municipal"] = []
        # Actas de pleno reales (solo municipios autorizados explícitamente, ver scrapers/plenos_sedelectronica.py)
        try:
            m["_plenos"] = fetch_plenos(slug)
        except ScraperError as exc:
            print(f"  aviso: sin actas de pleno para {m['name']} ({exc})", file=sys.stderr)
            m["_plenos"] = []
        # Las ya redactadas en local (scripts/traer_plenos.py) mandan: están
        # escritas, no se vuelven a pagar, y salen aunque la sede no conteste.
        redactadas = plenos_redactados.get(slug, [])
        hashes = {d["hash"] for d in redactadas}
        m["_plenos"] = redactadas + [d for d in m["_plenos"] if d["hash"] not in hashes]
        m["_ayudas"] = ayudas_por_slug.get(slug, [])
        m["_propias"] = propias_por_slug.get(slug, [])
        m["_directorio"] = directorio_por_slug.get(slug, [])
        m["_esquelas"] = esquelas_por_slug.get(slug, [])
        m["_archivo"] = archivo_por_slug.get(slug, [])
        m["_fotos"] = fotos_por_slug.get(slug, [])
        m["_foto_libre"] = fotos_libres.get(slug)
        m["_anuncios"] = por_muni.get(slug, [])
        # Marcador: último resultado y próximo partido del club local (si hay uno
        # cubierto). Futbolme cubre categorías nacionales/regionales; para las
        # ligas provinciales de aficionados se cae a siguetuliga.com — ver
        # scrapers/siguetuliga.py sobre por qué la RFCYLF oficial queda descartada.
        try:
            m["_marcador"] = marcador_for_futbolme(slug, hoy)
        except ScraperError as exc:
            print(f"  aviso: sin marcador (Futbolme) para {m['name']} ({exc})", file=sys.stderr)
            m["_marcador"] = None
        if not m["_marcador"]:
            try:
                m["_marcador"] = marcador_for_siguetuliga(slug, hoy)
            except ScraperError as exc:
                print(f"  aviso: sin marcador (siguetuliga) para {m['name']} ({exc})", file=sys.stderr)
        built.append(m)

    built.sort(key=lambda x: (-(int(x["population"]) if str(x.get("population", "")).isdigit() else 0), x["name"]))

    ayudas_comarca = ayudas_por_slug.get("comarca", [])

    # Feed de la comarca para la portada: BOP + BOCyL de todos, lo más reciente arriba.
    feed = list(anuncios) + list(ayudas_comarca)
    for m in built:
        feed.extend(m.get("_bocyl", []))
        feed.extend(m.get("_municipal", []))
        feed.extend(m.get("_plenos", []))
        feed.extend(m.get("_ayudas", []))
    feed.sort(key=lambda d: d.get("published_at") or "", reverse=True)
    feed = feed[:80]  # pool amplio; render_home elige las 7 más relevantes

    (WEB / "municipio").mkdir(parents=True, exist_ok=True)
    (WEB / "noticia").mkdir(parents=True, exist_ok=True)
    pool = pool_noticias(feed, built)
    volcar_portada(built, pool, hoy, avisos_meteo, cots_lonja, paro_datos)
    (WEB / "index.html").write_text(
        render_home(built, pool, hoy, avisos_meteo, cots_lonja, paro_datos), encoding="utf-8")
    (WEB / "datos").mkdir(parents=True, exist_ok=True)
    (WEB / "datos" / "pueblos.json").write_text(
        json.dumps(datos_pueblos(built, pool, hoy), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    (WEB / "datos" / "ultimas.json").write_text(
        json.dumps(datos_ultimas(pool), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    blog_articulos = cargar_blog_articulos()
    (WEB / "feed.xml").write_text(render_feed_rss(blog_articulos), encoding="utf-8")

    # Páginas para sitemap.xml: se van acumulando según se escribe cada
    # fichero, así el sitemap nunca puede desincronizarse de lo que hay
    # realmente en disco (nada de reconstruir la lista aparte a mano).
    (WEB / "huerta.html").write_text(render_huerta(), encoding="utf-8")
    (WEB / "chivatazo.html").write_text(render_chivatazo(built), encoding="utf-8")
    (WEB / "leyendas.html").write_text(render_leyendas(built), encoding="utf-8")
    (WEB / "campo.html").write_text(render_lonja(cots_lonja, emb_datos), encoding="utf-8")
    nombre_por_slug_built = {m["slug"]: m["name"] for m in built}
    (WEB / "esquelas.html").write_text(
        render_esquelas_pagina(esquelas_por_slug, nombre_por_slug_built, hoy), encoding="utf-8")
    (WEB / "esquela.html").write_text(render_esquela_form(built), encoding="utf-8")
    (WEB / "archivo.html").write_text(
        render_archivo_pagina(archivo_por_slug, nombre_por_slug_built), encoding="utf-8")
    (WEB / "archivo-enviar.html").write_text(render_archivo_form(built), encoding="utf-8")
    (WEB / "gente.html").write_text(render_gente(built, blog_articulos), encoding="utf-8")
    (WEB / "aviso-legal.html").write_text(render_aviso_legal(), encoding="utf-8")
    (WEB / "subvenciones.html").write_text(render_subvenciones(), encoding="utf-8")
    (WEB / "como-lo-hacemos.html").write_text(render_como_lo_hacemos(), encoding="utf-8")
    (WEB / "acompanar.html").write_text(render_acompanar(), encoding="utf-8")
    (WEB / "acompanar-hoja.html").write_text(render_acompanar_hoja(), encoding="utf-8")
    (WEB / "carteles.html").write_text(render_carteles(built), encoding="utf-8")
    (WEB / "cartel").mkdir(parents=True, exist_ok=True)
    for m in built:
        (WEB / "cartel" / f"{m['slug']}.html").write_text(render_cartel(m), encoding="utf-8")
    paginas_sitemap: list[tuple[str, str]] = [
        ("", hoy.isoformat()), ("huerta.html", hoy.isoformat()), ("chivatazo.html", hoy.isoformat()),
        ("leyendas.html", hoy.isoformat()), ("campo.html", hoy.isoformat()),
        ("esquelas.html", hoy.isoformat()), ("archivo.html", hoy.isoformat()),
        ("gente.html", hoy.isoformat()), ("aviso-legal.html", hoy.isoformat()),
        ("acompanar.html", hoy.isoformat()), ("subvenciones.html", hoy.isoformat()),
        ("como-lo-hacemos.html", hoy.isoformat()),
    ]
    paginas_sitemap += [(f"blog/{a['slug']}.html", a.get("fecha", hoy.isoformat())) for a in blog_articulos]

    for m in built:
        (WEB / "municipio" / f"{m['slug']}.html").write_text(
            render_municipio(m, m["_anuncios"], hoy, avisos_meteo), encoding="utf-8")
        paginas_sitemap.append((f"municipio/{m['slug']}.html", hoy.isoformat()))

    # Artículo propio para cada pleno/ayuda con cuerpo redactado (ver doc_row:
    # solo se enlaza aquí si de verdad hay un artículo, si no se cae a la fuente oficial).
    n_articulos = 0
    todos_los_docs = ayudas_comarca + [
        d for m in built
        for d in (m.get("_plenos", []) + m.get("_ayudas", []) + m.get("_propias", []))
    ]
    print(f"· Redactando {len(todos_los_docs)} artículos (plenos + ayudas + propias)…", flush=True)
    for i, d in enumerate(todos_los_docs, 1):
        print(f"  [{i}/{len(todos_los_docs)}] {d.get('title', '')[:60]}", flush=True)
        r = redactar(d)
        if r.get("cuerpo"):
            (WEB / "noticia" / f"{d['hash'][:16]}.html").write_text(
                render_articulo(d, r), encoding="utf-8")
            paginas_sitemap.append((f"noticia/{d['hash'][:16]}.html", d.get("published_at") or hoy.isoformat()))
            n_articulos += 1

    (WEB / "sitemap.xml").write_text(render_sitemap(paginas_sitemap), encoding="utf-8")
    (WEB / "robots.txt").write_text(render_robots_txt(), encoding="utf-8")
    (WEB / "404.html").write_text(render_404(), encoding="utf-8")

    # Resumen del día para el boletín de Telegram (scripts/boletin_telegram.py).
    # Se escribe aquí porque el build ya tiene todo esto en memoria: hacerlo
    # aparte obligaría a repetir scrapers y llamadas a la IA. No publica nada —
    # solo deja los datos; enviar es decisión de otro paso.
    escribir_resumen_dia(built, feed, blog_articulos, avisos_meteo, hoy)

    cache.flush()
    modo = ("reglas (IA bloqueada por límite de gasto)" if ia.motivo_bloqueo()
            else "IA (Claude)" if ia.disponible() else "reglas (sin ANTHROPIC_API_KEY)")
    print(f"\nGenerado: web/index.html + {len(built)} fichas de municipio + "
          f"{n_articulos} artículos (plenos + ayudas) + sitemap.xml ({len(paginas_sitemap)} páginas). "
          f"Redacción: {modo}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
