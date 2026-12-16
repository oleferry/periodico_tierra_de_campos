// Panel interno (CRM) — función serverless de Vercel. La usa web/admin/index.html.
//
// Gestiona dos cosas, ambas PRIVADAS (nunca se publican ni van al repo):
//   - empresas:     anunciantes y patrocinadores, de prospecto a cliente, con
//                   sus contratos, cobros e historial de contactos;
//   - suscriptores: particulares que pagan una suscripción.
// Además lee en vivo las cifras de la newsletter gratuita (MailerLite).
//
// Datos: bucket PRIVADO "crm" de Supabase Storage, un JSON por ficha
// (empresas/<id>.json, suscriptores/<id>.json) — mismo patrón que esquelas,
// fotos o chivatazos: dos guardados a la vez no se pisan entre fichas.
// El bucket se crea solo la primera vez.
//
// Acceso: contraseña única de administración. Variables de entorno de Vercel
// (sin ellas el panel responde 503 y no se puede entrar):
//   ADMIN_PASSWORD         contraseña del panel (mín. 12 caracteres)
//   ADMIN_SESSION_SECRET   cadena aleatoria larga para firmar la sesión
// Más las que ya existen: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY,
// MAILERLITE_API_KEY, MAILERLITE_GROUP_ID.
//
// La sesión es una cookie HttpOnly + Secure + SameSite=Strict firmada con
// HMAC, que caduca a las 12 h. Todas las acciones salvo "login" la exigen.
//
// CommonJS a propósito, ver web/api/suscribir.js (ESM rompió el build entero).

const crypto = require("crypto");

const BUCKET = "crm";
const COOKIE = "tc_admin";
const SESION_SEG = 12 * 3600;
const COLECCIONES = ["empresas", "suscriptores"];
const ID_RE = /^[a-f0-9]{12}$/;
const FECHA_RE = /^\d{4}-\d{2}-\d{2}$/;

const ETAPAS = ["prospecto", "contactado", "propuesta", "cliente", "pausado", "perdido"];
const PRODUCTOS = ["patrocinio_pueblo", "patrocinio_seccion", "banner_newsletter", "anuncio_web", "otro"];
const PERIODOS = ["mensual", "trimestral", "anual", "puntual"];
const EST_CONTRATO = ["borrador", "activo", "vencido", "cancelado"];
const EST_COBRO = ["pendiente", "cobrado", "impagado"];
const TIPOS_ACT = ["llamada", "visita", "email", "whatsapp", "nota"];
const EST_SUSC = ["activo", "pendiente_pago", "impagado", "cancelado"];

// ---------- utilidades de saneado (lista blanca de campos) ----------

const txt = (v, max = 200) => (typeof v === "string" ? v.trim().slice(0, max) : "");
const fecha = (v) => (typeof v === "string" && FECHA_RE.test(v) ? v : "");
const uno = (v, lista, def) => (lista.includes(v) ? v : def);
const num = (v) => {
  const n = typeof v === "number" ? v : parseFloat(String(v || "").replace(",", "."));
  return Number.isFinite(n) && n >= 0 && n < 1e7 ? Math.round(n * 100) / 100 : 0;
};
const nuevoId = () => crypto.randomBytes(6).toString("hex");
const idDe = (v) => (typeof v === "string" && ID_RE.test(v) ? v : nuevoId());
const lista = (v, max, f) => (Array.isArray(v) ? v.slice(0, max).map(f) : []);

const cobro = (c = {}) => ({
  id: idDe(c.id),
  concepto: txt(c.concepto),
  importe: num(c.importe),
  emitido: fecha(c.emitido),
  cobrado: fecha(c.cobrado),
  estado: uno(c.estado, EST_COBRO, "pendiente"),
  factura: txt(c.factura, 60),
});

function limpiarEmpresa(e = {}) {
  return {
    id: idDe(e.id),
    nombre: txt(e.nombre),
    pueblo: txt(e.pueblo),
    sector: txt(e.sector),
    contacto: txt(e.contacto),
    telefono: txt(e.telefono, 40),
    email: txt(e.email, 120),
    web: txt(e.web, 300),
    etapa: uno(e.etapa, ETAPAS, "prospecto"),
    origen: txt(e.origen),
    proximo_paso: txt(e.proximo_paso, 300),
    proximo_fecha: fecha(e.proximo_fecha),
    slug_anunciante: txt(e.slug_anunciante, 60),
    notas: txt(e.notas, 4000),
    contratos: lista(e.contratos, 100, (k = {}) => ({
      id: idDe(k.id),
      producto: uno(k.producto, PRODUCTOS, "otro"),
      ambito: txt(k.ambito),
      importe: num(k.importe),
      periodicidad: uno(k.periodicidad, PERIODOS, "mensual"),
      desde: fecha(k.desde),
      hasta: fecha(k.hasta),
      estado: uno(k.estado, EST_CONTRATO, "borrador"),
      notas: txt(k.notas, 1000),
      cobros: lista(k.cobros, 500, cobro),
    })),
    actividad: lista(e.actividad, 1000, (a = {}) => ({
      id: idDe(a.id),
      fecha: fecha(a.fecha) || new Date().toISOString().slice(0, 10),
      tipo: uno(a.tipo, TIPOS_ACT, "nota"),
      texto: txt(a.texto, 2000),
    })),
  };
}

function limpiarSuscriptor(s = {}) {
  return {
    id: idDe(s.id),
    nombre: txt(s.nombre),
    email: txt(s.email, 120),
    telefono: txt(s.telefono, 40),
    pueblo: txt(s.pueblo),
    plan: txt(s.plan, 60),
    importe: num(s.importe),
    periodicidad: uno(s.periodicidad, PERIODOS, "mensual"),
    estado: uno(s.estado, EST_SUSC, "activo"),
    alta: fecha(s.alta),
    baja: fecha(s.baja),
    origen: txt(s.origen, 60) || "manual",
    notas: txt(s.notas, 4000),
    cobros: lista(s.cobros, 500, cobro),
  };
}

const LIMPIAR = { empresas: limpiarEmpresa, suscriptores: limpiarSuscriptor };

// ---------- sesión ----------

function firma(secret, exp) {
  return crypto.createHmac("sha256", secret).update(`tc-admin:${exp}`).digest("hex");
}

function iguales(a, b) {
  const x = Buffer.from(String(a));
  const y = Buffer.from(String(b));
  return x.length === y.length && crypto.timingSafeEqual(x, y);
}

function sesionValida(req, secret) {
  const m = (req.headers.cookie || "").match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]+)`));
  if (!m) return false;
  const [exp, sig] = decodeURIComponent(m[1]).split(".");
  if (!exp || !sig || Number(exp) < Date.now() / 1000) return false;
  return iguales(sig, firma(secret, exp));
}

function ponerCookie(res, valor, maxAge) {
  res.setHeader("Set-Cookie",
    `${COOKIE}=${encodeURIComponent(valor)}; Path=/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Strict`);
}

// ---------- Supabase Storage ----------

function sb(cfg, ruta, opts = {}) {
  return fetch(`${cfg.url}/storage/v1/${ruta}`, {
    ...opts,
    headers: { apikey: cfg.key, Authorization: `Bearer ${cfg.key}`, ...(opts.headers || {}) },
  });
}

async function asegurarBucket(cfg) {
  const r = await sb(cfg, `bucket/${BUCKET}`);
  if (r.ok) return;
  const c = await sb(cfg, "bucket", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: BUCKET, name: BUCKET, public: false }),
  });
  if (!c.ok && c.status !== 409) {
    const d = await c.text().catch(() => "");
    if (!/already exists/i.test(d)) throw new Error(`no se pudo crear el bucket (${c.status})`);
  }
}

async function listar(cfg, col) {
  const r = await sb(cfg, `object/list/${BUCKET}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prefix: `${col}/`, limit: 1000, offset: 0, sortBy: { column: "name", order: "asc" } }),
  });
  if (!r.ok) throw new Error(`listar ${col}: ${r.status}`);
  const nombres = (await r.json()).map((o) => o.name).filter((n) => /^[a-f0-9]{12}\.json$/.test(n));
  const fichas = await Promise.all(nombres.map(async (n) => {
    const g = await sb(cfg, `object/${BUCKET}/${col}/${n}`);
    return g.ok ? g.json().catch(() => null) : null;
  }));
  return fichas.filter(Boolean);
}

async function leerUna(cfg, col, id) {
  const g = await sb(cfg, `object/${BUCKET}/${col}/${id}.json`);
  return g.ok ? g.json().catch(() => null) : null;
}

async function escribir(cfg, col, ficha) {
  const r = await sb(cfg, `object/${BUCKET}/${col}/${ficha.id}.json`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-upsert": "true" },
    body: JSON.stringify(ficha, null, 1),
  });
  if (!r.ok) throw new Error(`guardar: ${r.status}`);
}

async function borrar(cfg, col, id) {
  const r = await sb(cfg, `object/${BUCKET}`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ prefixes: [`${col}/${id}.json`] }),
  });
  if (!r.ok) throw new Error(`borrar: ${r.status}`);
}

// ---------- MailerLite (solo cifras, nunca la lista de correos) ----------

async function newsletter() {
  const key = (process.env.MAILERLITE_API_KEY || "").trim();
  const grupo = (process.env.MAILERLITE_GROUP_ID || "").trim();
  if (!key || !grupo) return null;
  try {
    const r = await fetch(`https://connect.mailerlite.com/api/groups/${encodeURIComponent(grupo)}`, {
      headers: { Authorization: `Bearer ${key}`, Accept: "application/json" },
    });
    if (!r.ok) return { error: `MailerLite respondió ${r.status}` };
    const g = (await r.json()).data || {};
    return {
      activos: g.active_count ?? null,
      sin_confirmar: g.unconfirmed_count ?? null,
      bajas: g.unsubscribed_count ?? null,
      rebotes: g.bounced_count ?? null,
      aperturas: g.open_rate ? g.open_rate.string || null : null,
    };
  } catch (e) {
    return { error: "MailerLite no responde" };
  }
}

// ---------- handler ----------

module.exports = async function handler(req, res) {
  res.setHeader("Cache-Control", "no-store");
  res.setHeader("X-Robots-Tag", "noindex");
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ error: "Método no permitido" });
  }
  // Contra CSRF: además de SameSite=Strict, solo se aceptan peticiones JSON
  // con la cabecera propia que pone el panel (un formulario ajeno no puede).
  if (req.headers["x-tc-admin"] !== "1") return res.status(400).json({ error: "Petición no válida" });

  const cfg = {
    url: (process.env.SUPABASE_URL || "").trim().replace(/\/$/, ""),
    key: (process.env.SUPABASE_SERVICE_ROLE_KEY || "").trim(),
    pass: process.env.ADMIN_PASSWORD || "",
    secret: process.env.ADMIN_SESSION_SECRET || "",
  };
  if (!cfg.url || !cfg.key || cfg.pass.length < 12 || cfg.secret.length < 32) {
    return res.status(503).json({ error: "Panel sin configurar: faltan ADMIN_PASSWORD (12+ caracteres) o ADMIN_SESSION_SECRET (32+) en Vercel." });
  }

  const { accion } = req.body || {};

  if (accion === "login") {
    const ok = iguales(String((req.body || {}).password || ""), cfg.pass);
    if (!ok) {
      await new Promise((r) => setTimeout(r, 1200)); // frena a quien pruebe contraseñas a lo bruto
      return res.status(401).json({ error: "Contraseña incorrecta." });
    }
    const exp = Math.floor(Date.now() / 1000) + SESION_SEG;
    ponerCookie(res, `${exp}.${firma(cfg.secret, exp)}`, SESION_SEG);
    return res.status(200).json({ ok: true });
  }
  if (accion === "logout") {
    ponerCookie(res, "", 0);
    return res.status(200).json({ ok: true });
  }

  if (!sesionValida(req, cfg.secret)) return res.status(401).json({ error: "Sesión caducada. Vuelve a entrar." });

  try {
    await asegurarBucket(cfg);

    if (accion === "estado") {
      const [empresas, suscriptores, nl] = await Promise.all([
        listar(cfg, "empresas"), listar(cfg, "suscriptores"), newsletter(),
      ]);
      return res.status(200).json({ empresas, suscriptores, newsletter: nl, hoy: new Date().toISOString().slice(0, 10) });
    }

    const col = (req.body || {}).coleccion;
    if (!COLECCIONES.includes(col)) return res.status(400).json({ error: "Colección desconocida." });

    if (accion === "guardar") {
      const ficha = LIMPIAR[col]((req.body || {}).item || {});
      if (!ficha.nombre) return res.status(400).json({ error: "Falta el nombre." });
      const previa = await leerUna(cfg, col, ficha.id);
      const ahora = new Date().toISOString();
      ficha.creado = (previa && previa.creado) || ahora;
      ficha.actualizado = ahora;
      await escribir(cfg, col, ficha);
      return res.status(200).json({ ok: true, item: ficha });
    }

    if (accion === "borrar") {
      const id = (req.body || {}).id;
      if (!ID_RE.test(String(id || ""))) return res.status(400).json({ error: "Id no válido." });
      await borrar(cfg, col, id);
      return res.status(200).json({ ok: true });
    }

    return res.status(400).json({ error: "Acción desconocida." });
  } catch (e) {
    console.error("admin", e);
    return res.status(502).json({ error: "No se pudo hablar con el almacén. Inténtalo de nuevo." });
  }
};
