# Coste de las llamadas a la IA

## Modo ahorro (vigente desde 2026-11-23)

Decisión del usuario: **limitar el coste antes de tener seguidores**. Objetivo:
unos 25-30 €/mes de IA en total, con un tope de 40 €/mes puesto en la consola
de Anthropic (si se alcanza, la web sigue saliendo con el redactor por reglas
y sin pistas del radar: degrada, no se rompe).

| Tarea | Modelo | Por qué |
|---|---|---|
| Plenos, ayudas, pistas, pies de foto | Opus 5.6 ($4/$20), esfuerzo alto | Juicio editorial: lo que diferencia al periódico |
| Titulares de boletín (~100 al día) | Sonnet 5 ($2/$10), esfuerzo bajo | Traducir un trámite a lenguaje llano |
| Filtros que publican solos (pistas, comentarios) | Sonnet 5 | Es donde un error sale publicado |
| El tiempo | Haiku 5.5 ($0.10/$0.50), **solo los 12 pilotos** | Los otros ~60 pueblos, con el texto de Open-Meteo |
| Investigación: tema y redacción | Opus 5.6, esfuerzo alto | |
| Investigación: búsqueda web | Sonnet 5, **12 búsquedas y 8 lecturas como mucho** (20.000 tokens por página) | Es lo caro: cada página leída son miles de tokens |
| Frecuencia de investigación | **cada dos semanas** | |

Lección del 2026-11-23: una investigación con Fable 5.1 ($10/$50) y 33
búsquedas costó del orden de 10-20 € y, sumada a las pruebas del día, agotó el
límite de gasto del mes. Fable se recupera cuando haya lectores que lo paguen.

Cambios del 2027-01-01:

- **Opus 5 → 5.6** (un 20 % más barato) y **Haiku 4.5 → 5.5** (diez veces más
  barato). Sonnet 5 se queda: el 5.6 cuesta lo mismo. El texto ya redactado no se
  repaga: el modelo no entra en la clave de la caché.
- **Cada ejecución apunta lo que gasta** por modelo (líneas `· IA …` al final del
  log) y suma el mes en `data/cache/consumo.json`. Es una estimación del build
  diario; no incluye la investigación ni el bot.
- **Si la cuenta llega a su límite, la IA se corta** para el resto del build en
  vez de hacer ~100 llamadas fallidas, y `scripts/salud.py` lo avisa por Telegram
  ese mismo día. Del 25 al 31/12/2026 pasó sin que nadie se enterara.
- Con la variable de repositorio `IA_TOPE_USD` (opcional, Settings → Secrets and
  variables → Actions → Variables) avisa también al llegar al 80 % de esa cifra.
- **Las investigaciones del 8 y el 22/12 gastaron sus 12 búsquedas y no
  publicaron nada**: el modelo no sabía que tenía un tope y lo tomó por una
  avería. Ahora lo sabe desde que elige el tema, y acota la pregunta a lo que cabe.

El resto de este documento es la medición original del 2026-08-01, con Opus
4.8 para todo: sigue valiendo para entender dónde está el gasto.

---

Medido el 2026-08-01. Sirve para no volver a calcularlo desde cero y para saber
dónde tocar si el gasto se dispara.

## Qué se paga

El build diario redacta con **Claude Opus 4.8** (**$5** por millón de tokens de
entrada, **$25** de salida). Volumen por build, contado del sitio generado:

| Qué | Llamadas | Modelo |
|---|---|---|
| Tiempo por pueblo (parte de hoy + días) | 2 × 27 = 54 | Haiku 4.5 (mecánico) |
| Titular + entradilla de cada noticia del feed | ~100 | Opus, esfuerzo bajo |
| Artículos completos (plenos y ayudas) | ~59 | Opus, esfuerzo normal |

Las imágenes de reportaje (OpenAI) son aparte, pero se generan **una vez por
artículo**: unos 3-4 céntimos cada una, irrelevante en el total.

## Las tres optimizaciones aplicadas (2026-08-01)

Antes de esto el build diario costaba del orden de **90-100 $/mes**.

1. **Persistir la caché de IA en el Action** — la de mayor impacto con
   diferencia (~80-90% del gasto). `sitegen/cache.py` guarda por hash lo ya
   redactado, pero `data/cache/` está en `.gitignore`, así que el Action
   arrancaba **cada día en blanco** y volvía a redactar ~215 textos que no
   habían cambiado, incluidos plenos de hace semanas. Resuelto con
   `actions/cache` en `.github/workflows/build-diario.yml`. En un día normal
   solo hay unas pocas noticias nuevas, así que ahora solo se paga eso.
2. **Modelo barato para lo mecánico** — el parte del tiempo y la moderación de
   comentarios usan `MODELO_MECANICO` (Haiku 4.5, $1/$5): son transformaciones
   de datos a texto, sin criterio editorial que proteger. Verificado que la
   calidad del parte se mantiene.
3. **Esfuerzo bajo en los titulares del feed** (`ESFUERZO_BAJO` en `ia.py`) —
   unas 100 llamadas por build de una tarea corta y acotada.

## La regla que NO hay que romper

**Los textos con juicio editorial siguen en Opus y con esfuerzo normal**:
`redactar_pleno()`, `redactar_ayuda()`, `redactar_investigacion()` y
`redactar_pista()`. Ahí es donde se decide qué se cuenta y cómo, y es
exactamente lo que diferencia al periódico. Abaratar eso sería ahorrar en lo
único que no se debe.

## Si hay que volver a medirlo

- Los precios oficiales cambian: consultar la documentación de Anthropic, no
  fiarse de estas cifras pasado un tiempo.
- Los tokens de un prompt se miden con la API de conteo (es gratis), no a ojo.
- El gasto **real facturado** está en la consola de Anthropic — es la única
  fuente de verdad; lo de aquí es una estimación con ±30% de margen.
