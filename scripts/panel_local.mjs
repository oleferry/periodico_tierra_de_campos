// Prueba el panel interno (web/admin) en local, con la MISMA función que
// corre en Vercel (web/api/admin.js) y contra el almacén real de Supabase.
//
//   node scripts/panel_local.mjs [puerto]     → http://localhost:4390/admin
//
// Lee las variables de .env (SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY,
// MAILERLITE_API_KEY, MAILERLITE_GROUP_ID, ADMIN_PASSWORD,
// ADMIN_SESSION_SECRET). Si en .env no hay ADMIN_PASSWORD, se inventa una
// solo para esta sesión y la escribe en la consola.
//
// Ojo: los cambios que hagas aquí son REALES (mismo bucket que producción).

import { createServer } from "node:http";
import { readFileSync, existsSync, statSync } from "node:fs";
import { join, extname, normalize, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { randomBytes } from "node:crypto";
import { createRequire } from "node:module";

const RAIZ = join(dirname(fileURLToPath(import.meta.url)), "..");
const WEB = join(RAIZ, "web");
const PUERTO = Number(process.argv[2] || 4390);

if (existsSync(join(RAIZ, ".env"))) {
  for (const linea of readFileSync(join(RAIZ, ".env"), "utf8").split(/\r?\n/)) {
    const m = linea.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
    if (m && !(m[1] in process.env)) process.env[m[1]] = m[2].replace(/^["']|["']$/g, "");
  }
}
if (!process.env.ADMIN_PASSWORD) {
  process.env.ADMIN_PASSWORD = randomBytes(9).toString("base64url");
  console.log(`ADMIN_PASSWORD no está en .env; contraseña de esta sesión: ${process.env.ADMIN_PASSWORD}`);
}
if (!process.env.ADMIN_SESSION_SECRET) process.env.ADMIN_SESSION_SECRET = randomBytes(32).toString("hex");

const handler = createRequire(import.meta.url)(join(WEB, "api", "admin.js"));
const TIPOS = { ".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".json": "application/json" };

createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  if (url.pathname === "/api/admin") {
    let cuerpo = "";
    for await (const trozo of req) cuerpo += trozo;
    try { req.body = cuerpo ? JSON.parse(cuerpo) : {}; } catch { req.body = {}; }
    res.status = (c) => { res.statusCode = c; return res; };
    res.json = (o) => { res.setHeader("Content-Type", "application/json"); res.end(JSON.stringify(o)); };
    return handler(req, res);
  }
  let ruta = normalize(join(WEB, decodeURIComponent(url.pathname)));
  if (!ruta.startsWith(WEB)) { res.statusCode = 403; return res.end(); }
  if (existsSync(ruta) && statSync(ruta).isDirectory()) ruta = join(ruta, "index.html");
  else if (!existsSync(ruta) && existsSync(ruta + ".html")) ruta += ".html";
  if (!existsSync(ruta)) { res.statusCode = 404; return res.end("404"); }
  res.setHeader("Content-Type", TIPOS[extname(ruta)] || "application/octet-stream");
  res.end(readFileSync(ruta));
}).listen(PUERTO, () => console.log(`Panel local en http://localhost:${PUERTO}/admin`));
