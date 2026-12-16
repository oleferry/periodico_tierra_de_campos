# Panel interno (CRM)

Panel privado para gestionar el negocio del periódico: **empresas** (anunciantes
y patrocinadores) y **particulares** con suscripción de pago, más las cifras en
vivo de la newsletter gratuita.

- **Dirección**: `https://www.elterracampino.es/admin` (fuera del sitemap,
  `noindex` y `Disallow` en robots.txt).
- **Código**: `web/admin/index.html` (la página) + `web/api/admin.js` (la
  función de Vercel que guarda y lee).
- **Datos**: bucket **privado** `crm` de Supabase Storage, un JSON por ficha
  (`empresas/<id>.json`, `suscriptores/<id>.json`). Nada de esto va al repo,
  que es público. El bucket se crea solo la primera vez que se entra.

## Puesta en marcha (una vez)

En Vercel → proyecto → Settings → Environment Variables, añadir y **redesplegar**:

| Variable | Qué poner |
|---|---|
| `ADMIN_PASSWORD` | La contraseña del panel. Mínimo 12 caracteres. Guárdala en el gestor de contraseñas. |
| `ADMIN_SESSION_SECRET` | Una cadena aleatoria de 32+ caracteres (no hace falta recordarla). |

Las demás (`SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `MAILERLITE_*`) ya
están. Sin las dos nuevas, el panel responde "Panel sin configurar" y no deja
entrar a nadie.

Para probarlo en local (mismos datos reales): `node scripts/panel_local.mjs` →
http://localhost:4390/admin. Si `.env` no tiene `ADMIN_PASSWORD`, se inventa
una para la sesión y la escribe en la consola.

## Qué hace

- **Resumen**: ingresos recurrentes al mes (contratos activos y vigentes +
  cuotas de particulares, mensualizados), cobros pendientes, clientes con
  contrato vivo, próximos pasos de la semana (en rojo los atrasados), contratos
  que vencen en 30 días, embudo por etapa y la newsletter (activos, sin
  confirmar, bajas, apertura) leída de MailerLite en el momento.
- **Empresas**: ficha con datos de contacto, etapa (prospecto → contactado →
  propuesta → cliente / pausado / perdido), próximo paso con fecha, contratos
  (producto, pueblo o sección, importe sin IVA, periodicidad, vigencia) con sus
  cobros y nº de factura, e historial de contactos (llamadas, visitas…).
  Exportable a CSV (abre en Excel).
- **Particulares**: ficha de suscriptor de pago con plan, cuota, estado, alta,
  baja y pagos. Exportable a CSV.

Arrancó con los 4 anunciantes de `data/anunciantes.json` cargados como
clientes, **sin contratos ni precios** (no constaban): hay que apuntarlos.

## Relación con `data/anunciantes.json`

`anunciantes.json` sigue siendo lo que **se publica** (nombre, banner, texto,
qué pueblo patrocina): es público y está en el repo. El CRM guarda lo
**privado** (contacto, precio, contrato, cobros). El campo "Slug en
anunciantes.json" de cada ficha enlaza ambos. Por ahora, al cerrar un
patrocinio hay que tocar los dos sitios.

## Seguridad

- Contraseña única comparada en tiempo constante; cada fallo tarda 1,2 s.
- Sesión: cookie `HttpOnly; Secure; SameSite=Strict` firmada con HMAC, 12 h.
- Contra CSRF, además, la API exige la cabecera `x-tc-admin: 1`.
- La API solo acepta campos de una lista blanca, con longitudes máximas; los
  ids son hexadecimales de 12 caracteres (nada de rutas).
- Hay datos personales de clientes: si se amplía (pagos online), actualizar la
  sección de privacidad del aviso legal.

## Pendiente: suscripción de pago con tarjeta

Hoy las altas y cobros de particulares se apuntan **a mano**. Para cobrar
online hace falta, por este orden:

1. **Decidir qué es la suscripción**: qué recibe quien paga (el periódico
   seguirá en abierto), planes y precios.
2. **Cuenta de Stripe** a nombre de la titular (la abre ella; datos bancarios
   y fiscales no los mete nadie más).
3. **Condiciones de la suscripción**: renovación, baja y derecho de
   desistimiento de 14 días; y el IVA aplicable (la prensa digital puede ir al
   tipo superreducido; confirmarlo con la gestoría).
4. Entonces: Stripe Checkout desde la web + un webhook que dé de alta o baja la
   ficha del suscriptor en este panel automáticamente.

## Subvención

- **Autoempleo 2026: no.** Sus bases no admiten gastos posteriores a la fecha
  de solicitud (14/08/2026). El Kit Digital está cerrado.
- **Candidata: digitalización básica de microempresas (ICECYL)**, bases Orden
  EYH/575/2026 (BOCyL 22/06/2026), convocatoria BOCyL 28/10/2026, BDNS 937837.
  Admite autónomos y "software, incluyendo SaaS" de gestión interna (un CRM
  encaja). Condiciones que mandan:
  - gasto **facturado y pagado entre el 1/1 y el 31/12/2026**; la solicitud,
    después del pago y hasta el 15/02/2027, por orden de llegada;
  - mínimo 1.500 € de base imponible; ayuda fija de 1.200 / 1.500 / 1.800 €
    según tramo (< 2.000, < 2.500, ≥ 2.500 €);
  - **no se subvenciona lo contratado con entidades vinculadas** al
    beneficiario (art. 68.2 RD 887/2006);
  - hay CNAE excluidos (62.00, 63.10, 63.90…), mirar con la gestoría si
    alguna actividad dada de alta se asimila;
  - mantener la inversión 3 años; incompatible con otra ayuda para lo mismo.
