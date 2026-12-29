"""Métricas para las alertas de rendimiento de los fondos IOL (se publican en la rama data; el Apps Script de la planilla
Industria Fondos las combina con los benchmarks de las planillas propias y arma el mensaje de Slack).

Nada de lo que es criterio está en el código:
  - parámetros ............ ref/alertas_parametros.csv
  - qué mide cada subtipo . ref/alertas_subtipos.csv (métrica, criterios, horizontes del mensaje diario)
  - benchmarks ............ ref/alertas_benchmarks.csv (componentes y pesos)
  - costos de la caución .. ref/alertas_costos.csv (tarifario IOL y derechos de mercado BYMA, con su fuente)
  - fondos IOL ............ metrics.es_iol (nombre 'IOL ...' de Adcap); el universo de comparables sale del ranking.

Días devengados. La cuotaparte de un fondo de renta fija devenga según una convención que no se informa: muchos
fondos T+1 incluyen en la cuotaparte del día el devengamiento hasta el próximo día hábil (el viernes lleva el fin de
semana), otros lo cargan el día hábil siguiente. Se infiere de la historia de cada clase: la tasa diaria base sale de
los días en que las dos convenciones coinciden; en los días en que difieren (fines de semana, feriados) se mide cuánto
se aparta el rendimiento por día de esa base bajo cada convención (mediana del desvío del logaritmo) y se elige la que
se aparta menos, si la otra se aparta conv_umbral veces más; si no, 'indeterminada' (días corridos). La TNA de una ventana es
rendimiento × 365 / días devengados de la ventana, con la convención del fondo.

Salidas (rama data):
  alertas_fondos.csv       una fila por fondo IOL × horizonte: ventana, días, rendimiento, TNA, posición en el subtipo,
                           mediana y percentiles de los comparables, volatilidad y su posición, control de salto 1d.
  alertas_calendario.csv   días hábiles (feriados bancarios de ArgentinaDatos + fines de semana) y próximo hábil.
  alertas_convenciones.csv convención inferida por clase de los comparables (con las dispersiones, para auditar).
  bench_merval.csv         cierre diario del Merval (API de IOL), si hay credenciales.
  bench_pf_usd.csv         tasas de plazo fijo en dólares por banco (BCRA, Régimen de Transparencia; respaldo ArgentinaDatos).
  alertas_*.csv de ref/    copia de la configuración, para que la planilla lea las mismas reglas.
"""
import os, sys, json, glob, shutil, datetime as dt, urllib.request, urllib.parse
import numpy as np, pandas as pd, duckdb

sys.path.insert(0, os.path.dirname(__file__))
from metrics import base_date, es_iol

UA = {'User-Agent': 'industria-fondos/1.0', 'Accept': 'application/json'}
CONFIG = ('alertas_parametros.csv', 'alertas_subtipos.csv', 'alertas_benchmarks.csv', 'alertas_costos.csv')


def log(*a):
    print('[alertas]', *a, flush=True)


# ------------------------------------------------------------------------------------------------------ configuración
def parametros(ref):
    p = pd.read_csv(os.path.join(ref, 'alertas_parametros.csv'), dtype=str).set_index('clave').valor.to_dict()
    out = {}
    for k, v in p.items():
        try:
            out[k] = int(v)
        except ValueError:
            try:
                out[k] = float(v)
            except ValueError:
                out[k] = v
    out['horizontes'] = str(out['horizontes']).split('|')
    return out


def subtipos(ref):
    return pd.read_csv(os.path.join(ref, 'alertas_subtipos.csv')).set_index('subtipo')


# ------------------------------------------------------------------------------------------------------ calendario
def feriados(ad_dir):
    """Feriados bancarios (ArgentinaDatos, datos/v1/feriados-bancarios/<año>/index.json): son los días sin mercado."""
    fs = set()
    if ad_dir:
        for f in glob.glob(os.path.join(ad_dir, 'feriados-bancarios', '*', 'index.json')):
            try:
                fs |= {pd.Timestamp(x['fecha']) for x in json.load(open(f))}
            except Exception as e:
                log('feriados ilegibles', f, e)
    return fs


def dias_sin_operatoria(ref):
    """Días hábiles bancarios en que los FCI no operan (p. ej. 24 y 31/12), cargados en ref/alertas_dias_sin_operatoria.csv."""
    f = os.path.join(ref, 'alertas_dias_sin_operatoria.csv')
    return set(pd.to_datetime(pd.read_csv(f).fecha)) if os.path.exists(f) else set()


def dias_sin_dato(obs, frac):
    """Días de lunes a viernes ya pasados en que informó menos de frac de las clases habituales (mediana): los FCI no operaron.
    obs: Series fecha -> cantidad de clases. Sólo mira días anteriores al último con cobertura normal."""
    normal = obs[obs >= frac * obs.median()].index
    if not len(normal):
        return set()
    dias = pd.bdate_range(normal.min(), normal.max())
    return set(dias) - set(normal)


def calendario(fechas_obs, fer, desde, hasta):
    """Días hábiles = lunes a viernes sin feriado bancario. Si no hay lista de feriados, días con dato de la CNV hasta el
    último observado y lunes a viernes después (se marca la fuente)."""
    dias = pd.bdate_range(desde, hasta)
    if fer:
        hab = pd.DatetimeIndex([d for d in dias if d not in fer])
        fuente = 'feriados bancarios ArgentinaDatos'
    else:
        ult = max(fechas_obs)
        hab = pd.DatetimeIndex(sorted(set(fechas_obs) | {d for d in dias if d > ult}))
        fuente = 'días con dato CNV (sin lista de feriados)'
    return hab, fuente


def prox_habil(hab, d):
    i = hab.searchsorted(pd.Timestamp(d), side='right')
    return hab[i] if i < len(hab) else pd.Timestamp(d) + pd.offsets.BDay(1)


def dias_dev(conv, d0, d1, hab):
    d0, d1 = pd.Timestamp(d0), pd.Timestamp(d1)
    if conv == 'proximo_habil':
        a, b = prox_habil(hab, d0), prox_habil(hab, d1)
    else:
        a, b = d0, d1
    return (b - a).days, a, b


# ------------------------------------------------------------------------------------------------------ convención
def inferir_convencion(serie, hab, p):
    """serie: DataFrame fecha, vcp (ordenado). Devuelve (convención, mad_dia, mad_ph, n)."""
    s = serie.dropna(subset=['vcp']).sort_values('fecha')
    s = s[s.fecha >= s.fecha.max() - pd.Timedelta(days=p['conv_ventana_dias'])]
    if len(s) < 3:
        return 'sin_dato', np.nan, np.nan, 0
    f = pd.to_datetime(s.fecha).values
    v = s.vcp.values
    r = v[1:] / v[:-1] - 1
    f0, f1 = pd.DatetimeIndex(f[:-1]), pd.DatetimeIndex(f[1:])
    ok = r > 0
    if ok.sum() < p['conv_min_obs']:
        return 'sin_dato', np.nan, np.nan, int(ok.sum())
    dc = (f1 - f0).days.values.astype(float)
    ph = np.array([(prox_habil(hab, b) - prox_habil(hab, a)).days for a, b in zip(f0, f1)], dtype=float)
    ok = ok & (dc > 0) & (ph > 0)
    # sólo informan los días en que las convenciones difieren (fines de semana y feriados); el resto da la tasa diaria base
    igual, dif = ok & (dc == ph), ok & (dc != ph)
    if igual.sum() < 5 or dif.sum() < 5:
        return 'indeterminada', np.nan, np.nan, int(ok.sum())
    base = np.median(np.log(r[igual] / dc[igual]))
    m_dc = float(np.median(np.abs(np.log(r[dif] / dc[dif]) - base)))
    m_ph = float(np.median(np.abs(np.log(r[dif] / ph[dif]) - base)))
    eps = 1e-12
    if m_dc + eps >= p['conv_umbral'] * (m_ph + eps) and m_dc > m_ph:
        conv = 'proximo_habil'
    elif m_ph + eps >= p['conv_umbral'] * (m_dc + eps) and m_ph > m_dc:
        conv = 'dia'
    else:
        conv = 'indeterminada'
    return conv, m_dc, m_ph, int(ok.sum())


# ------------------------------------------------------------------------------------------------------ métricas
def ventanas(vser, clase, T, horizontes, conv, hab):
    """Para una clase: por horizonte, fechas de la ventana, días devengados y rendimiento."""
    s = vser.get(clase)
    if s is None or s.empty:
        return {}
    fin = s[s.fecha <= T]
    if fin.empty:
        return {}
    d1, v1 = fin.fecha.iloc[-1], fin.vcp.iloc[-1]
    out = {}
    for h in horizontes:
        b = base_date(T, {'1d': 1, '7d': 7, 'MTD': 'MTD', '30d': 30, '90d': 90, 'YTD': 'YTD', '365d': 365}[h])
        bs = s[s.fecha <= b]
        if bs.empty:
            continue
        d0, v0 = bs.fecha.iloc[-1], bs.vcp.iloc[-1]
        n, a, z = dias_dev(conv if conv in ('proximo_habil', 'dia') else 'dia', d0, d1, hab)
        if n <= 0 or v0 <= 0:
            continue
        r = v1 / v0 - 1
        out[h] = dict(fecha_base=d0, fecha_fin=d1, dev_desde=a, dev_hasta=z, dias_dev=n, dias_corridos=(d1 - d0).days,
                      rend=r, tna=r * 365 / n)
    return out


def salto_1d(s, T, conv, hab, p):
    """TNA del último día contra la mediana de las TNA diarias previas del mismo fondo (con su convención)."""
    s = s[s.fecha <= T].tail(p['salto_ventana_obs'] + 2)
    if len(s) < 5:
        return np.nan, ''
    f, v = s.fecha.tolist(), s.vcp.values
    tna = []
    for i in range(1, len(s)):
        n, _, _ = dias_dev(conv if conv in ('proximo_habil', 'dia') else 'dia', f[i - 1], f[i], hab)
        tna.append((v[i] / v[i - 1] - 1) * 365 / n if n > 0 else np.nan)
    ult, prev = tna[-1], np.nanmedian(tna[:-1])
    if not np.isfinite(prev) or prev <= 0:
        return np.nan, ''
    q = ult / prev
    return q, ('salto' if q > p['salto_mult'] else '')


def calcular(base_dir, ref, r, ad_dir=None):
    """r: resultado de metrics.compute (ranking y foto a la fecha de corte). Devuelve (alertas, calendario, convenciones)."""
    p = parametros(ref)
    st = subtipos(ref)
    T = pd.Timestamp(r['meta']['fecha_corte'])
    estado = r['meta']['estado_corte']
    RK = r['ranking'].copy()
    RK = RK[RK.subtipo.isin(st.index)]
    iol = RK[es_iol(RK)]
    if iol.empty:
        log('sin fondos IOL en subtipos configurados'); return None, None, None
    pares = RK[RK.subtipo.isin(iol.subtipo.unique()) & (RK.aum_fondo_ars >= p['aum_min_fondo_ars'])]
    if p['excluir_pares_sin_dato']:
        pares = pares[(~pares.stale) | es_iol(pares)]
    clases = pd.concat([pares.clase_id, iol.clase_id]).astype(str).unique().tolist()
    con = duckdb.connect()
    con.register('cl', pd.DataFrame({'clase_id': clases}))
    desde = T - pd.Timedelta(days=max(400, p['conv_ventana_dias'] + 30))
    d = con.sql(f"""select d.clase_id, d.fecha, d.vcp from read_parquet('{base_dir}/clases_diario_*.parquet') d join cl using (clase_id)
                    where d.fecha >= '{desde.date()}' and d.fecha <= '{T.date()}' and d.vcp > 0 order by clase_id, fecha""").df()
    d['fecha'] = pd.to_datetime(d.fecha); d['clase_id'] = d.clase_id.astype(str)
    obs = duckdb.sql(f"""select fecha, count(*) n from read_parquet('{base_dir}/clases_diario_*.parquet')
                         where fecha >= '{desde.date()}' and vcp > 0 group by fecha""").df()
    obs['fecha'] = pd.to_datetime(obs.fecha)
    no_op = dias_sin_dato(obs.set_index('fecha').n, p['cal_min_clases'])
    obs = obs[obs.n >= p['cal_min_clases'] * obs.n.median()].fecha.tolist()
    fer = feriados(ad_dir)
    if fer:
        extra = sorted((no_op | dias_sin_operatoria(ref)) - fer)
        log('días sin operatoria de FCI que no son feriado bancario:', [str(x.date()) for x in extra])
        fer = fer | set(extra)
    hab, fuente_cal = calendario(obs, fer, T - pd.Timedelta(days=p['cal_ventana_dias']), T + pd.Timedelta(days=p['cal_adelante_dias']))
    raros = sorted(set(pd.DatetimeIndex(obs)) - set(hab))
    if raros:
        log('días con dato CNV que el calendario marca como no hábiles:', [str(x.date()) for x in raros[-5:]])
    vser = {k: g[['fecha', 'vcp']].reset_index(drop=True) for k, g in d.groupby('clase_id')}
    # convención de cada clase (sólo subtipos medidos por TNA)
    met = st.metrica.to_dict()
    convs = []
    for _, x in pd.concat([pares, iol]).drop_duplicates('clase_id').iterrows():
        cid = str(x.clase_id)
        if met.get(x.subtipo) == 'tna' and cid in vser:
            c, mdc, mph, n = inferir_convencion(vser[cid], hab, p)
        else:
            c, mdc, mph, n = 'dias_corridos', np.nan, np.nan, 0
        convs.append(dict(clase_id=cid, clase=x.clase, fondo=x.fondo, subtipo=x.subtipo, convencion=c,
                          desvio_dias_corridos=mdc, desvio_proximo_habil=mph, n_obs=n))
    C = pd.DataFrame(convs).set_index('clase_id')
    # ventanas y métricas de todos
    filas = []
    for cid in C.index:
        for h, w in ventanas(vser, cid, T, p['horizontes'], C.at[cid, 'convencion'], hab).items():
            filas.append(dict(clase_id=cid, horizonte=h, **w))
    W = pd.DataFrame(filas)
    W = W.merge(pd.concat([pares, iol]).drop_duplicates('clase_id').assign(clase_id=lambda x: x.clase_id.astype(str))
                [['clase_id', 'fondo', 'clase', 'subtipo', 'moneda', 'aum_fondo_ars', 'vol_90d', 'rend_vol', 'stale']], on='clase_id')
    W['es_iol'] = W.clase_id.isin(iol.clase_id.astype(str))
    W['convencion'] = W.clase_id.map(C.convencion)
    W['valor'] = np.where(W.subtipo.map(met).eq('tna'), W.tna, W.rend)
    # comparables: fondos del universo (no los IOL fuera del universo por AUM) con la ventana terminada en T
    W['en_universo'] = W.clase_id.isin(pares.clase_id.astype(str)) & W.fecha_fin.eq(T)
    out = []
    for (sub, h), g in W.groupby(['subtipo', 'horizonte']):
        u = g[g.en_universo & g.valor.notna()]
        n = len(u)
        if n == 0:
            continue
        vals = u.valor.sort_values(ascending=False).values
        vol = u.vol_90d.dropna().sort_values().values
        rv = u.rend_vol.dropna().sort_values(ascending=False).values
        for _, x in g[g.es_iol].iterrows():
            pos = int((vals > x.valor).sum() + 1) if pd.notna(x.valor) else None
            mismo = u[u.convencion.eq(x.convencion)]
            pos_c = int((mismo.valor > x.valor).sum() + 1) if pd.notna(x.valor) and len(mismo) else None
            pos_vol = int((vol < x.vol_90d).sum() + 1) if pd.notna(x.vol_90d) and len(vol) else None
            pos_rv = int((rv > x.rend_vol).sum() + 1) if pd.notna(x.rend_vol) and len(rv) else None
            q, flag = (np.nan, '')
            if h == '1d' and met.get(sub) == 'tna':
                q, flag = salto_1d(vser[x.clase_id], T, x.convencion, hab, p)
            out.append(dict(
                fecha_corte=T.date(), estado_corte=estado, fondo=x.fondo, clase_id=x.clase_id, clase=x.clase, subtipo=sub,
                moneda=x.moneda, metrica=met.get(sub), horizonte=h, fecha_base=x.fecha_base.date(), fecha_fin=x.fecha_fin.date(),
                convencion=x.convencion, dev_desde=x.dev_desde.date(), dev_hasta=x.dev_hasta.date(), dias_dev=x.dias_dev,
                dias_corridos=x.dias_corridos, rend=x.rend, tna=x.tna, valor=x.valor, pos=pos, n=n,
                pct_pos=(pos / n if pos else np.nan), mediana=float(np.median(vals)), p75=float(np.quantile(vals, 0.75)),
                maximo=float(vals[0]), mediana_rend=float(u.rend.median()),
                pos_misma_conv=pos_c, n_misma_conv=len(mismo), mediana_misma_conv=(float(mismo.valor.median()) if len(mismo) else np.nan),
                vol_90d=x.vol_90d, pos_vol=pos_vol, n_vol=len(vol), mediana_vol=(float(np.median(vol)) if len(vol) else np.nan),
                rend_vol=x.rend_vol, pos_rend_vol=pos_rv, salto_ratio=q, salto=flag, en_universo=bool(x.en_universo),
                dato_al_corte=bool(x.fecha_fin == T)))
    A = pd.DataFrame(out)
    orden = {h: i for i, h in enumerate(p['horizontes'])}
    A = A.sort_values(['fondo', 'horizonte'], key=lambda c: c.map(orden) if c.name == 'horizonte' else c)
    cal = pd.DataFrame({'fecha': hab.date, 'proximo_habil': [prox_habil(hab, x).date() for x in hab]})
    cal['fuente'] = fuente_cal
    log(f'corte {T.date()} ({estado}) | fondos IOL {A.fondo.nunique()} | comparables {len(pares)} | calendario: {fuente_cal}')
    log('convenciones T+1:', C[C.subtipo.eq('T+1')].convencion.value_counts().to_dict())
    return A, cal, C.reset_index()


# ------------------------------------------------------------------------------------------------------ benchmarks de mercado
def _byma_hist(simbolo, d0, d1):
    """Serie diaria de BYMA (open.bymadata, gráfico histórico) con el símbolo tal cual (sin plazo de liquidación)."""
    from titulos import BYMA_HIST
    t0 = int(dt.datetime.combine(d0, dt.time(3)).replace(tzinfo=dt.timezone.utc).timestamp())
    t1 = int(dt.datetime.combine(d1, dt.time(3)).replace(tzinfo=dt.timezone.utc).timestamp()) + 86400
    q = urllib.parse.urlencode({'symbol': simbolo, 'resolution': 'D', 'from': t0, 'to': t1})
    req = urllib.request.Request(f'{BYMA_HIST}?{q}', headers={**UA, 'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as r:
        j = json.loads(r.read())
    if not isinstance(j, dict) or j.get('s') != 'ok' or not j.get('t'):
        return pd.DataFrame()
    return pd.DataFrame({'fecha': [pd.Timestamp(dt.datetime.fromtimestamp(t - 3 * 3600, dt.timezone.utc).date()) for t in j['t']],
                         'precio': [float(c) for c in j['c']]})


def merval(p, T):
    """Cierre diario del Merval. Prueba las fuentes de merval_fuentes en orden y usa la primera con datos."""
    d0, d1 = (T - pd.Timedelta(days=p['merval_dias'])).date(), T.date()
    api = None
    for fuente in str(p['merval_fuentes']).split('|'):
        tipo, sim = fuente.split(':', 1)
        try:
            if tipo in ('iol', 'iolaj'):
                user, pwd = os.environ.get('IOL_USER'), os.environ.get('IOL_PASS')
                if not (user and pwd):
                    log('Merval: sin IOL_USER / IOL_PASS, se saltea', fuente); continue
                from titulos import IOLApi
                api = api or IOLApi(user, pwd)
                if tipo == 'iol':
                    s = api.serie(sim, d0, d1)
                else:                        # serie ajustada de la API de IOL
                    j = api.get(f'/api/v2/bCBA/Titulos/{urllib.parse.quote(sim)}/Cotizacion/seriehistorica/{d0}/{d1}/ajustada')
                    s = pd.DataFrame([dict(fecha=pd.Timestamp(str(x.get('fechaHora') or x.get('fecha'))[:10]),
                                           precio=float(x.get('ultimoPrecio', x.get('cierre'))))
                                      for x in (j or []) if isinstance(x, dict) and x.get('ultimoPrecio', x.get('cierre')) is not None])
                    s = s.groupby('fecha', as_index=False).last() if len(s) else s
            else:
                s = _byma_hist(sim, d0, d1)
        except Exception as e:
            log('Merval:', fuente, 'error', e); continue
        if s is None or s.empty or len(s) < 20:
            log('Merval:', fuente, 'sin datos'); continue
        s = s[['fecha', 'precio']].rename(columns={'precio': 'cierre'}).sort_values('fecha')
        # cambio de base del índice (p. ej. S&P Merval -> MSCI Merval, base 100.000): se marca el primer dato de la base
        # nueva; la planilla no mide rendimientos a través de esa fecha
        s['quiebre'] = (s.cierre.pct_change().abs() > p['indice_quiebre_umbral']).astype(int)
        if s.quiebre.any():
            log('Merval: cambio de base el', [str(x.date()) for x in s.loc[s.quiebre.eq(1), 'fecha']])
        log('Merval: fuente', fuente, '|', len(s), 'ruedas | último', s.fecha.max().date())
        return s.assign(fuente=fuente)
    return None


BCRA_PF = 'https://api.bcra.gob.ar/transparencia/v1.0/PlazosFijos'


def pf_usd(ad_dir):
    """Plazo fijo en dólares por banco. Fuente primaria: BCRA, Régimen de Transparencia (TEA mínima informada).
    Respaldo: ArgentinaDatos (finanzas/tasas/plazoFijoUsd), que es orientativo."""
    try:
        req = urllib.request.Request(BCRA_PF, headers=UA)
        with urllib.request.urlopen(req, timeout=60) as rsp:
            j = json.loads(rsp.read())
        res = j.get('results') or []
        D = pd.DataFrame(res)
        if len(D):
            log('PF USD: BCRA devolvió', len(D), 'productos | denominaciones:',
                D.get('denominacion', pd.Series(dtype=str)).fillna('(vacía)').value_counts().to_dict())
            txt = (D.get('denominacion', '').fillna('') + ' ' + D.get('nombreCompleto', '').fillna('') + ' ' +
                   D.get('nombreCorto', '').fillna('')).str.lower()
            D = D[txt.str.contains(r'd[oó]lar|\busd\b|u\$s|moneda extranjera', regex=True)]
            if len(D):
                o = pd.DataFrame(dict(entidad=D.descripcionEntidad, tea=pd.to_numeric(D.tasaEfectivaAnualMinima, errors='coerce') / 100,
                                      plazo_min_dias=D.get('plazoMinimoInvertirDias'), canal=D.get('canalConstitucion'),
                                      monto_min=D.get('montoMinimoInvertir'), fecha_dato=D.get('fechaInformacion')))
                o = o.dropna(subset=['tea'])
                if len(o):
                    return o.assign(fuente='BCRA Régimen de Transparencia')
        log('PF USD: BCRA sin plazos fijos en dólares; se usa el respaldo')
    except Exception as e:
        log('PF USD: BCRA no disponible ->', e)
    f = os.path.join(ad_dir or '', 'finanzas', 'tasas', 'plazoFijoUsd', 'index.json')
    if os.path.exists(f):
        rows = []
        for b in json.load(open(f)):
            for t in b.get('tasas') or [dict(tea=b.get('tea'), plazoMinDias=None)]:
                rows.append(dict(entidad=b.get('nombreComercial') or b.get('entidad'), tea=t.get('tea'),
                                 plazo_min_dias=t.get('plazoMinDias'), canal=b.get('canal'), monto_min=t.get('montoMinimo'),
                                 fecha_dato=None))
        o = pd.DataFrame(rows).dropna(subset=['tea'])
        if len(o):
            return o.assign(fuente='ArgentinaDatos (orientativo)')
    return None


# ------------------------------------------------------------------------------------------------------ publicación
def publicar(base_dir, out, ref, r, ad_dir=None):
    """Escribe las salidas en out (rama data). Nunca interrumpe la corrida principal: los errores se registran."""
    try:
        A, cal, C = calcular(base_dir, ref, r, ad_dir)
        if A is None:
            return
        rnd = {c: 10 for c in ('rend', 'tna', 'valor', 'mediana', 'p75', 'maximo', 'mediana_rend', 'mediana_misma_conv')}
        rnd.update(pct_pos=6, vol_90d=6, mediana_vol=6, rend_vol=4, salto_ratio=3)
        A.round(rnd).to_csv(os.path.join(out, 'alertas_fondos.csv'), index=False)
        cal.to_csv(os.path.join(out, 'alertas_calendario.csv'), index=False)
        C.round(6).to_csv(os.path.join(out, 'alertas_convenciones.csv'), index=False)
        for f in CONFIG:
            shutil.copy(os.path.join(ref, f), os.path.join(out, f))
        p = parametros(ref)
        T = pd.Timestamp(r['meta']['fecha_corte'])
        m = merval(p, T)
        if m is not None:
            m.to_csv(os.path.join(out, 'bench_merval.csv'), index=False, date_format='%Y-%m-%d')
        pf = pf_usd(ad_dir)
        if pf is not None:
            pf.to_csv(os.path.join(out, 'bench_pf_usd.csv'), index=False)
        log('publicado: alertas_fondos.csv', len(A), 'filas | Merval', 'sí' if m is not None else 'no',
            '| PF USD', (pf.fuente.iloc[0] if pf is not None else 'no'))
    except Exception as e:
        import traceback
        traceback.print_exc()
        log('ERROR (no afecta el resto de la publicación):', e)


if __name__ == '__main__':
    # uso: python pipeline/alertas.py <dir base> <dir salida> [dir ArgentinaDatos datos/v1] [fecha_corte]
    import metrics
    base_dir, out = sys.argv[1], sys.argv[2]
    ad = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else None
    T = sys.argv[4] if len(sys.argv) > 4 else None
    os.makedirs(out, exist_ok=True)
    ref = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'ref')
    publicar(base_dir, out, ref, metrics.compute(base_dir, out, T), ad)
