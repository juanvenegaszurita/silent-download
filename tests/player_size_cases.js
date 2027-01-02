// Casos de prueba del cálculo del tamaño del video. Se ejecutan con Node junto al bloque
// <player-size> extraído de la página (ver tests/test_player_size.py).
const assert = require("assert");
const cases = [];
const test = (name, fn) => cases.push([name, fn]);

test("clampPos acota y tolera basura", () => {
  assert.strictEqual(clampPos(50), 50);
  assert.strictEqual(clampPos("30"), 30);
  assert.strictEqual(clampPos(-20), 0);
  assert.strictEqual(clampPos(500), 100);
  assert.strictEqual(clampPos(33.6), 34);
  assert.strictEqual(clampPos("abc"), 100);   // valor inválido guardado: tamaño máximo
  assert.strictEqual(clampPos(undefined), 100);
  assert.strictEqual(clampPos(NaN), 100);
  assert.strictEqual(clampPos(Infinity), 100);
});

test("el extremo pequeño es el mínimo de YouTube y el grande, todo el ancho disponible", () => {
  assert.strictEqual(playerWidth(0, 736), 356);
  assert.strictEqual(playerWidth(100, 736), 736);
  assert.strictEqual(playerWidth(50, 736), 546);
  assert.strictEqual(playerWidth(0, 2000), 356);
  assert.strictEqual(playerWidth(100, 2000), 2000);
});

test("la altura mantiene 16:9 pero nunca baja de 200 px", () => {
  assert.strictEqual(playerHeight(356), 200);
  assert.strictEqual(playerHeight(736), 414);
  assert.strictEqual(playerHeight(1280), 720);
  assert.strictEqual(playerHeight(200), 200);   // 16:9 daría 112: se fuerza el mínimo
  assert.strictEqual(playerHeight(250), 200);
});

test("en pantallas estrechas (móviles) el control sigue teniendo recorrido", () => {
  // con 324 px disponibles (un móvil típico) va de 200 a 324: antes quedaba deshabilitado
  assert.strictEqual(playerWidth(0, 324), 200);
  assert.strictEqual(playerWidth(100, 324), 324);
  assert.strictEqual(playerWidth(50, 324), 262);
  assert.strictEqual(playerHeight(playerWidth(0, 324)), 200);
  assert.strictEqual(playerHeight(playerWidth(100, 324)), 200);  // 324×200: queda un poco de margen negro
  assert.strictEqual(playerWidth(0, 355), 200);
  assert.strictEqual(playerWidth(0, 356), 356);
  assert.ok(playerWidth(100, 300) > playerWidth(0, 300));
});

test("sin ancho útil nunca baja de 200 px", () => {
  assert.strictEqual(playerWidth(100, 150), 200);
  assert.strictEqual(playerWidth(0, 200), 200);
  assert.strictEqual(playerWidth(100, 200), 200);  // sin recorrido (el control se desactiva)
  assert.strictEqual(playerWidth(0, 0), 200);
  assert.strictEqual(playerWidth(100, -5), 200);
});

test("archivos locales: el mínimo es 40 × 50 px", () => {
  const L = PLAYER_LIMITS.local;
  assert.strictEqual(playerWidth(0, 702, L), 40);
  assert.strictEqual(playerHeight(playerWidth(0, 702, L), L), 50);   // 40×50: el alto mínimo manda sobre el 16:9
  assert.strictEqual(playerWidth(100, 702, L), 702);
  assert.strictEqual(playerHeight(702, L), 395);
  assert.strictEqual(playerWidth(50, 702, L), 371);
  assert.strictEqual(playerHeight(89, L), 50);                       // 89×16:9 = 50: el cambio de regla
  assert.strictEqual(playerHeight(200, L), 113);                     // ya sin forzar 200 px
  // en un móvil (324 px) también hay recorrido completo, de 40 a 324
  assert.strictEqual(playerWidth(0, 324, L), 40);
  assert.strictEqual(playerWidth(100, 324, L), 324);
  assert.ok(playerWidth(1, 324, L) > 40);
});

test("YouTube mantiene su mínimo aunque se pase el límite local por error", () => {
  // sin `lim` (y con el de YouTube) no se baja de lo que exige YouTube: 200×200 visibles
  assert.strictEqual(playerWidth(0, 702), 356);
  assert.strictEqual(playerWidth(0, 702, PLAYER_LIMITS.youtube), 356);
  assert.strictEqual(playerHeight(356), 200);
  assert.strictEqual(playerHeight(playerWidth(0, 324)), 200);
  assert.strictEqual(playerWidth(0, 324), 200);
  assert.ok(PLAYER_LIMITS.local.minW < PLAYER_LIMITS.youtube.absW);
  assert.strictEqual(PLAYER_LIMITS.youtube.absW, 200);
});

test("con cualquier límite nunca pasa de lo disponible ni del mínimo propio", () => {
  for (const L of [PLAYER_LIMITS.youtube, PLAYER_LIMITS.local]) {
    for (let avail = 10; avail <= 2400; avail += 53) {
      for (let pos = -10; pos <= 110; pos += 9) {
        const w = playerWidth(pos, avail, L);
        assert.ok(w >= L.absW && w <= Math.max(avail, L.absW), "fuera de rango " + avail + "/" + pos);
        assert.ok(playerHeight(w, L) >= L.minH);
      }
    }
  }
});

test("crece de forma monótona con el control", () => {
  for (const avail of [360, 500, 736, 1000]) {
    let previous = 0;
    for (let pos = 0; pos <= 100; pos++) {
      const w = playerWidth(pos, avail);
      assert.ok(w >= previous, "decrece en pos " + pos + " avail " + avail);
      previous = w;
    }
  }
});

test("invariantes: siempre ≥200×200 y nunca más ancho que lo disponible", () => {
  for (let avail = 100; avail <= 2400; avail += 37) {
    for (let pos = -10; pos <= 110; pos += 7) {
      const w = playerWidth(pos, avail);
      const h = playerHeight(w);
      assert.ok(w >= 200 && h >= 200, "menor de 200 en avail " + avail + " pos " + pos);
      assert.ok(w <= Math.max(avail, 200), "excede el ancho en avail " + avail + " pos " + pos);
      if (w >= 356) { assert.ok(Math.abs(h - w * 9 / 16) <= 1, "no es 16:9"); }
    }
  }
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log("ok   - " + name); }
  catch (e) { failed++; console.log("FAIL - " + name + "\n" + e.stack); }
}
console.log(failed ? "FALLARON " + failed : "TODOS OK (" + cases.length + ")");
process.exit(failed ? 1 : 0);
