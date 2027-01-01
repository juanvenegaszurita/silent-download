// Casos de prueba de la capa de datos de «Mis listas». Se ejecutan con Node junto al
// bloque <lists-data> extraído de la página (ver tests/test_lists_data.py).
const assert = require("assert");

function memStore(initial) {
  const data = initial === undefined ? {} : { [LISTS_KEY]: initial };
  return { data, getItem: (k) => (k in data ? data[k] : null), setItem: (k, v) => { data[k] = v; } };
}
const ID = (n) => String(n).padStart(11, "0");
const track = (n, extra) => Object.assign({ id: ID(n), title: "Tema " + n, meta: "Canal · 3:00" }, extra || {});
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("cleanName limpia espacios, controles y largo", () => {
  assert.strictEqual(cleanName("  Rock   clásico \n "), "Rock clásico");
  assert.strictEqual(cleanName("a\u0000b\tc"), "a b c");
  assert.strictEqual(cleanName("x".repeat(100)).length, MAX_NAME);
  assert.strictEqual(cleanName(null), "");
  assert.strictEqual(cleanName("   "), "");
});

test("cleanTrack valida el id y recorta los textos", () => {
  assert.strictEqual(cleanTrack({ id: "corto", title: "x" }), null);
  assert.strictEqual(cleanTrack({ id: "a".repeat(11) + "!", title: "x" }), null);
  assert.strictEqual(cleanTrack(null), null);
  assert.strictEqual(cleanTrack({ id: 12345678901, title: "x" }), null);
  const t = cleanTrack({ id: ID(1), title: "t".repeat(500), meta: "m".repeat(500) });
  assert.strictEqual(t.title.length, 200);
  assert.strictEqual(t.meta.length, 120);
  assert.strictEqual(cleanTrack({ id: ID(1) }).title, ID(1));  // sin título se usa el id
});

test("loadLists tolera datos corruptos o manipulados", () => {
  assert.deepStrictEqual(loadLists(memStore()), []);
  assert.deepStrictEqual(loadLists(memStore("{no es json")), []);
  assert.deepStrictEqual(loadLists(memStore("{\"a\":1}")), []);
  const store = memStore(JSON.stringify([
    { id: "a", name: "Buena", tracks: [track(1), track(1), { id: "malo", title: "x" }, track(2)] },
    { id: "b", name: "   ", tracks: [] },            // sin nombre: se descarta
    { name: "Sin id", tracks: [] },                  // sin id: se descarta
    null,
    { id: "c", name: "<img src=x onerror=alert(1)>", tracks: "no-es-lista" },
  ]));
  const lists = loadLists(store);
  assert.deepStrictEqual(lists.map((l) => l.name), ["Buena", "<img src=x onerror=alert(1)>"]);
  assert.deepStrictEqual(lists[0].tracks.map((t) => t.id), [ID(1), ID(2)]);  // sin repetidos ni inválidos
  assert.deepStrictEqual(lists[1].tracks, []);
});

test("loadLists respeta los máximos", () => {
  const many = Array.from({ length: 80 }, (_, i) => ({ id: "l" + i, name: "L" + i, tracks: [] }));
  assert.strictEqual(loadLists(memStore(JSON.stringify(many))).length, MAX_LISTS);
  const big = [{ id: "a", name: "Grande", tracks: Array.from({ length: 150 }, (_, i) => track(i + 1)) }];
  assert.strictEqual(loadLists(memStore(JSON.stringify(big)))[0].tracks.length, MAX_TRACKS);
});

test("guardar y leer conserva el contenido; un almacenamiento lleno no rompe", () => {
  const store = memStore();
  const lists = [];
  const made = createList(lists, "Mi lista");
  addTracks(lists, made.list.id, [track(1), track(2)]);
  assert.strictEqual(saveLists(store, lists), true);
  assert.deepStrictEqual(loadLists(store), lists);
  const full = { getItem: () => null, setItem: () => { throw new Error("QuotaExceededError"); } };
  assert.strictEqual(saveLists(full, lists), false);
});

test("createList valida nombre, duplicados (sin importar mayúsculas) y máximo", () => {
  const lists = [];
  assert.ok(createList(lists, "   ").error);
  const a = createList(lists, "  Rock  ");
  assert.strictEqual(a.list.name, "Rock");
  assert.deepStrictEqual(a.list.tracks, []);
  assert.ok(createList(lists, "ROCK").error);
  assert.strictEqual(lists.length, 1);
  while (lists.length < MAX_LISTS) { createList(lists, "Lista " + lists.length); }
  assert.ok(createList(lists, "Una más").error);
  assert.strictEqual(lists.length, MAX_LISTS);
});

test("las listas reciben ids distintos", () => {
  const lists = [];
  for (let i = 0; i < 20; i++) { createList(lists, "L" + i); }
  assert.strictEqual(new Set(lists.map((l) => l.id)).size, 20);
});

test("renameList: permite cambiar mayúsculas de la misma lista, rechaza duplicados", () => {
  const lists = [];
  const a = createList(lists, "Rock").list;
  createList(lists, "Pop");
  assert.strictEqual(renameList(lists, a.id, "ROCK").list.name, "ROCK");
  assert.ok(renameList(lists, a.id, "pop").error);
  assert.ok(renameList(lists, a.id, "  ").error);
  assert.ok(renameList(lists, "no-existe", "X").error);
  assert.strictEqual(a.name, "ROCK");
});

test("deleteList", () => {
  const lists = [];
  const a = createList(lists, "A").list;
  createList(lists, "B");
  assert.strictEqual(deleteList(lists, a.id), true);
  assert.deepStrictEqual(lists.map((l) => l.name), ["B"]);
  assert.strictEqual(deleteList(lists, a.id), false);
});

test("addTracks: sin repetidos, ignora inválidos y avisa cuando se llena", () => {
  const lists = [];
  const a = createList(lists, "A").list;
  let r = addTracks(lists, a.id, [track(1), track(2), track(1), { id: "malo", title: "x" }]);
  assert.strictEqual(r.added, 2);
  assert.strictEqual(r.duplicates, 1);
  assert.strictEqual(r.full, false);
  r = addTracks(lists, a.id, [track(2)]);
  assert.strictEqual(r.added, 0);
  assert.strictEqual(r.duplicates, 1);
  r = addTracks(lists, a.id, Array.from({ length: 150 }, (_, i) => track(i + 10)));
  assert.strictEqual(a.tracks.length, MAX_TRACKS);
  assert.strictEqual(r.full, true);
  assert.strictEqual(r.added, MAX_TRACKS - 2);
  assert.ok(addTracks(lists, "no-existe", [track(1)]).error);
});

test("addTracks conserva el orden y limpia los campos", () => {
  const lists = [];
  const a = createList(lists, "A").list;
  addTracks(lists, a.id, [track(3), track(1, { title: "t".repeat(300) }), track(2)]);
  assert.deepStrictEqual(a.tracks.map((t) => t.id), [ID(3), ID(1), ID(2)]);
  assert.strictEqual(a.tracks[1].title.length, 200);
});

test("removeTrack y moveTrack", () => {
  const lists = [];
  const a = createList(lists, "A").list;
  addTracks(lists, a.id, [track(1), track(2), track(3), track(4)]);
  const order = () => a.tracks.map((t) => Number(t.id));
  assert.strictEqual(moveTrack(lists, a.id, 0, 2), true);
  assert.deepStrictEqual(order(), [2, 3, 1, 4]);
  assert.strictEqual(moveTrack(lists, a.id, 3, 2), true);
  assert.deepStrictEqual(order(), [2, 3, 4, 1]);
  assert.strictEqual(moveTrack(lists, a.id, 0, -1), false);   // fuera de rango: no cambia nada
  assert.strictEqual(moveTrack(lists, a.id, 3, 4), false);
  assert.strictEqual(moveTrack(lists, a.id, 9, 0), false);
  assert.strictEqual(moveTrack(lists, "no-existe", 0, 1), false);
  assert.deepStrictEqual(order(), [2, 3, 4, 1]);
  assert.strictEqual(removeTrack(lists, a.id, ID(4)), true);
  assert.strictEqual(removeTrack(lists, a.id, ID(4)), false);
  assert.deepStrictEqual(order(), [2, 3, 1]);
  assert.strictEqual(removeTrack(lists, "no-existe", ID(1)), false);
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("ok   - " + name); }
  catch (e) { failed++; console.log("FAIL - " + name + "\n" + e.stack); }
}
console.log(failed ? "FALLARON " + failed : "TODOS OK (" + cases.length + ")");
process.exit(failed ? 1 : 0);
