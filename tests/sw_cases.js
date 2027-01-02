// Pruebas del service worker ejecutándolo en Node con una API de caché y una red simuladas.
// Uso (desde test_pwa.py): node sw_cases.js <archivo con el código de sw.js>
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const source = fs.readFileSync(process.argv[2], "utf8");
const ORIGIN = "http://app.test";

function makeWorld() {
  const handlers = {};
  const store = new Map();   // nombre de caché -> Map(href -> Response)
  const world = { offline: false, log: [], cacheModes: [], skipped: false, claimed: false, networkStatus: 200 };
  const hrefOf = (req) => new URL(typeof req === "string" ? req : req.url, ORIGIN).href;

  function cacheObj(map) {
    return {
      async match(req, opts) {
        const want = new URL(hrefOf(req));
        for (const [href, resp] of map) {
          const u = new URL(href);
          if (opts && opts.ignoreSearch ? u.origin + u.pathname === want.origin + want.pathname : href === want.href) { return resp.clone(); }
        }
        return undefined;
      },
      async put(req, resp) { map.set(new URL(hrefOf(req)).origin + new URL(hrefOf(req)).pathname + new URL(hrefOf(req)).search, resp); },
      async addAll(list) { for (const item of list) { const r = await world.fetch(item); if (!r.ok) { throw new Error("addAll " + item); } await this.put(item, r); } },
    };
  }

  world.caches = {
    async open(name) { if (!store.has(name)) { store.set(name, new Map()); } return cacheObj(store.get(name)); },
    async keys() { return [...store.keys()]; },
    async delete(name) { return store.delete(name); },
  };
  world.store = store;
  world.fetch = async (req) => {
    const href = hrefOf(req);
    world.log.push(href);
    if (req && req.cache) { world.cacheModes.push(req.cache); }
    if (world.offline) { throw new TypeError("Failed to fetch"); }
    const isRoot = new URL(href).pathname === "/";
    return new Response("red:" + new URL(href).pathname, { status: world.networkStatus, headers: world.loginPage && isRoot ? { "X-SD-Page": "login" } : {} });
  };
  const self = {
    location: { origin: ORIGIN },
    addEventListener: (type, fn) => { handlers[type] = fn; },
    skipWaiting: () => { world.skipped = true; return Promise.resolve(); },
    clients: { claim: () => { world.claimed = true; return Promise.resolve(); } },
  };
  vm.runInNewContext(source, { self, caches: world.caches, fetch: world.fetch, URL, Response, Request, Promise, console, Map });
  world.handlers = handlers;
  return world;
}

function fire(world, type, request) {
  const event = { request, responded: undefined, waits: [] };
  event.respondWith = (p) => { event.responded = Promise.resolve(p); };
  event.waitUntil = (p) => { event.waits.push(Promise.resolve(p)); };
  world.handlers[type](event);
  return event;
}
const req = (path, extra) => Object.assign({ method: "GET", url: ORIGIN + path, mode: "cors" }, extra || {});
const nav = (path) => req(path, { mode: "navigate" });
const text = async (resp) => (await resp).text();

const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("install precachea el caparazón y activa de inmediato", async () => {
  const w = makeWorld();
  const ev = fire(w, "install");
  await Promise.all(ev.waits);
  const [name] = [...w.store.keys()];
  assert.ok(name.startsWith("sd-shell-"));
  const cached = [...w.store.get(name).keys()].map((h) => new URL(h).pathname).sort();
  assert.deepStrictEqual(cached, ["/", "/icons/icon-192.png", "/icons/icon-512.png", "/manifest.webmanifest", "/theme.css"]);
  assert.strictEqual(w.skipped, true);
});

test("install descarga de forma forzada (salta la caché HTTP) y falla si algo no se puede bajar", async () => {
  const w = makeWorld();
  await Promise.all(fire(w, "install").waits);
  assert.strictEqual(w.cacheModes.length, 5);
  assert.ok(w.cacheModes.every((m) => m === "reload"), w.cacheModes.join());
  const bad = makeWorld();
  bad.networkStatus = 500;
  await assert.rejects(Promise.all(fire(bad, "install").waits), /No se pudo descargar/);
  assert.strictEqual(bad.skipped, false);  // una instalación a medias no reemplaza la versión buena
});

test("la pantalla de login nunca se guarda como si fuera la aplicación", async () => {
  const w = makeWorld();
  w.loginPage = true;   // el servidor responde el login (sin sesión)
  await Promise.all(fire(w, "install").waits);
  const [name] = [...w.store.keys()];
  assert.ok(![...w.store.get(name).keys()].some((h) => new URL(h).pathname === "/"));   // el resto sí
  assert.strictEqual(await text(fire(w, "fetch", nav("/")).responded), "red:/");          // se muestra
  assert.strictEqual(await (await w.caches.open(name)).match("/"), undefined);            // pero no se guarda
  w.loginPage = false;
  await text(fire(w, "fetch", nav("/")).responded);
  assert.strictEqual(await (await (await w.caches.open(name)).match("/")).text(), "red:/");
});

test("activate borra solo las cachés viejas de la app y toma el control", async () => {
  const w = makeWorld();
  w.store.set("sd-shell-viejo", new Map());
  w.store.set("otra-app", new Map());
  await Promise.all(fire(w, "install").waits);
  const current = [...w.store.keys()].find((k) => k.startsWith("sd-shell-") && k !== "sd-shell-viejo");
  const ev = fire(w, "activate");
  await Promise.all(ev.waits);
  assert.deepStrictEqual([...w.store.keys()].sort(), [current, "otra-app"].sort());
  assert.strictEqual(w.claimed, true);
});

test("la API, el login y el health nunca se interceptan (los datos de la sesión van siempre a la red)", async () => {
  const w = makeWorld();
  for (const path of ["/api/status", "/api/history", "/api/file/0", "/api/zip", "/api/search?q=x", "/auth/google/login", "/health"]) {
    assert.strictEqual(fire(w, "fetch", req(path)).responded, undefined, path);
    assert.strictEqual(fire(w, "fetch", nav(path)).responded, undefined, "navegando a " + path);  // tampoco al navegar
  }
  assert.deepStrictEqual(w.log, []);  // y el service worker no tocó la red por su cuenta
});

test("solo se interceptan GET del mismo origen; YouTube y los POST pasan de largo", async () => {
  const w = makeWorld();
  assert.strictEqual(fire(w, "fetch", req("/", { method: "POST" })).responded, undefined);
  assert.strictEqual(fire(w, "fetch", req("/api/downloads", { method: "POST" })).responded, undefined);
  assert.strictEqual(fire(w, "fetch", { method: "GET", url: "https://www.youtube.com/iframe_api", mode: "cors" }).responded, undefined);
  assert.strictEqual(fire(w, "fetch", { method: "GET", url: "https://i.ytimg.com/vi/x.jpg", mode: "no-cors" }).responded, undefined);
  assert.strictEqual(fire(w, "fetch", req("/icons/otro.png")).responded, undefined);  // no está en el caparazón
});

test("navegar: con red siempre se ve la versión nueva y se guarda para la próxima", async () => {
  const w = makeWorld();
  const ev = fire(w, "fetch", nav("/?v=3#listas"));
  assert.strictEqual(await text(ev.responded), "red:/");
  const [name] = [...w.store.keys()];
  const cache = await w.caches.open(name);
  assert.strictEqual(await (await cache.match("/")).text(), "red:/");
});

test("navegar sin conexión: se abre el caparazón guardado, con cualquier query", async () => {
  const w = makeWorld();
  await text(fire(w, "fetch", nav("/")).responded);     // con red: se guarda
  w.offline = true;
  for (const path of ["/", "/?v=9", "/?source=pwa"]) {
    assert.strictEqual(await text(fire(w, "fetch", nav(path)).responded), "red:/", path);
  }
});

test("navegar sin conexión y sin nada guardado: falla (el navegador muestra su error)", async () => {
  const w = makeWorld();
  w.offline = true;
  await assert.rejects(fire(w, "fetch", nav("/")).responded, TypeError);
});

test("una respuesta de error del servidor no pisa el caparazón guardado", async () => {
  const w = makeWorld();
  await text(fire(w, "fetch", nav("/")).responded);
  w.networkStatus = 500;
  await text(fire(w, "fetch", nav("/")).responded);
  w.networkStatus = 200;
  w.offline = true;
  assert.strictEqual(await text(fire(w, "fetch", nav("/")).responded), "red:/");   // sigue la buena, no el 500
  const [name] = [...w.store.keys()];
  const cached = await (await w.caches.open(name)).match("/");
  assert.strictEqual(cached.status, 200);
});

test("tema e iconos: se sirve lo guardado al instante y se actualiza en segundo plano", async () => {
  const w = makeWorld();
  await Promise.all(fire(w, "install").waits);
  w.log.length = 0;
  const ev = fire(w, "fetch", req("/theme.css"));
  assert.strictEqual(await text(ev.responded), "red:/theme.css");
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(w.log.includes(ORIGIN + "/theme.css"));            // revalidó contra la red
  w.offline = true;
  assert.strictEqual(await text(fire(w, "fetch", req("/icons/icon-192.png")).responded), "red:/icons/icon-192.png");
  assert.strictEqual(await text(fire(w, "fetch", req("/manifest.webmanifest")).responded), "red:/manifest.webmanifest");
});

let failed = 0;
(async () => {
  for (const [name, fn] of cases) {
    try { await fn(); console.log("ok   - " + name); }
    catch (e) { failed++; console.log("FAIL - " + name + "\n" + e.stack); }
  }
  console.log(failed ? "FALLARON " + failed : "TODOS OK (" + cases.length + ")");
  process.exit(failed ? 1 : 0);
})();
