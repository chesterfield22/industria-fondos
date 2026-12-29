/**
 * Alertas de rendimiento de los FCI IOL -> Slack (#alertas-fci-iol).
 *
 * Va en el proyecto de Apps Script de la planilla "Industria Fondos" (Extensiones > Apps Script), como archivo
 * "alertas.gs". Se instala una vez con alertasInstalar() (ver docs/alertas.md).
 *
 * Qué hace
 *   1. Lee de la rama data del repo (URL base en _cfg!B1): meta.csv, alertas_fondos.csv (rendimientos, TNA sobre días
 *      devengados, posiciones y comparables, calculados por el pipeline), la configuración de reglas
 *      (alertas_subtipos.csv, alertas_benchmarks.csv, alertas_costos.csv, alertas_parametros.csv) y los benchmarks de
 *      mercado (bench_merval.csv, bench_pf_usd.csv).
 *   2. Lee las series propias: caución y TAMAR de la hoja _tasas (planilla Analisis vía IMPORTRANGE) y CER de la hoja
 *      CER de la planilla Curva Pesos. Las columnas se buscan por su título, no por su posición.
 *   3. Calcula cada benchmark en la MISMA ventana de cada rendimiento (para la caución: capitalizada en los días
 *      devengados del fondo y neta de la comisión de IOL y los derechos de mercado de BYMA, con IVA).
 *   4. Arma el mensaje: "Sugerido para canales" (sólo lo que cumple las reglas) y "Solo para vos" (la foto completa y
 *      los controles), y lo manda por webhook: los días hábiles a la mañana (hora_envio) con el último corte publicado
 *      (el preliminar de la noche anterior), y una corrección a la tarde sólo si la planilla revisada cambia lo sugerido.
 *
 * Nada de criterio está escrito acá: reglas y parámetros vienen de los CSV del repo (ref/alertas_*.csv) y de la hoja
 * _alertas_cfg (dónde están las series propias). El webhook va en Propiedades del script (SLACK_WEBHOOK_URL), nunca en
 * la planilla ni en el código.
 */

// ------------------------------------------------------------------------------------------------ utilidades puras
function parseCsv_(txt) {
  var rows = [], row = [], f = '', q = false;
  for (var i = 0; i < txt.length; i++) {
    var c = txt[i];
    if (q) {
      if (c === '"') { if (txt[i + 1] === '"') { f += '"'; i++; } else q = false; }
      else f += c;
    } else if (c === '"') q = true;
    else if (c === ',') { row.push(f); f = ''; }
    else if (c === '\n') { row.push(f); rows.push(row); row = []; f = ''; }
    else if (c !== '\r') f += c;
  }
  if (f !== '' || row.length) { row.push(f); rows.push(row); }
  return rows;
}

function tabla_(txt) {
  var r = parseCsv_(txt).filter(function (x) { return x.length > 1 || x[0] !== ''; });
  var h = r[0];
  return r.slice(1).map(function (x) { var o = {}; h.forEach(function (k, i) { o[k] = x[i]; }); return o; });
}

/** Número desde número, '1234.5' (CSV) o '1.234,5' (es-AR). '' -> NaN. */
function aNum_(v) {
  if (typeof v === 'number') return v;
  if (v === null || v === undefined) return NaN;
  var s = String(v).trim();
  if (s === '') return NaN;
  if (/,/.test(s)) s = s.replace(/\./g, '').replace(',', '.');      // es-AR: 1.234,5
  else if ((s.match(/\./g) || []).length > 1) s = s.replace(/\./g, '');  // es-AR sin decimales: 6.320.130
  var n = Number(s);
  return isFinite(n) ? n : NaN;
}

/** Fecha 'YYYY-MM-DD' (clave de comparación) desde Date, 'YYYY-MM-DD', 'dd/mm/yyyy' o serie de Sheets. */
function aFecha_(v) {
  if (v === null || v === undefined || v === '') return null;
  if (Object.prototype.toString.call(v) === '[object Date]') {
    if (isNaN(v)) return null;
    return v.getFullYear() + '-' + ('0' + (v.getMonth() + 1)).slice(-2) + '-' + ('0' + v.getDate()).slice(-2);
  }
  if (typeof v === 'number') return aFecha_(new Date(Date.UTC(1899, 11, 30) + v * 864e5 + 12 * 36e5));
  var s = String(v).trim(), m;
  if ((m = s.match(/^(\d{4})-(\d{2})-(\d{2})/))) return m[1] + '-' + m[2] + '-' + m[3];
  if ((m = s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/))) return m[3] + '-' + ('0' + m[2]).slice(-2) + '-' + ('0' + m[1]).slice(-2);
  return null;
}

function sumarDias_(f, n) {
  var d = new Date(f + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

function difDias_(a, b) { return Math.round((new Date(b + 'T12:00:00Z') - new Date(a + 'T12:00:00Z')) / 864e5); }

/** Serie ordenada [{f, v}] -> último valor con fecha <= f. */
function valorAl_(serie, f) {
  var lo = 0, hi = serie.length - 1, r = null;
  while (lo <= hi) { var m = (lo + hi) >> 1; if (serie[m].f <= f) { r = serie[m]; lo = m + 1; } else hi = m - 1; }
  return r;
}

/** Columnas de una matriz de valores (fila 0 = títulos). La fecha de una columna es la columna 'Fecha' más cercana a
 *  su izquierda (en _tasas hay varios bloques fecha-valor). */
function serieDeHoja_(valores, titulo, tituloFecha) {
  var h = valores[0].map(function (x) { return String(x).trim(); });
  var j = h.indexOf(titulo);
  if (j < 0) throw new Error('No encuentro la columna "' + titulo + '"');
  var jf = -1;
  for (var k = j - 1; k >= 0; k--) if (h[k] === (tituloFecha || 'Fecha')) { jf = k; break; }
  if (jf < 0) throw new Error('No encuentro la columna de fecha de "' + titulo + '"');
  var out = [];
  for (var i = 1; i < valores.length; i++) {
    var f = aFecha_(valores[i][jf]), v = aNum_(valores[i][j]);
    if (f && isFinite(v)) out.push({ f: f, v: v, fila: i });
  }
  out.sort(function (a, b) { return a.f < b.f ? -1 : a.f > b.f ? 1 : 0; });
  return out;
}

// ------------------------------------------------------------------------------------------------ benchmarks
/** Costo anual (TNA) de cada componente neto: tasa prorrateada por período, más IVA. */
function costosAnuales_(costos) {
  var o = {};
  costos.forEach(function (c) {
    var t = aNum_(c.tasa) * 365 / aNum_(c.periodo_dias) * (1 + (aNum_(c.iva) || 0));
    o[c.aplica_a] = (o[c.aplica_a] || 0) + t;
  });
  return o;
}

/** Caución capitalizada en [desde, hasta): cada rueda t coloca a su tasa por su plazo (recortado a la ventana).
 *  tasaSerie y plazoSerie: [{f, v}] en %. costoAnual: TNA en tanto por uno. Devuelve {tna, rend, dias, cubiertos}. */
function caucionVentana_(tasaSerie, plazoSerie, desde, hasta, costoAnual) {
  var dias = difDias_(desde, hasta), g = 1, cub = 0;
  var pl = {}; plazoSerie.forEach(function (x) { pl[x.f] = x.v; });
  var f = desde;
  while (f < hasta) {
    var x = tasaSerie.filter(function (s) { return s.f === f; })[0];
    if (!x) { f = sumarDias_(f, 1); continue; }       // fin de semana o feriado: lo cubre el plazo de la rueda anterior
    var p = pl[f] || 1;
    var fin = sumarDias_(f, p) > hasta ? hasta : sumarDias_(f, p);
    var n = difDias_(f, fin);
    g *= 1 + (x.v / 100 - (costoAnual || 0)) * n / 365;
    cub += n; f = fin;
  }
  return { rend: g - 1, tna: (g - 1) * 365 / dias, dias: dias, cubiertos: cub };
}

/** Promedio simple de una tasa publicada (TAMAR) en [desde, hasta): para cada día, el último dato publicado. */
function promedioTasa_(serie, desde, hasta) {
  var s = 0, n = 0, f = desde;
  while (f < hasta) { var x = valorAl_(serie, f); if (x) { s += x.v; n++; } f = sumarDias_(f, 1); }
  return n ? { tna: s / n / 100, dias: n } : null;
}

/** Rendimiento de un índice (CER, Merval) entre dos fechas (último dato <= cada fecha). */
function rendIndice_(serie, desde, hasta) {
  var a = valorAl_(serie, desde), b = valorAl_(serie, hasta);
  if (!a || !b || a.v <= 0) return null;
  var q = serie.filter(function (x) { return x.q && x.f > a.f && x.f <= b.f; })[0];
  if (q) return { quiebre: q.f };                 // cambio de base dentro de la ventana: no se mide
  return { rend: b.v / a.v - 1, f0: a.f, f1: b.f };
}

/** Marca cambios de base de un índice: variación diaria mayor al umbral (p. ej. S&P Merval -> MSCI Merval). */
function marcarQuiebres_(serie, umbral) {
  for (var i = 1; i < serie.length; i++) serie[i].q = Math.abs(serie[i].v / serie[i - 1].v - 1) > umbral;
  return serie;
}

/** TEA de plazo fijo en USD por banco: para cada entidad, la tasa de su plazo mínimo (el más líquido). */
function pfUsdResumen_(filas) {
  var por = {};
  filas.forEach(function (r) {
    var e = r.entidad, tea = aNum_(r.tea), p = aNum_(r.plazo_min_dias);
    if (!e || !isFinite(tea)) return;
    p = isFinite(p) ? p : 9999;
    if (!por[e] || p < por[e].p || (p === por[e].p && tea > por[e].tea)) por[e] = { tea: tea, p: p };
  });
  var v = Object.keys(por).map(function (k) { return { entidad: k, tea: por[k].tea }; }).sort(function (a, b) { return b.tea - a.tea; });
  if (!v.length) return null;
  var t = v.map(function (x) { return x.tea; }).sort(function (a, b) { return a - b; });
  var med = t.length % 2 ? t[(t.length - 1) / 2] : (t[t.length / 2 - 1] + t[t.length / 2]) / 2;
  return { n: v.length, mediana: med, mejor: v[0], fuente: filas[0].fuente };
}

// ------------------------------------------------------------------------------------------------ reglas y mensaje
function cap_(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
var HZ_TXT_ = { '1d': 'el día', '7d': '7 días', 'MTD': 'el mes', '30d': '30 días', '90d': '90 días', 'YTD': 'el año', '365d': '365 días' };

function pct_(x, dec) {
  if (x === null || x === undefined || !isFinite(x)) return 's/d';
  return (x * 100).toFixed(dec === undefined ? 2 : dec).replace('.', ',') + '%';
}
function pp_(x) { return (x >= 0 ? '+' : '−') + Math.abs(x * 100).toFixed(1).replace('.', ',') + ' pp'; }
function fechaTxt_(f) { return f.slice(8, 10) + '/' + f.slice(5, 7) + '/' + f.slice(0, 4); }

/**
 * Evalúa las reglas de un fondo. fila: registro de alertas_fondos.csv. regla: fila de alertas_subtipos.csv.
 * bench: {nombre -> función(fila) -> {valor comparable, texto}}. Devuelve {destacados:[texto], controles:[texto], bench:{}}.
 */
function evaluar_(fila, regla, ctx) {
  var p = ctx.param, res = { valor: '', rank: '', destacados: [], aparte: [], controles: [], bench: {} };
  var valor = aNum_(fila.valor), rend = aNum_(fila.rend), tna = aNum_(fila.tna), pos = aNum_(fila.pos), n = aNum_(fila.n);
  var esTna = fila.metrica === 'tna', h = fila.horizonte;
  if (!isFinite(valor)) { res.controles.push('sin dato'); return res; }
  if (fila.salto === 'salto') res.controles.push('salto de valuación en el día (' + aNum_(fila.salto_ratio).toFixed(1).replace('.', ',') + '× la mediana diaria): no se publica');
  if (fila.dato_al_corte === 'False') res.controles.push('el fondo no informó la fecha de corte');
  var publicable = valor > 0 && fila.salto !== 'salto' && fila.dato_al_corte !== 'False';
  res.valor = esTna ? pct_(tna, 1) + ' TNA' : pct_(rend);
  String(regla.criterios).split('|').forEach(function (c) {
    if (c === 'ranking') {
      if (publicable && isFinite(pos) && (pos <= p.top_n || pos / n <= p.top_cuartil)) res.rank = (pos === 1 ? ':first_place_medal:' : ':medal:') + ' #' + pos + ' de ' + n;
    } else if (c === 'sobre_mediana') {
      var med = aNum_(fila.mediana);
      if (publicable && valor > med) res.destacados.push('sobre la mediana de comparables (' + pct_(med) + ')');
    } else if (c === 'vol_baja') {
      var pv = aNum_(fila.pos_vol), nv = aNum_(fila.n_vol);
      if (h === ctx.hzVol && isFinite(pv) && pv / nv <= p.top_cuartil)
        res.aparte.push('*Volatilidad 90 días*   ' + pct_(aNum_(fila.vol_90d)) + '  ·  :shield: la #' + pv + ' más baja de ' + nv);
    } else if (ctx.bench[c]) {
      var b = ctx.bench[c](fila);
      if (!b || b.omitir) return;
      if (b.sinDato) { res.controles.push(b.nombre + ': ' + b.sinDato); return; }
      res.bench[c] = b;
      if (b.incompleto) res.controles.push(b.nombre + ': ' + b.incompleto);
      var dif = b.comparar - b.valor;            // fondo - benchmark, en la misma unidad
      if (publicable && dif > (p.margen_benchmark || 0) && !b.incompleto) res.destacados.push(b.frase(dif));
    }
  });
  return res;
}

function etiq_(ctx, id) {
  var d = (ctx.benchDef || []).filter(function (b) { return b.benchmark === id; })[0];
  return d ? (d.etiqueta || d.nombre) : id;
}

function construirBench_(ctx) {
  var B = {};
  B.caucion_neta = function (f) {
    if (f.metrica !== 'tna' || !ctx.caucion) return null;
    var c = caucionVentana_(ctx.caucion.tasa, ctx.caucion.plazo, aFecha_(f.dev_desde), aFecha_(f.dev_hasta), ctx.costos.caucion_ars_neta || 0);
    var o = { nombre: etiq_(ctx, 'caucion_neta'), valor: c.tna, comparar: aNum_(f.tna) };
    if (c.cubiertos < c.dias) o.incompleto = 'faltan ' + (c.dias - c.cubiertos) + ' días de caución en la ventana';
    o.frase = function (d) { return pp_(d) + ' vs ' + o.nombre + ' (' + pct_(c.tna, 1) + ')'; };
    return o;
  };
  B.tamar = function (f) {
    if (f.metrica !== 'tna' || !ctx.tamar) return null;
    var t = promedioTasa_(ctx.tamar, aFecha_(f.dev_desde), aFecha_(f.dev_hasta));
    if (!t) return null;
    var nom = etiq_(ctx, 'tamar');
    return { nombre: nom, valor: t.tna, comparar: aNum_(f.tna),
      frase: function (d) { return pp_(d) + ' vs ' + nom + ' (' + pct_(t.tna, 1) + ')'; } };
  };
  function indice(nombre, serie) {
    return function (f) {
      if (!serie) return null;
      var r = rendIndice_(serie, aFecha_(f.fecha_base), aFecha_(f.fecha_fin));
      if (!r) return null;
      if (r.quiebre) return { nombre: nombre, sinDato: 'cambio de base del índice el ' + fechaTxt_(r.quiebre) + ', no se compara' };
      var o = { nombre: nombre, valor: r.rend, comparar: aNum_(f.rend),
        frase: function (d) { return pp_(d) + ' vs ' + nombre + ' (' + pct_(r.rend) + ')'; } };
      if (r.f1 < aFecha_(f.fecha_fin)) o.incompleto = 'último dato de ' + nombre + ' al ' + fechaTxt_(r.f1);
      return o;
    };
  }
  var comp = {};
  ctx.benchDef.forEach(function (b) { (comp[b.benchmark] = comp[b.benchmark] || []).push(b); });
  var series = { cer: ctx.cer, merval: ctx.merval };
  Object.keys(comp).forEach(function (k) {
    if (B[k]) return;
    var partes = comp[k];
    if (partes.length === 1 && series[partes[0].componente] !== undefined) { B[k] = indice(etiq_(ctx, k), series[partes[0].componente]); return; }
    if (partes.every(function (x) { return series[x.componente] !== undefined; })) {
      B[k] = function (f) {
        var s = 0, inc = [];
        for (var i = 0; i < partes.length; i++) {
          var o = indice(partes[i].componente, series[partes[i].componente])(f);
          if (!o) return null;
          if (o.sinDato) return { nombre: partes[0].nombre, sinDato: o.sinDato };
          if (o.incompleto) inc.push(o.incompleto);
          s += aNum_(partes[i].peso) * o.valor;
        }
        var nom = etiq_(ctx, k);
        return { nombre: nom, valor: s, comparar: aNum_(f.rend), incompleto: inc.join('; '),
          frase: function (d) { return pp_(d) + ' vs ' + nom + ' (' + pct_(s) + ')'; } };
      };
    }
  });
  B.pf_usd = function (f) {
    if (!ctx.pfUsd) return null;
    var dias = aNum_(f.dias_corridos);
    if (!(dias >= ctx.param.pf_usd_min_dias)) return { omitir: true };    // anualizar ventanas cortas no tiene sentido
    var tea = Math.pow(1 + aNum_(f.rend), 365 / dias) - 1, pf = ctx.pfUsd;
    var nom = etiq_(ctx, 'pf_usd');
    return { nombre: nom, valor: pf.mediana, comparar: tea,
      frase: function (d) {
        return pct_(tea, 1) + ' anual vs ' + pct_(pf.mediana, 1) + ' del ' + nom;
      } };
  };
  return B;
}

var DIAS_ = ['domingo', 'lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado'];
var HZ_CORTO_ = { '1d': 'Día', '7d': '7 días', 'MTD': 'Month to date', '30d': '30 días', '90d': '90 días', 'YTD': 'Año', '365d': '365 días' };

function mk_(t) { return { type: 'mrkdwn', text: t }; }
function seccion_(t, campos) { var b = { type: 'section', text: mk_(t) }; if (campos && campos.length) b.fields = campos.map(mk_); return b; }
function contexto_txt_(t) { return { type: 'context', elements: [mk_(t)] }; }

/**
 * Arma el mensaje en bloques de Slack (Block Kit). Devuelve {text, blocks, plano}: text es el aviso de la notificación,
 * plano el contenido entero en texto (para pruebas). Deja en ctx.sugerido lo que se sugiere compartir (para detectar
 * cambios con la planilla revisada).
 */
function armarMensaje_(ctx) {
  var filas = ctx.filas, reglas = ctx.reglas, p = ctx.param;
  var fondos = [];
  filas.forEach(function (f) { if (fondos.indexOf(f.fondo) < 0) fondos.push(f.fondo); });
  var corte = aFecha_(filas[0].fecha_corte), estado = filas[0].estado_corte;
  var dia = DIAS_[new Date(corte + 'T12:00:00Z').getUTCDay()];
  var sug = [], priv = [];
  fondos.forEach(function (fo) {
    var ff = filas.filter(function (f) { return f.fondo === fo; });
    var regla = reglas[ff[0].subtipo];
    if (!regla) return;
    var hz = String(regla.horizontes_diario).split('|');
    var esTna = ff[0].metrica === 'tna';
    var dest = [], campos = [], ctrl = [];
    ctx.hzVol = hz.indexOf('30d') >= 0 ? '30d' : hz[hz.length - 1];    // la vol 90d se informa una sola vez por fondo
    hz.forEach(function (h) {
      var f = ff.filter(function (x) { return x.horizonte === h; })[0];
      if (!f) return;
      var ev = evaluar_(f, regla, ctx);
      if (ev.rank || ev.destacados.length)
        dest.push('*' + HZ_CORTO_[h] + '*   ' + ev.valor + (ev.rank ? '   ' + ev.rank : '') +
          (ev.destacados.length ? '\n      ↳ ' + ev.destacados.join('  ·  ') : ''));
      ev.aparte.forEach(function (d) { dest.push(d); });
      ev.controles.forEach(function (c) { ctrl.push(HZ_CORTO_[h] + ': ' + c); });
      var med = esTna ? pct_(aNum_(f.mediana), 1) : pct_(aNum_(f.mediana));
      var bs = Object.keys(ev.bench).map(function (k) { var b = ev.bench[k]; return b.nombre + ' ' + pp_(b.comparar - b.valor); });
      campos.push('*' + HZ_CORTO_[h] + '*  ' + ev.valor + '  `#' + f.pos + '/' + f.n + '`\n' +
        'mediana ' + med + (esTna ? '  ·  ' + f.dias_dev + ' días dev.' : '') + (bs.length ? '\n' + bs.join('  ·  ') : ''));
    });
    var mon = ff[0].moneda ? String(ff[0].moneda).trim() : '';
    if (dest.length) sug.push({ fondo: fo, moneda: mon, lineas: dest });
    var conv = ff[0].convencion === 'proximo_habil' ? 'devenga hasta el próximo hábil' : ff[0].convencion === 'dia' ? 'devenga al día' : '';
    priv.push({ fondo: fo, sub: ff[0].clase.replace(fo, '').replace(/^\s*-\s*/, '') + '  ·  ' + ff[0].subtipo + (mon ? '  ·  en ' + mon : '') + '  ·  ' +
      (esTna ? 'TNA sobre días devengados' + (conv ? ' (' + conv + ')' : '') : 'rendimiento directo'), campos: campos, ctrl: ctrl });
  });
  ctx.sugerido = sug.map(function (x) { return x.fondo + '\n' + x.lineas.join('\n'); }).join('\n\n');

  var B = [];
  B.push({ type: 'header', text: { type: 'plain_text', text: ':bar_chart:  ' + p.titulo, emoji: true } });
  B.push(contexto_txt_('*Cierre del ' + dia + ' ' + fechaTxt_(corte) + '*   ·   ' + (estado === 'preliminar'
    ? ':hourglass_flowing_sand: corte CNV preliminar; si la planilla revisada cambia lo sugerido, llega una corrección'
    : ':white_check_mark: planilla revisada de la CNV')));
  B.push({ type: 'divider' });
  B.push(seccion_(':mega:  *PARA COMPARTIR*'));
  if (sug.length) {
    sug.forEach(function (x, i) { if (i) B.push({ type: 'divider' }); B.push(seccion_(':small_blue_diamond: *' + x.fondo + '*' + (x.moneda ? '  ·  _rendimientos en ' + x.moneda + '_' : '') + '\n' + x.lineas.map(function (l) { return '>' + l; }).join('\n'))); });
    B.push(contexto_txt_('_' + p.leyenda + '_'));
  } else {
    B.push(seccion_('_Hoy no hay nada que cumpla las reglas para compartir._'));
  }
  B.push({ type: 'divider' });
  B.push(seccion_(':lock:  *SOLO PARA VOS*'));
  priv.forEach(function (x, i) {
    if (i) B.push({ type: 'divider' });
    B.push(seccion_(':small_blue_diamond: *' + x.fondo + '*\n_' + x.sub + '_', x.campos.slice(0, 10)));
    if (x.ctrl.length) B.push(contexto_txt_(':warning: ' + x.ctrl.join('\n:warning: ')));
  });
  B.push({ type: 'divider' });
  B.push(contexto_txt_('`#4/69`: puesto 4 entre 69 fondos del mismo subtipo con AUM ≥ ARS ' + (p.aum_min_fondo_ars / 1e9).toFixed(0) +
    '.000 M que informaron el corte.  Caución: VWAP próximo hábil, capitalizada en los días devengados del fondo y neta de ' +
    pct_(ctx.costos.caucion_ars_neta || 0, 2) + ' anual de costos (comisión IOL + derechos BYMA, con IVA).' +
    (ctx.pfUsd ? '  ' + cap_(etiq_(ctx, 'pf_usd')) + ': mediana de la TEA de ' + ctx.pfUsd.n + ' bancos (' + ctx.pfUsd.fuente + '); mejor ' +
      pct_(ctx.pfUsd.mejor.tea, 1) + ', ' + ctx.pfUsd.mejor.entidad + '.' : '') + (p.nota_pie ? '  ' + p.nota_pie : '')));

  var plano = B.map(function (b) {
    var t = b.text ? b.text.text : '';
    if (b.fields) t += '\n' + b.fields.map(function (f) { return f.text; }).join('\n');
    if (b.elements) t += b.elements.map(function (e) { return e.text; }).join('\n');
    return t;
  }).join('\n');
  return { text: p.titulo + ' · cierre ' + fechaTxt_(corte) + (estado === 'preliminar' ? ' (preliminar)' : ''), blocks: B, plano: plano };
}

function pad_(s, n) { s = String(s); return s.length >= n ? s + ' ' : s + new Array(n - s.length + 1).join(' '); }

// ------------------------------------------------------------------------------------------------ Apps Script
function cfgAlertas_() {
  var ss = SpreadsheetApp.getActive();
  var sh = ss.getSheetByName('_alertas_cfg');
  if (!sh) throw new Error('Falta la hoja _alertas_cfg (correr alertasInstalar)');
  var o = {};
  sh.getDataRange().getValues().slice(1).forEach(function (r) { if (r[0]) o[String(r[0]).trim()] = r[1]; });
  return o;
}

function bajar_(base, archivo, opcional) {
  var r = UrlFetchApp.fetch(base + archivo + '?v=' + Date.now(), { muteHttpExceptions: true });
  if (r.getResponseCode() !== 200) { if (opcional) return null; throw new Error(archivo + ': HTTP ' + r.getResponseCode()); }
  return r.getContentText('UTF-8');
}

function contexto_() {
  var c = cfgAlertas_();
  var base = String(c.url_base);
  var meta = {}; tabla_(bajar_(base, 'meta.csv')).forEach(function (r) { meta[r.clave] = r.valor; });
  var param = {};
  tabla_(bajar_(base, 'alertas_parametros.csv')).forEach(function (r) { var n = aNum_(r.valor); param[r.clave] = isFinite(n) && !/\|/.test(r.valor) ? n : r.valor; });
  ['titulo', 'leyenda', 'nota_pie'].forEach(function (k) { param[k] = c[k]; });
  param.margen_benchmark = aNum_(c.margen_benchmark_pp) / 100 || 0;
  param.pf_usd_min_dias = aNum_(c.pf_usd_min_dias) || 30;
  var reglas = {}; tabla_(bajar_(base, 'alertas_subtipos.csv')).forEach(function (r) { reglas[r.subtipo] = r; });
  var ctx = {
    meta: meta, param: param, reglas: reglas, filas: tabla_(bajar_(base, 'alertas_fondos.csv')),
    benchDef: tabla_(bajar_(base, 'alertas_benchmarks.csv')), costos: costosAnuales_(tabla_(bajar_(base, 'alertas_costos.csv')))
  };
  var ss = SpreadsheetApp.getActive();
  var tv = ss.getSheetByName(String(c.tasas_hoja)).getDataRange().getValues();
  ctx.caucion = { tasa: serieDeHoja_(tv, String(c.caucion_col)), plazo: serieDeHoja_(tv, String(c.caucion_plazo_col)) };
  ctx.tamar = serieDeHoja_(tv, String(c.tamar_col));
  var cv = SpreadsheetApp.openById(String(c.cer_planilla_id)).getSheetByName(String(c.cer_hoja)).getDataRange().getValues();
  ctx.cer = serieDeHoja_(cv, String(c.cer_col));
  if (String(c.merval_planilla_id || '').trim()) {          // Merval desde una planilla propia (si está configurada)
    var mvv = SpreadsheetApp.openById(String(c.merval_planilla_id)).getSheetByName(String(c.merval_hoja)).getDataRange().getValues();
    ctx.merval = marcarQuiebres_(serieDeHoja_(mvv, String(c.merval_col)), param.indice_quiebre_umbral);
  } else {                                                   // si no, el que publica el pipeline (API de IOL)
    var mv = bajar_(base, 'bench_merval.csv', true);
    ctx.merval = mv ? tabla_(mv).map(function (r) { return { f: aFecha_(r.fecha), v: aNum_(r.cierre), q: r.quiebre === '1' }; }) : null;
  }
  var pf = bajar_(base, 'bench_pf_usd.csv', true);
  ctx.pfUsd = pf ? pfUsdResumen_(tabla_(pf)) : null;
  var cal = bajar_(base, 'alertas_calendario.csv', true);
  ctx.calendario = cal ? tabla_(cal) : null;
  ctx.bench = construirBench_(ctx);
  return { ctx: ctx, cfg: c };
}

/** Arma el mensaje y lo muestra en el registro, sin mandarlo. */
function alertasProbar() {
  var x = contexto_();
  var msg = armarMensaje_(x.ctx);
  Logger.log(msg.plano);
  Logger.log(JSON.stringify({ blocks: msg.blocks }));   // pegable en https://app.slack.com/block-kit-builder para verlo
  return msg;
}

/**
 * Decide qué hacer en cada corrida del disparador (función pura, probada en tests/alertas.test.js).
 * o: {corte, estado, dia (1 = lunes ... 7 = domingo), hora ('HH:mm'), hora_envio, dias_envio ('1-5'), correccion ('si'/'no'),
 *     enviado (último corte mandado), sugeridoPrev (lo sugerido que se mandó para ese corte), corregido (corte ya corregido),
 *     sugerido (lo sugerido ahora)}
 * Devuelve 'enviar' (primer mensaje del corte, aunque sea preliminar), 'corregir' (la planilla revisada cambió lo
 * sugerido) o '' (nada).
 */
function decidirEnvio_(o) {
  if (o.hoy && o.hoy < (o.desde || sumarDias_(o.corte, 1))) return '';     // el corte se manda recién el día hábil siguiente
  var d = String(o.dias_envio || '1-5').split('-').map(Number);
  if (o.dia < d[0] || o.dia > (d[1] || d[0])) return '';
  if (String(o.hora) < String(o.hora_envio || '09:30')) return '';
  if (o.enviado !== o.corte) return 'enviar';
  if (String(o.correccion) === 'si' && o.estado === 'definitivo' && o.corregido !== o.corte && o.sugerido !== o.sugeridoPrev) return 'corregir';
  return '';
}

/** Primer día en que se puede mandar un corte: el próximo hábil de los FCI (alertas_calendario.csv); si falta, el día siguiente. */
function diaEnvio_(corte, calendario) {
  var x = (calendario || []).filter(function (r) { return aFecha_(r.fecha) === aFecha_(corte); })[0];
  return x && aFecha_(x.proximo_habil) ? aFecha_(x.proximo_habil) : sumarDias_(aFecha_(corte), 1);
}

function postSlack_(url, msg) {
  var r = UrlFetchApp.fetch(url, { method: 'post', contentType: 'application/json', payload: JSON.stringify({ text: msg.text, blocks: msg.blocks }), muteHttpExceptions: true });
  if (r.getResponseCode() !== 200) throw new Error('Slack respondió ' + r.getResponseCode() + ': ' + r.getContentText());
}

/**
 * Lo que corre el disparador. Desde hora_envio del día hábil siguiente al corte: manda una vez el último corte publicado
 * (a la mañana es el preliminar de la noche anterior). Si después la CNV publica la planilla revisada y cambia lo
 * sugerido para canales, manda una corrección (correccion_definitivo = si). forzar = true manda igual (para probar).
 */
function alertasEnviar(forzar) {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return;
  try {
    var x = contexto_(), ctx = x.ctx, c = x.cfg;
    if (!ctx.filas.length) return;
    var props = PropertiesService.getScriptProperties();
    var url = props.getProperty('SLACK_WEBHOOK_URL');
    if (!url) throw new Error('Falta la propiedad del script SLACK_WEBHOOK_URL');
    var corte = ctx.filas[0].fecha_corte, estado = ctx.filas[0].estado_corte;
    var msg = armarMensaje_(ctx);
    var ahora = Utilities.formatDate(new Date(), String(c.zona_horaria || 'America/Argentina/Buenos_Aires'), 'u HH:mm yyyy-MM-dd').split(' ');
    var accion = forzar === true ? 'enviar' : decidirEnvio_({
      corte: corte, estado: estado, hoy: ahora[2], desde: diaEnvio_(corte, ctx.calendario), dia: Number(ahora[0]), hora: ahora[1], hora_envio: horaTxt_(c.hora_envio),
      dias_envio: c.dias_envio, correccion: c.correccion_definitivo, enviado: props.getProperty('alertas_ultimo'),
      sugeridoPrev: props.getProperty('alertas_sugerido'), corregido: props.getProperty('alertas_corregido'), sugerido: ctx.sugerido
    });
    if (!accion) return;
    if (accion === 'corregir') {
      msg.blocks.unshift(seccion_(':arrows_counterclockwise:  *Corrección:* la CNV publicó la planilla revisada y cambió lo sugerido para compartir.'));
      msg.text = 'Corrección · ' + msg.text;
    }
    postSlack_(url, msg);
    if (forzar === true) return;
    props.setProperties({ alertas_ultimo: corte, alertas_sugerido: ctx.sugerido, alertas_corregido: accion === 'corregir' ? corte : '' });
  } finally {
    lock.releaseLock();
  }
}

/** '9:30', '09:30' o una hora de Sheets (Date) -> 'HH:mm'. */
function horaTxt_(v) {
  if (Object.prototype.toString.call(v) === '[object Date]') return ('0' + v.getHours()).slice(-2) + ':' + ('0' + v.getMinutes()).slice(-2);
  var m = String(v || '09:30').match(/(\d{1,2}):(\d{2})/);
  return m ? ('0' + m[1]).slice(-2) + ':' + m[2] : '09:30';
}

/** Manda el mensaje del corte actual aunque sea preliminar o ya se haya mandado (para probar el webhook). */
function alertasEnviarAhora() { alertasEnviar(true); }

/** Crea la hoja _alertas_cfg (si no existe) y el disparador periódico. Se corre una vez. */
function alertasInstalar() {
  var ss = SpreadsheetApp.getActive();
  if (!ss.getSheetByName('_alertas_cfg')) {
    var sh = ss.insertSheet('_alertas_cfg');
    sh.getRange(1, 1, 22, 3).setValues([
      ['clave', 'valor', 'nota'],
      ['url_base', "=_cfg!B1", 'Rama data del repo (misma URL que usa el resto de la planilla)'],
      ['tasas_hoja', '_tasas', 'Hoja con caución y TAMAR (IMPORTRANGE de Analisis)'],
      ['caucion_col', 'BYMA pesos prom. pond. %', 'Título de la columna de la tasa de caución pesos (VWAP, próximo hábil)'],
      ['caucion_plazo_col', 'Plazo dias', 'Título de la columna del plazo de esa caución en días'],
      ['tamar_col', 'TAMAR bancos privados TNA %', 'Título de la columna de TAMAR (su fecha es la columna Fecha a su izquierda)'],
      ['cer_planilla_id', '1sz9BAL8JD3DgjEhxuPnUUeZbo-fOJ23YsbS8eE4wb8g', 'Planilla Curva Pesos'],
      ['cer_hoja', 'CER', 'Hoja del CER en Curva Pesos'],
      ['cer_col', 'CER real (BCRA)', 'Columna del CER publicado por el BCRA'],
      ['hora_envio', "'09:30", 'Hora desde la que se manda la alerta del día (con el corte publicado a esa hora: el preliminar de la noche anterior)'],
      ['dias_envio', "'1-5", 'Días de la semana en que se manda (1 = lunes ... 7 = domingo)'],
      ['correccion_definitivo', 'si', "'si' = cuando llega la planilla revisada, manda una corrección sólo si cambió lo sugerido para canales"],
      ['zona_horaria', 'America/Argentina/Buenos_Aires', 'Zona horaria de hora_envio'],
      ['frecuencia_min', 15, 'Cada cuántos minutos revisa el disparador (1, 5, 10, 15 o 30); cambiarlo requiere correr alertasInstalar de nuevo'],
      ['titulo', 'Rendimientos FCI IOL', 'Título del mensaje'],
      ['leyenda', 'Rendimientos pasados no garantizan rendimientos futuros.', 'Leyenda al pie de lo sugerido'],
      ['nota_pie', 'Las posiciones pueden diferir del ranking de 1816: cada uno arma sus segmentos con su propio criterio sobre qué fondos incluye en cada uno.', 'Nota al pie del mensaje'],
      ['margen_benchmark_pp', 0, 'Diferencia mínima (en puntos porcentuales) para destacar contra un benchmark'],
      ['pf_usd_min_dias', 30, 'Ventana mínima (días) para comparar el Dólar Ahorro Plus anualizado contra el plazo fijo en USD'],
      ['merval_planilla_id', '', 'Opcional: planilla con el cierre diario del Merval (si está vacío, se usa bench_merval.csv del pipeline)'],
      ['merval_hoja', '', 'Hoja de esa planilla'],
      ['merval_col', '', 'Título de la columna del cierre (su fecha es la columna Fecha a su izquierda)']
    ]);
    sh.hideSheet();
  }
  ScriptApp.getProjectTriggers().forEach(function (t) { if (t.getHandlerFunction() === 'alertasEnviar') ScriptApp.deleteTrigger(t); });
  var f = Number(cfgAlertas_().frecuencia_min) || 15;
  ScriptApp.newTrigger('alertasEnviar').timeBased().everyMinutes([1, 5, 10, 15, 30].indexOf(f) >= 0 ? f : 15).create();
}

if (typeof module !== 'undefined') module.exports = {
  parseCsv_: parseCsv_, tabla_: tabla_, aNum_: aNum_, aFecha_: aFecha_, sumarDias_: sumarDias_, difDias_: difDias_, valorAl_: valorAl_,
  serieDeHoja_: serieDeHoja_, costosAnuales_: costosAnuales_, caucionVentana_: caucionVentana_, promedioTasa_: promedioTasa_,
  decidirEnvio_: decidirEnvio_, diaEnvio_: diaEnvio_, horaTxt_: horaTxt_, rendIndice_: rendIndice_, marcarQuiebres_: marcarQuiebres_, pfUsdResumen_: pfUsdResumen_, evaluar_: evaluar_, construirBench_: construirBench_, armarMensaje_: armarMensaje_
};
