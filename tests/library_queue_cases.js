// Casos de prueba de la biblioteca de descargas y de la cola de reproducción. Se ejecutan con Node
// junto a los bloques <lists-data>, <library-data> y <queue-data> de la página (test_library_queue.py).
const assert = require("assert");

const ID = (n) => String(n).padStart(11, "0");
const mem = (initial) => {
  const data = initial === undefined ? {} : { [LIB_KEY]: initial };
  return { data, getItem: (k) => (k in data ? data[k] : null), setItem: (k, v) => { data[k] = v; } };
};
function seeded(seed) {  // generador determinista para probar el aleatorio
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const cases = [];
const test = (name, fn) => cases.push([name, fn]);
const tracks = (n) => Array.from({ length: n }, (_, i) => ({ id: ID(i + 1), title: "T" + (i + 1) }));

// ---------- biblioteca ----------
test("parseDownloadName reconoce «Título [id].ext» de yt-dlp", () => {
  const p = parseDownloadName("Canción ñ [dQw4w9WgXcQ].mp3");
  assert.deepStrictEqual(p, { id: "dQw4w9WgXcQ", title: "Canción ñ", name: "Canción ñ [dQw4w9WgXcQ].mp3", ext: "mp3", kind: "audio" });
  assert.strictEqual(parseDownloadName("Video [dQw4w9WgXcQ].MP4").kind, "video");
  assert.strictEqual(parseDownloadName("Video [dQw4w9WgXcQ].MP4").ext, "mp4");
  assert.strictEqual(parseDownloadName("Remix [live] [dQw4w9WgXcQ].m4a").title, "Remix [live]");
  assert.strictEqual(parseDownloadName("[dQw4w9WgXcQ].mp3").title, "dQw4w9WgXcQ");  // sin título: el id
});

test("parseDownloadName ignora lo que no es una descarga completa", () => {
  for (const bad of ["", null, undefined, "sin-id.mp3", "Tema [corto].mp3", "Tema [dQw4w9WgXcQ!].mp3",
                     "Tema [dQw4w9WgXcQ].txt", "Tema [dQw4w9WgXcQ].f137.mp4", "Tema [dQw4w9WgXcQ].mp4.part",
                     "Tema [dQw4w9WgXcQ]", "Tema [dQw4w9WgXcQ].constructor", "Tema [dQw4w9WgXcQ].__proto__",
                     ".mp3", "Tema [dQw4w9WgXcQ] (1).mp3"]) {
    assert.strictEqual(parseDownloadName(bad), null, String(bad));
  }
});

test("loadLibrary tolera datos corruptos o manipulados", () => {
  assert.deepStrictEqual(loadLibrary(mem()), []);
  assert.deepStrictEqual(loadLibrary(mem("{no json")), []);
  assert.deepStrictEqual(loadLibrary(mem("{\"a\":1}")), []);
  const store = mem(JSON.stringify([
    { id: ID(1), title: "Uno", at: 5, files: [{ name: "Uno [" + ID(1) + "].mp3" }, { name: "Uno [" + ID(1) + "].mp3" }, { name: "../../etc/passwd" }] },
    { id: ID(1), title: "Repetida", at: 9, files: [{ name: "Otro [" + ID(1) + "].mp3" }] },
    { id: "malo", title: "x", files: [{ name: "x [" + ID(2) + "].mp3" }] },
    { id: ID(3), title: "Sin archivos", files: [] },
    null,
    { id: ID(4), files: [{ name: "Cuatro [" + ID(4) + "].mp4" }], at: "no-es-numero" },
  ]));
  const lib = loadLibrary(store);
  assert.deepStrictEqual(lib.map((e) => e.id), [ID(1), ID(4)]);
  assert.strictEqual(lib[0].files.length, 1);          // sin duplicados ni nombres inventados
  assert.strictEqual(lib[1].at, 0);
  assert.strictEqual(lib[1].title, ID(4));
});

test("guardar y leer conserva la biblioteca; un almacenamiento lleno no rompe", () => {
  const store = mem();
  const lib = [];
  upsertFiles(lib, [parseDownloadName("A [" + ID(1) + "].mp3")], 100);
  assert.strictEqual(saveLibrary(store, lib), true);
  assert.deepStrictEqual(loadLibrary(store), lib);
  assert.strictEqual(saveLibrary({ setItem() { throw new Error("Quota"); } }, lib), false);
});

test("upsertFiles añade canciones y archivos nuevos sin duplicar", () => {
  const lib = [];
  const a = parseDownloadName("A [" + ID(1) + "].mp3");
  const av = parseDownloadName("A [" + ID(1) + "].mp4");
  assert.deepStrictEqual(upsertFiles(lib, [a, null, parseDownloadName("B [" + ID(2) + "].mp3")], 100), { added: 2, updated: 0 });
  assert.deepStrictEqual(upsertFiles(lib, [a], 200), { added: 0, updated: 0 });       // mismo archivo: nada nuevo
  assert.deepStrictEqual(upsertFiles(lib, [av], 300), { added: 0, updated: 1 });      // misma canción en video
  assert.strictEqual(lib.length, 2);
  assert.deepStrictEqual(libraryEntry(lib, ID(1)).files.map((f) => f.kind), ["audio", "video"]);
  assert.strictEqual(libraryEntry(lib, ID(1)).at, 300);                               // la más reciente
  assert.strictEqual(libraryEntry(lib, ID(2)).at, 100);
  upsertFiles(lib, [Object.assign({}, a, { at: 50 })], 999);                          // fecha del archivo (ms)
  assert.strictEqual(libraryEntry(lib, ID(1)).at, 300);                               // no retrocede
  assert.strictEqual(libraryEntry(lib, ID(9)), null);
});

test("la biblioteca tiene un tope y conserva lo más reciente", () => {
  const lib = [];
  const many = Array.from({ length: MAX_LIBRARY + 20 }, (_, i) => Object.assign(
    parseDownloadName("T [" + String(i).padStart(11, "0") + "].mp3"), { at: i }));
  upsertFiles(lib, many, 0);
  assert.strictEqual(lib.length, MAX_LIBRARY);
  assert.ok(libraryEntry(lib, ID(MAX_LIBRARY + 19)));
  assert.strictEqual(libraryEntry(lib, ID(0)), null);
});

test("«Descargas» = lo descargado que no está en ninguna lista, lo más nuevo primero", () => {
  const lib = [];
  upsertFiles(lib, [1, 2, 3, 4].map((n) => Object.assign(parseDownloadName("T" + n + " [" + ID(n) + "].mp3"), { at: n * 10 })), 0);
  const lists = [{ id: "a", name: "Rock", tracks: [{ id: ID(2) }] }, { id: "b", name: "Pop", tracks: [{ id: ID(4) }, { id: ID(9) }] }];
  assert.deepStrictEqual(downloadsList(lib, lists).map((e) => e.id), [ID(3), ID(1)]);
  assert.deepStrictEqual(downloadsList(lib, []).map((e) => e.id), [ID(4), ID(3), ID(2), ID(1)]);
  lists[0].tracks.push({ id: ID(3) });                       // añadir a una lista la saca de «Descargas»
  assert.deepStrictEqual(downloadsList(lib, lists).map((e) => e.id), [ID(1)]);
  lists[0].tracks = [];                                      // y al quitarla de la lista vuelve
  assert.deepStrictEqual(downloadsList(lib, lists).map((e) => e.id), [ID(3), ID(2), ID(1)]);
  assert.strictEqual(lib.length, 4);                         // la biblioteca no se toca
});

test("forgetTrack y pickFiles", () => {
  const lib = [];
  upsertFiles(lib, [parseDownloadName("A [" + ID(1) + "].mp4"), parseDownloadName("A [" + ID(1) + "].mp3")], 1);
  assert.deepStrictEqual(pickFiles(lib[0], "audio").map((f) => f.ext), ["mp3", "mp4"]);
  assert.deepStrictEqual(pickFiles(lib[0], "video").map((f) => f.ext), ["mp4", "mp3"]);
  assert.strictEqual(forgetTrack(lib, ID(1)), true);
  assert.strictEqual(forgetTrack(lib, ID(1)), false);
  assert.strictEqual(lib.length, 0);
});

// ---------- cola ----------
test("cola en orden: empieza donde se pide y recorta el índice", () => {
  const q = makeQueue(tracks(5), 2, false, "off");
  assert.deepStrictEqual(q.order, [0, 1, 2, 3, 4]);
  assert.strictEqual(queueCurrent(q).id, ID(3));
  assert.strictEqual(makeQueue(tracks(3), 99, false, "off").pos, 2);
  assert.strictEqual(makeQueue(tracks(3), -4, false, "off").pos, 0);
  assert.strictEqual(queueCurrent(makeQueue([], 0, false, "off")), null);
});

test("aleatorio: permutación completa, la elegida suena primero y es reproducible", () => {
  for (let seed = 1; seed <= 30; seed++) {
    const q = makeQueue(tracks(8), 5, true, "off", seeded(seed));
    assert.deepStrictEqual([...q.order].sort((a, b) => a - b), [0, 1, 2, 3, 4, 5, 6, 7]);
    assert.strictEqual(q.order[0], 5);
    assert.strictEqual(q.pos, 0);
    assert.strictEqual(queueCurrent(q).id, ID(6));
  }
  assert.deepStrictEqual(makeQueue(tracks(8), 0, true, "off", seeded(7)).order, makeQueue(tracks(8), 0, true, "off", seeded(7)).order);
  assert.notDeepStrictEqual(makeQueue(tracks(8), 0, true, "off", seeded(7)).order, [0, 1, 2, 3, 4, 5, 6, 7]);
});

test("queueNext: avanza, termina, repite todo o una", () => {
  const q = makeQueue(tracks(3), 0, false, "off");
  assert.strictEqual(queueNext(q, true), 1);
  q.pos = 2;
  assert.strictEqual(queueNext(q, true), -1);      // fin de la cola
  assert.strictEqual(queueNext(q, false), -1);
  q.repeat = "all";
  assert.strictEqual(queueNext(q, true), 0);       // vuelve al principio
  q.repeat = "one";
  assert.strictEqual(queueNext(q, true), 2);       // termina sola: se repite la misma
  assert.strictEqual(queueNext(q, false), -1);     // pero «Siguiente» sí avanza (aquí no hay más)
  q.pos = 0;
  assert.strictEqual(queueNext(q, false), 1);
  assert.strictEqual(queueNext(makeQueue(tracks(1), 0, false, "one"), true), 0);
});

test("queuePrev: pasados 3 s reinicia; si no, retrocede", () => {
  const q = makeQueue(tracks(3), 1, false, "off");
  assert.deepStrictEqual(queuePrev(q, 10), { pos: 1, restart: true });
  assert.deepStrictEqual(queuePrev(q, 3), { pos: 0, restart: false });
  assert.deepStrictEqual(queuePrev(q, 0), { pos: 0, restart: false });
  q.pos = 0;
  assert.deepStrictEqual(queuePrev(q, 1), { pos: 0, restart: true });      // ya es la primera
  q.repeat = "all";
  assert.deepStrictEqual(queuePrev(q, 1), { pos: 2, restart: false });     // con repetir, da la vuelta
  assert.deepStrictEqual(queuePrev(makeQueue(tracks(1), 0, false, "all"), 1), { pos: 0, restart: true });
});

test("activar y desactivar el aleatorio no cambia la canción que suena", () => {
  const q = makeQueue(tracks(6), 3, false, "off");
  queueSetShuffle(q, true, seeded(3));
  assert.strictEqual(queueCurrent(q).id, ID(4));
  assert.strictEqual(q.pos, 0);
  assert.deepStrictEqual([...q.order].sort((a, b) => a - b), [0, 1, 2, 3, 4, 5]);
  q.pos = 2;                                        // suena otra del orden aleatorio
  const sonando = queueCurrent(q).id;
  queueSetShuffle(q, false);
  assert.strictEqual(queueCurrent(q).id, sonando);  // sigue la misma, ahora en orden natural
  assert.deepStrictEqual(q.order, [0, 1, 2, 3, 4, 5]);
  assert.strictEqual(q.shuffle, false);
});

test("recorrer una cola aleatoria completa reproduce cada canción una sola vez", () => {
  const q = makeQueue(tracks(10), 4, true, "off", seeded(11));
  const vistos = [queueCurrent(q).id];
  for (let p = queueNext(q, true); p !== -1; p = queueNext(q, true)) { q.pos = p; vistos.push(queueCurrent(q).id); }
  assert.strictEqual(vistos.length, 10);
  assert.strictEqual(new Set(vistos).size, 10);
  assert.strictEqual(vistos[0], ID(5));
});

test("nextRepeat cicla no -> todo -> una -> no", () => {
  assert.strictEqual(nextRepeat("off"), "all");
  assert.strictEqual(nextRepeat("all"), "one");
  assert.strictEqual(nextRepeat("one"), "off");
  assert.strictEqual(nextRepeat("raro"), "off");
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("ok   - " + name); }
  catch (e) { failed++; console.log("FAIL - " + name + "\n" + e.stack); }
}
console.log(failed ? "FALLARON " + failed : "TODOS OK (" + cases.length + ")");
process.exit(failed ? 1 : 0);
