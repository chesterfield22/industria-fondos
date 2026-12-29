// Pruebas de sheets/alertas.gs con datos reales del 18/12/2026 (correr: node tests/alertas.test.js).
const fs = require('fs'), path = require('path'), assert = require('assert');
const A = require('../sheets/alertas.gs.js');
const R = (f) => fs.readFileSync(path.join(__dirname, f), 'utf8');
const REF = (f) => fs.readFileSync(path.join(__dirname, '..', 'ref', f), 'utf8');
let ok = 0;
const t = (nombre, fn) => { fn(); ok++; console.log('ok -', nombre); };
const cerca = (a, b, tol, msg) => assert(Math.abs(a - b) <= tol, `${msg}: ${a} vs ${b}`);

t('números y fechas en formato argentino y CSV', () => {
  assert.strictEqual(A.aNum_('6.320.130.916.555'), 6320130916555);
  assert.strictEqual(A.aNum_('22,0057'), 22.0057);
  assert.strictEqual(A.aNum_('0.0015'), 0.0015);
  assert(isNaN(A.aNum_('')));
  assert.strictEqual(A.aFecha_('18/12/2026'), '2026-12-18');
  assert.strictEqual(A.aFecha_('2026-12-18'), '2026-12-18');
  assert.strictEqual(A.aFecha_(new Date(2026, 11, 18)), '2026-12-18');
  assert.strictEqual(A.difDias_('2026-12-18', '2026-12-21'), 3);
});

t('CSV con comillas y comas', () => {
  const x = A.tabla_('a,b\n"x, y","z ""q"""\n');
  assert.deepStrictEqual(x, [{ a: 'x, y', b: 'z "q"' }]);
});

const costos = A.costosAnuales_(A.tabla_(REF('alertas_costos.csv')));
t('costo anual de la caución: comisión IOL 0,15% mensual + derechos BYMA 0,045% c/90 días, con IVA', () => {
  cerca(costos.caucion_ars_neta, (0.0015 * 365 / 30 + 0.00045 * 365 / 90) * 1.21, 1e-12, 'costo');
  cerca(costos.caucion_ars_neta, 0.02429, 1e-5, 'costo ~2,43%');
});

const tv = JSON.parse(R('fixtures/tasas_20261219.json'));
const caucion = { tasa: A.serieDeHoja_(tv, 'BYMA pesos prom. pond. %'), plazo: A.serieDeHoja_(tv, 'Plazo dias') };
const tamar = A.serieDeHoja_(tv, 'TAMAR bancos privados TNA %');
t('columnas por título; TAMAR toma su propia columna Fecha', () => {
  assert.strictEqual(caucion.tasa.find((x) => x.f === '2026-12-18').v, 22.0057);
  assert.strictEqual(caucion.plazo.find((x) => x.f === '2026-12-18').v, 3);
  assert.strictEqual(tamar.find((x) => x.f === '2026-12-17').v, 25.375);
});

t('caución capitalizada en la ventana devengada (mes: 1/12 a 21/12 = 20 días) coincide con el cálculo manual', () => {
  const c = A.caucionVentana_(caucion.tasa, caucion.plazo, '2026-12-01', '2026-12-21', 0);
  assert.strictEqual(c.dias, 20); assert.strictEqual(c.cubiertos, 20);
  cerca(c.tna, 0.2367, 0.0001, 'TNA bruta del mes');
  const n = A.caucionVentana_(caucion.tasa, caucion.plazo, '2026-12-01', '2026-12-21', costos.caucion_ars_neta);
  cerca(c.tna - n.tna, costos.caucion_ars_neta, 0.0005, 'la neta descuenta los costos');
  const s = A.caucionVentana_(caucion.tasa, caucion.plazo, '2026-12-14', '2026-12-21', 0);
  cerca(s.tna, 0.2279, 0.0001, 'TNA bruta 7 días');
});

const cer = A.serieDeHoja_(JSON.parse(R('fixtures/cer_20261219.json')), 'CER real (BCRA)');
const merval = A.tabla_(R('fixtures/bench_merval.csv')).map((r) => ({ f: A.aFecha_(r.fecha), v: A.aNum_(r.cierre), q: r.quiebre === '1' }));
t('Merval: rendimiento en la ventana y cambio de base (MSCI) detectado', () => {
  cerca(A.rendIndice_(merval, '2026-12-11', '2026-12-18').rend, 0.0928, 0.0001, 'Merval 7d');
  assert(A.rendIndice_(merval, '2025-12-18', '2026-12-18').quiebre, 'el 365d cruza el cambio de base');
});
t('quiebre de índice marcado desde una serie de planilla', () => {
  const s = A.marcarQuiebres_(merval.map((x) => ({ f: x.f, v: x.v })), 0.5);
  assert.deepStrictEqual(s.filter((x) => x.q).map((x) => x.f), merval.filter((x) => x.q).map((x) => x.f));
});
t('CER en la ventana', () => {
  const r = A.rendIndice_(cer, '2026-11-18', '2026-12-18');
  assert(r && r.rend > 0 && r.rend < 0.05, 'CER 30d razonable: ' + (r && r.rend));
});

const pf = A.pfUsdResumen_(A.tabla_(R('fixtures/bench_pf_usd.csv')));
t('plazo fijo USD: una tasa por banco (su plazo mínimo)', () => {
  assert(pf.n >= 1 && pf.mediana > 0 && pf.mediana < 0.1);
});

// mensaje completo
const param = {};
A.tabla_(REF('alertas_parametros.csv')).forEach((r) => { const n = A.aNum_(r.valor); param[r.clave] = isFinite(n) && !/\|/.test(r.valor) ? n : r.valor; });
Object.assign(param, { titulo: 'Rendimientos FCI IOL', leyenda: 'Rendimientos pasados no garantizan rendimientos futuros.', margen_benchmark: 0, pf_usd_min_dias: 30,
  nota_pie: 'Las posiciones pueden diferir del ranking de 1816: cada uno arma sus segmentos con su propio criterio sobre qué fondos incluye en cada uno.' });
const reglas = {}; A.tabla_(REF('alertas_subtipos.csv')).forEach((r) => { reglas[r.subtipo] = r; });
const ctx = { param, reglas, filas: A.tabla_(R('fixtures/alertas_fondos.csv')), benchDef: A.tabla_(REF('alertas_benchmarks.csv')),
  costos, caucion, tamar, cer, merval, pfUsd: pf };
ctx.bench = A.construirBench_(ctx);
const M = A.armarMensaje_(ctx), msg = M.plano;
if (process.env.VER) console.log(msg);
if (process.env.JSON) console.log(JSON.stringify({ blocks: M.blocks }));
const compartir = msg.split('SOLO PARA VOS')[0];

t('Cash: 7 días se destaca (#4 de 69 y sobre la caución neta de costos)', () => {
  assert(/\*7 días\*   37,4% TNA   :medal: #4 de 69\n      ↳ \+17,0 pp vs caución neta \(20,4%\)/.test(compartir), 'ranking y caución 7d');
});
t('Potenciado: 7 días #11 de 142; contra Merval no se destaca (perdió)', () => {
  assert(/\*7 días\*   5,74%   :medal: #11 de 142/.test(compartir));
  assert(!/vs Merval/.test(compartir), 'no debe destacar Merval');
});
t('Dólar Ahorro Plus: año #13 de 54 y sobre la mediana; nada de 7 días (rinde abajo de la mediana)', () => {
  assert(/\*Año\*   4,18%   :medal: #13 de 54\n      ↳ sobre la mediana de comparables/.test(compartir));
  assert(!/IOL Dólar Ahorro Plus\*\n[^*]*\*7 días\*/.test(compartir));
});
t('controles: cambio de base del Merval informado; ventanas cortas del DAP no se comparan con plazo fijo', () => {
  assert(/cambio de base del índice/.test(msg));
  assert(!/pf_usd: sin dato/.test(msg));
});
t('envío: 9:30 hábil con el preliminar; corrección sólo si la revisada cambia lo sugerido', () => {
  const base = { corte: '2026-12-18', estado: 'preliminar', dia: 1, hora: '09:31', hora_envio: '09:30', dias_envio: '1-5',
    correccion: 'si', enviado: '2026-12-17', sugeridoPrev: 'a', corregido: '', sugerido: 'b' };
  assert.strictEqual(A.decidirEnvio_(base), 'enviar');
  assert.strictEqual(A.decidirEnvio_({ ...base, hora: '09:29' }), '', 'antes de hora');
  assert.strictEqual(A.decidirEnvio_({ ...base, dia: 6 }), '', 'sábado');
  const ya = { ...base, enviado: '2026-12-18', sugeridoPrev: 'b' };
  assert.strictEqual(A.decidirEnvio_(ya), '', 'ya mandado, sigue preliminar');
  assert.strictEqual(A.decidirEnvio_({ ...ya, estado: 'definitivo' }), '', 'revisada sin cambios en lo sugerido');
  assert.strictEqual(A.decidirEnvio_({ ...ya, estado: 'definitivo', sugerido: 'c' }), 'corregir');
  assert.strictEqual(A.decidirEnvio_({ ...ya, estado: 'definitivo', sugerido: 'c', corregido: '2026-12-18' }), '', 'una sola corrección');
  assert.strictEqual(A.decidirEnvio_({ ...ya, estado: 'definitivo', sugerido: 'c', correccion: 'no' }), '');
  assert.strictEqual(A.horaTxt_('9:30'), '09:30');
});
t('envío: la noche del corte no se manda; sale a las 9:30 del día hábil siguiente de los FCI', () => {
  const cal = [['2026-12-23', '2026-12-28'], ['2026-12-28', '2026-12-29'], ['2026-12-30', '2027-01-04']].map((x) => ({ fecha: x[0], proximo_habil: x[1] }));
  const o = (corte, hoy, dia, hora) => A.decidirEnvio_({ corte, estado: 'preliminar', hoy, desde: A.diaEnvio_(corte, cal), dia, hora, hora_envio: '09:30',
    dias_envio: '1-5', correccion: 'si', enviado: '2026-12-22', sugeridoPrev: 'a', corregido: '', sugerido: 'b' });
  assert.strictEqual(o('2026-12-28', '2026-12-28', 1, '21:13'), '', 'misma noche');
  assert.strictEqual(o('2026-12-28', '2026-12-29', 2, '09:15'), '', 'antes de hora');
  assert.strictEqual(o('2026-12-28', '2026-12-29', 2, '09:30'), 'enviar');
  assert.strictEqual(o('2026-12-23', '2026-12-24', 4, '10:00'), '', '24/12: los FCI no operan');
  assert.strictEqual(o('2026-12-23', '2026-12-28', 1, '09:30'), 'enviar');
  assert.strictEqual(o('2026-12-30', '2027-01-04', 1, '09:30'), 'enviar');
  assert.strictEqual(A.diaEnvio_('2026-12-29', null), '2026-12-30', 'sin calendario: el día siguiente');
  assert.strictEqual(A.diaEnvio_('2026-12-29', cal), '2026-12-30');
});
t('bloques dentro de los límites de Slack', () => {
  const B = M.blocks;
  assert(B.length <= 50, 'bloques: ' + B.length);
  assert(B[0].type === 'header' && B[0].text.text.length <= 150);
  B.forEach((b) => {
    if (b.text) assert(b.text.text.length <= 3000, 'sección larga');
    if (b.fields) { assert(b.fields.length <= 10); b.fields.forEach((f) => assert(f.text.length <= 2000)); }
  });
  assert(/Cierre del viernes 18\/12\/2026/.test(msg));
  assert(/pueden diferir del ranking de 1816/.test(msg), 'nota sobre 1816 al pie');
});
t('moneda de cada fondo, tomada del CSV; el pie no usa #palabra (Slack la convierte en canal)', () => {
  assert(/:small_blue_diamond: \*IOL Cash Management\*  ·  _rendimientos en ARS_/.test(msg));
  assert(/:small_blue_diamond: \*IOL Dólar Ahorro Plus\*  ·  _rendimientos en USD_/.test(msg));
  assert(/Clase E  ·  RF USD Disc  ·  en USD/.test(msg));
  assert(!/#[a-z]/i.test(M.blocks[M.blocks.length - 1].elements[0].text), 'el pie no debe tener #texto');
});
console.log(`\n${ok} pruebas ok\n\n----- MENSAJE -----\n${msg}`);
