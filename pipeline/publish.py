"""Publica los CSV que lee Google Sheets (IMPORTDATA con locale en_US: punto decimal, coma separador).

salida/
  meta.csv            fecha de corte, cobertura, tipos de cambio
  segmentos.csv       AUM, suscripciones y rendimientos por tipo/subtipo (esquema 1816)
  segmentos_moneda.csv  idem, una fila por segmento y moneda: clases ARS en ARS M y clases USD en USD M, sin convertir
  diario_moneda.csv   AUM y suscripciones netas diarias de la industria por moneda (ARS M y USD M), último año
  gerentes.csv        AUM, suscripciones, share por sociedad gerente (+ tipo bancaria/independiente)
  gerentes_tipo.csv   AUM por gerente x tipo de FCI;  gerentes_subtipo.csv  AUM por gerente x subtipo
  gerentes_segmento.csv  gerente x segmento (Total / tipo / subtipo): AUM, share en el segmento, suscripciones
  gerentes_iol.csv    idem con IOL separado de Adcap ('IOL' y 'Adcap ex IOL')
  gerentes_iol_sin_mm.csv  idem, excluyendo gerentes con al menos un Money Market (posición y share dentro de ese universo)
  iol_adcap_diario.csv / iol_adcap_mensual.csv   participación de IOL en Adcap y posición en el ranking
  tipo_gerente.csv    bancarias vs independientes
  ranking.csv         un fondo por fila (clase de referencia; todos los fondos, posiciones dentro de >= ARS 1.000 M): rendimientos, posición en su subtipo, vol, honorarios, suscripciones del fondo
  clases.csv          catálogo de clases activas (para el selector de fondo)
  aum_diario.csv      AUM diario por tipo (ARS M), último año
  flujo_diario.csv    suscripciones netas diarias por tipo (ARS M), último año
  fx.csv              A3500, MEP, CCL diarios
  serie/<clase_id>.csv  historia por clase: fecha, vcp, aum, suscripciones_netas, rend_diario (moneda de la clase), aum_ars, susc_ars (A3500 diario)
  serie_fondo/<fondo_id>.csv  historia del fondo completo (todas sus clases): aum_ars, susc_ars, aum_usd y susc_usd (clases USD), n_clases
"""
import os, sys, json, glob, shutil
import numpy as np, pandas as pd, duckdb
sys.path.insert(0, os.path.dirname(__file__))
from metrics import compute, HZ
import iol


def w(df, path, nd=6):
    df.to_csv(path, index=False, float_format=f'%.{nd}f', date_format='%Y-%m-%d')


def cnv_info(base_dir):
    p = os.path.join(base_dir, 'cnv_info.json')
    return json.load(open(p)) if os.path.exists(p) else {}


def fuente_fondos(base_dir):
    i = cnv_info(base_dir)
    p = os.path.join(base_dir, 'fuente_historia.txt')
    hist = open(p).read() if os.path.exists(p) else 'ArgentinaDatos'
    if i.get('ok'):
        return f"CNV planilla diaria de cuotapartes (últimas {i['planillas']} fechas, directo) + historia {hist}"
    return f"{hist} (CNV no disponible: {i.get('error', 's/d')})"


def serie_fondos(allr, mon, cmeta, out, arrastre=5):
    """serie_fondo/<fondo_id>.csv: el fondo completo (todas sus clases) por día.
    aum_ars: suma de clases (USD al A3500 del día); una clase sin dato arrastra su último AUM hasta `arrastre` ruedas
    (mismo criterio que la foto al corte). aum_usd / susc_usd: sólo clases USD, en USD. n_clases: clases con AUM > 0.
    aum_solo_ars / susc_solo_ars: sólo clases ARS (sin convertir clases USD)."""
    sd = os.path.join(out, 'serie_fondo'); shutil.rmtree(sd, ignore_errors=True); os.makedirs(sd)
    x = allr[['clase_id', 'fecha', 'aum', 'flujo', 'aum_ars', 'susc_ars']].copy()
    x['fondo_id'] = x.clase_id.map(cmeta.fondo_id)
    x = x[x.fondo_id.notna()]
    x['usd'] = x.clase_id.map(mon).eq('USD')
    def panel(col, q):
        p = x[q].pivot_table(index='fecha', columns='clase_id', values=col, aggfunc='last')
        return p.reindex(cal).ffill(limit=arrastre)
    cal = pd.DatetimeIndex(sorted(x.fecha.unique()))
    f_cls = x.drop_duplicates('clase_id').set_index('clase_id').fondo_id
    A = panel('aum_ars', x.aum.notna())
    U = panel('aum', x.aum.notna() & x.usd)
    aum = A.T.groupby(f_cls.reindex(A.columns).values).sum(min_count=1).T
    ncl = (A > 0).T.groupby(f_cls.reindex(A.columns).values).sum().T
    usd = U.T.groupby(f_cls.reindex(U.columns).values).sum(min_count=1).T
    B = panel('aum', x.aum.notna() & ~x.usd)
    solo = B.T.groupby(f_cls.reindex(B.columns).values).sum(min_count=1).T
    sua = x[~x.usd].groupby(['fecha', 'fondo_id']).flujo.sum(min_count=1).unstack()
    sus = x.groupby(['fecha', 'fondo_id']).susc_ars.sum(min_count=1).unstack()
    suu = x[x.usd].groupby(['fecha', 'fondo_id']).flujo.sum(min_count=1).unstack()
    n = 0
    for f in aum.columns:
        g = pd.DataFrame({'aum_ars': aum[f], 'susc_ars': sus[f] if f in sus else np.nan,
                          'aum_usd': usd[f] if f in usd else np.nan, 'susc_usd': suu[f] if f in suu else np.nan,
                          'n_clases': ncl[f], 'aum_solo_ars': solo[f] if f in solo else np.nan,
                          'susc_solo_ars': sua[f] if f in sua else np.nan}, index=cal)
        g = g[g.aum_ars.notna() | g.susc_ars.notna()]
        if g.empty or not (g.aum_ars > 0).any():
            continue
        g = g.loc[g.index[(g.aum_ars > 0).values.argmax()]:]          # desde el primer día con AUM
        g.index.name = 'fecha'
        g.reset_index().round({'aum_ars': 2, 'susc_ars': 2, 'aum_usd': 2, 'susc_usd': 2, 'aum_solo_ars': 2, 'susc_solo_ars': 2}).to_csv(
            os.path.join(sd, f'{f}.csv'), index=False, date_format='%Y-%m-%d')
        n += 1
    return n


def publish(base_dir, out, T=None):
    os.makedirs(out, exist_ok=True)
    r = compute(base_dir, out, T)
    meta = r['meta']
    T = pd.Timestamp(meta['fecha_corte'])
    mrows = [('fecha_corte', meta['fecha_corte']), ('ultima_fecha_datos', meta['ultima_fecha_datos']),
             ('ultima_fecha_completa', meta['ultima_fecha_completa']), ('clases_con_dato', meta['clases_con_dato_T']),
             ('estado_corte', meta['estado_corte']),
             ('cobertura_aum', round(meta['cobertura_aum_T'], 6)),
             ('aum_arrastrado_pct', round(meta['aum_stale_pct'], 6)), ('gerentes_con_money_market', meta['gerentes_con_mm']), ('fx_usado', 'A3500'),
             ('a3500', meta['fx_T']['a3500']), ('mep', meta['fx_T']['mep']), ('ccl', meta['fx_T']['ccl']),
             ('generado_utc', pd.Timestamp.now(tz='UTC').strftime('%Y-%m-%d %H:%M')),
             ('fuente_fondos', fuente_fondos(base_dir)),
             ('cnv_ultima_planilla', cnv_info(base_dir).get('ultima_fecha') or ''),
             ('cnv_recibida', cnv_info(base_dir).get('recibida') or ''),
             ('fuente_a3500', open(os.path.join(base_dir, 'fx_fuente.txt')).read() if os.path.exists(os.path.join(base_dir, 'fx_fuente.txt')) else 's/d'),
             ('fuente_mep_ccl', 'ArgentinaDatos / dolarapi (venta)')]
    pd.DataFrame(mrows, columns=['clave', 'valor']).to_csv(os.path.join(out, 'meta.csv'), index=False)
    S = r['seg'].copy()
    cols = ['tipo', 'subtipo', 'aum_ars_m', 'aum_usd_m', 'aum_total_m', 'pct_total'] + [f'susc_{h}_m' for h in HZ] + \
           ['susc_YTD_pct_aum', 'susc_365d_pct_aum'] + [f'rend_{h}' for h in HZ] + ['n_fondos', 'n_clases', 'aum_stale_pct'] + \
           [f'susc_usd_{h}_m' for h in HZ] + ['susc_usd_YTD_pct_aum', 'susc_usd_365d_pct_aum'] + [f'rend_usd_{h}' for h in HZ] + \
           ['n_fondos_usd']   # vista en dólares (sólo clases USD, sin tipo de cambio); nuevas al final
    w(S[cols], os.path.join(out, 'segmentos.csv'))
    w(r['seg_mon'], os.path.join(out, 'segmentos_moneda.csv'))
    w(r['diario_mon'].rename_axis('fecha').reset_index(), os.path.join(out, 'diario_moneda.csv'), 4)
    G = r['ger'].copy()
    w(G[['gerente', 'tipo_gerente', 'aum_total_m', 'share', 'aum_ars_m', 'aum_usd_m'] + [f'susc_{h}_m' for h in HZ] + ['n_fondos'] +
        [f'susc_usd_{h}_m' for h in HZ]],
      os.path.join(out, 'gerentes.csv'))
    w(r['ger_tipo'].reset_index(), os.path.join(out, 'gerentes_tipo.csv'))
    w(r['ger_sub'].reset_index(), os.path.join(out, 'gerentes_subtipo.csv'))
    w(r['ger_seg'], os.path.join(out, 'gerentes_segmento.csv'))
    w(r['ger_iol'], os.path.join(out, 'gerentes_iol.csv'))
    w(r['ger_iol_sin_mm'], os.path.join(out, 'gerentes_iol_sin_mm.csv'))
    iol.publish(base_dir, out, T)
    w(r['tipo_ger'][['tipo_gerente', 'aum_total_m'] + [f'susc_{h}_m' for h in HZ]], os.path.join(out, 'tipo_gerente.csv'))
    RK = r['ranking'].copy()
    RK['aum_clase_m'] = RK.aum_ars / 1e6; RK['aum_fondo_m'] = RK.aum_fondo_ars / 1e6
    # AUM en dólares de las clases USD (en su moneda, sin tipo de cambio): de la clase de referencia y del fondo
    RK['aum_clase_usd_m'] = np.where(RK.moneda == 'USD', RK.aum / 1e6, np.nan)
    RK['aum_fondo_usd_m'] = RK.fondo_id.map(r['snap'].loc[r['snap'].moneda == 'USD'].groupby('fondo_id').aum.sum() / 1e6)
    rk_cols = ['clase_id', 'clase', 'fondo', 'gerente', 'tipo_gerente', 'tipo', 'subtipo', 'moneda', 'aum_clase_m', 'aum_fondo_m'] + \
              sum([[f'r_{h}', f'pos_{h}'] for h in HZ], []) + ['vol_90d', 'rend_vol', 'hon_gd', 'hon_gerente', 'hon_depositaria',
                                                              'fecha_dato', 'origen_segmento'] + \
              [f'susc_{h}_m' for h in HZ] + ['n_clases_fondo', 'ref_origen', 'codigo_cnv'] + \
              [f'aum0_{h}_m' for h in HZ] + [f'susc_{h}_pct' for h in HZ] + \
              ['aum_clase_usd_m', 'aum_fondo_usd_m'] + \
              [f'susc_usd_{h}_m' for h in HZ] + [f'aum0_usd_{h}_m' for h in HZ] + [f'susc_usd_{h}_pct' for h in HZ] + \
              ['fondo_id'] + \
              ['aum_clase_mon_m', 'aum_fondo_mon_m'] + [f'susc_mon_{h}_m' for h in HZ] + [f'aum0_mon_{h}_m' for h in HZ] + \
              [f'susc_mon_{h}_pct' for h in HZ] + ['moneda_otra', 'aum_fondo_otra_m'] + [f'susc_otra_{h}_m' for h in HZ]   # nuevas al final
    # moneda del fondo = la de su clase de referencia. *_mon: sólo las clases de esa moneda, en esa moneda (sin tipo de cambio).
    # *_otra: las clases en la otra moneda, en la suya (sólo fondos con clases en ambas monedas)
    es_u = RK.moneda.eq('USD')
    aum_a = RK.fondo_id.map(r['snap'].loc[r['snap'].moneda != 'USD'].groupby('fondo_id').aum.sum() / 1e6)
    RK['aum_clase_mon_m'] = RK.aum / 1e6
    RK['aum_fondo_mon_m'] = np.where(es_u, RK.aum_fondo_usd_m, aum_a)
    RK['aum_fondo_otra_m'] = np.where(es_u, aum_a, RK.aum_fondo_usd_m)
    hay = pd.Series(False, index=RK.index)
    for h in HZ:
        propio = lambda pre: np.where(es_u, RK[f'{pre}_usd_{h}'], RK[f'{pre}_ars_{h}'])
        fl, a0 = pd.Series(propio('ffondo'), index=RK.index), pd.Series(propio('aum0fondo'), index=RK.index)
        RK[f'susc_mon_{h}_m'], RK[f'aum0_mon_{h}_m'] = fl / 1e6, a0 / 1e6
        RK[f'susc_mon_{h}_pct'] = (fl / a0).where(a0 >= np.where(es_u, 1e4, 1e6))
        otra = pd.Series(np.where(es_u, RK[f'ffondo_ars_{h}'], RK[f'ffondo_usd_{h}']), index=RK.index)
        RK[f'susc_otra_{h}_m'] = otra / 1e6
        hay |= otra.fillna(0).ne(0)
    hay |= RK.aum_fondo_otra_m.fillna(0).gt(0)
    RK['moneda_otra'] = np.where(hay, np.where(es_u, 'ARS', 'USD'), '')
    RK.loc[~hay, ['aum_fondo_otra_m'] + [f'susc_otra_{h}_m' for h in HZ]] = np.nan
    for h in HZ:
        RK[f'susc_{h}_m'] = RK[f'ffondo_{h}'] / 1e6   # suscripciones netas del fondo (todas las clases)
        RK[f'aum0_{h}_m'] = RK[f'aum0fondo_{h}'] / 1e6  # AUM del fondo en la fecha base del plazo (ARS al tipo de cambio de esa fecha)
        a0 = RK[f'aum0fondo_{h}']
        RK[f'susc_{h}_pct'] = (RK[f'ffondo_{h}'] / a0).where(a0 >= 1e6)   # sin AUM inicial relevante (fondo nuevo): vacío
        # vista en dólares: clases USD del fondo, en USD (sin tipo de cambio)
        RK[f'susc_usd_{h}_m'] = RK[f'ffondo_usd_{h}'] / 1e6
        RK[f'aum0_usd_{h}_m'] = RK[f'aum0fondo_usd_{h}'] / 1e6
        RK[f'susc_usd_{h}_pct'] = (RK[f'ffondo_usd_{h}'] / RK[f'aum0fondo_usd_{h}']).where(RK[f'aum0fondo_usd_{h}'] >= 1e4)
    RK = RK.sort_values(['subtipo', 'aum_clase_m'], ascending=[True, False])[rk_cols]
    rnd = {'aum_clase_m': 2, 'aum_fondo_m': 2, 'aum_clase_usd_m': 4, 'aum_fondo_usd_m': 4, 'vol_90d': 6, 'rend_vol': 4, 'hon_gd': 4, 'hon_gerente': 4, 'hon_depositaria': 4}
    rnd.update({f'r_{h}': 8 for h in HZ}); rnd.update({f'susc_{h}_m': 2 for h in HZ}); rnd.update({f'aum0_{h}_m': 2 for h in HZ}); rnd.update({f'susc_{h}_pct': 6 for h in HZ})
    rnd.update({f'susc_usd_{h}_m': 4 for h in HZ}); rnd.update({f'aum0_usd_{h}_m': 4 for h in HZ}); rnd.update({f'susc_usd_{h}_pct': 6 for h in HZ})
    rnd.update({c: 4 for c in rk_cols if ('_mon_' in c or '_otra_' in c) and c.endswith('_m')}); rnd.update({f'susc_mon_{h}_pct': 6 for h in HZ})
    RK = RK.round(rnd)
    for h in HZ:
        RK[f'pos_{h}'] = RK[f'pos_{h}'].astype('Int64')
    RK.to_csv(os.path.join(out, 'ranking.csv'), index=False, date_format='%Y-%m-%d')
    sn = r['snap'][r['snap'].aum > 0]     # catálogo: sólo clases con AUM
    cat = sn[['clase_id', 'clase', 'fondo', 'gerente', 'tipo_gerente', 'tipo', 'subtipo', 'moneda', 'aum', 'aum_ars', 'fecha_dato',
              'origen_segmento', 'hon_gd'] + [f'r_{h}' for h in HZ] + ['vol_90d', 'rend_vol']].copy()
    cat['aum_ars_m'] = cat.aum_ars / 1e6
    cat['aum_m_clase'] = cat.aum / 1e6          # AUM en la moneda de la clase (USD M para clases USD), al final
    # fondo consolidado (todas sus clases), al final para no mover columnas existentes
    fid = sn.fondo_id
    cat['aum_fondo_ars_m'] = (sn.groupby('fondo_id').aum_ars.transform('sum') / 1e6).values
    usd = sn.aum.where(sn.moneda == 'USD', 0).groupby(fid).transform('sum') / 1e6
    cat['aum_fondo_usd_m'] = usd.where(usd > 0).values           # clases USD del fondo, en USD (sin tipo de cambio)
    cat['n_clases_fondo'] = sn.groupby('fondo_id').aum.transform('size').values
    cat['pct_clase_fondo'] = (sn.aum_ars / sn.groupby('fondo_id').aum_ars.transform('sum')).values
    # identificador del fondo y condiciones de la clase (para la hoja Ficha), al final
    cmeta = pd.read_parquet(os.path.join(base_dir, 'maestro.parquet')).drop_duplicates('clase_id').set_index('clase_id')   # fondo_id = código CNV del fondo (mismo que ranking y carteras)
    cat['fondo_id'] = fid.values
    for c in ['codigo_cnv', 'depositaria', 'horizonte', 'plazo_liq', 'inversion_min', 'benchmark',
              'hon_gerente', 'hon_depositaria', 'gastos', 'com_ingreso', 'com_egreso']:
        cat[c] = cat.clase_id.map(cmeta[c]).values if c in cmeta.columns else np.nan
    # cuotapartes en circulación al fecha_dato de la clase. Patrimonio = cuotapartes × VCP / 1000 (VCP por mil cuotapartes).
    # Se usan las informadas a la CNV si son de la misma fecha y cierran con patrimonio / VCP × 1000 (±0,5 %);
    # si no (clase sin dato CNV en la ventana, fecha distinta o dato inconsistente), las calculadas.
    con0 = duckdb.connect()
    vu = con0.sql(f"""select clase_id, arg_max(vcp, fecha) vcp_u, max(fecha) f_u from read_parquet('{base_dir}/clases_diario_*.parquet')
                       where fecha <= '{T.date()}' and vcp > 0 group by clase_id""").df()
    vu['clase_id'] = vu.clase_id.astype(str); vu = vu.set_index('clase_id')
    fd = pd.to_datetime(cat.fecha_dato)
    vcp_u = cat.clase_id.map(vu.vcp_u).where(cat.clase_id.map(vu.f_u).pipe(pd.to_datetime).eq(fd))
    calc = (cat.aum / vcp_u * 1000).where(vcp_u > 0)
    if 'cuotapartes_cnv' in cmeta.columns:
        rep = pd.to_numeric(cat.clase_id.map(cmeta['cuotapartes_cnv']), errors='coerce')
        frep = pd.to_datetime(cat.clase_id.map(cmeta['fecha_cuotapartes_cnv']), errors='coerce')
    else:
        rep = pd.Series(np.nan, index=cat.index); frep = pd.Series(pd.NaT, index=cat.index)
    ok = (rep > 0) & frep.eq(fd) & ((rep / calc - 1).abs().le(0.005) | calc.isna())
    cat['cuotapartes'] = np.where(ok, rep, calc)
    cat['cuotapartes_origen'] = np.select([ok, calc.notna()], ['CNV (informadas)', 'calculadas: patrimonio / VCP × 1000'], '')
    cat['cuotapartes_fondo'] = pd.Series(cat.cuotapartes.values, index=cat.index).groupby(cat.fondo_id.values).transform('sum').values
    cat = cat.drop(columns=['aum_ars']).sort_values('aum_ars_m', ascending=False).round(
        {'aum': 2, 'aum_ars_m': 2, 'aum_m_clase': 4, 'aum_fondo_ars_m': 2, 'aum_fondo_usd_m': 4, 'pct_clase_fondo': 6,
         'hon_gd': 4, 'vol_90d': 6, 'rend_vol': 4, 'cuotapartes': 4, 'cuotapartes_fondo': 4, **{f'r_{h}': 8 for h in HZ}})
    cat.to_csv(os.path.join(out, 'clases.csv'), index=False, date_format='%Y-%m-%d')
    for k in ('aum_diario', 'flujo_diario'):
        x = r[k].reset_index().rename(columns={'index': 'fecha'})
        w(x, os.path.join(out, f'{k}.csv'), 2)
    fx = pd.read_csv(os.path.join(base_dir, 'fx.csv'), parse_dates=['fecha'])
    w(fx[fx.fecha > T - pd.Timedelta(days=800)], os.path.join(out, 'fx.csv'), 4)
    # series por clase (clases activas en los últimos 2 años)
    sd = os.path.join(out, 'serie'); shutil.rmtree(sd, ignore_errors=True); os.makedirs(sd)
    con = duckdb.connect()
    act = con.sql(f"""select distinct clase_id from read_parquet('{base_dir}/clases_diario_*.parquet')
                      where fecha > cast('{T.date()}' as date) - interval 730 day and aum > 0""").df().clase_id
    con.register('act', pd.DataFrame({'clase_id': act}))
    allr = con.sql(f"""select d.clase_id, d.fecha, d.vcp, d.aum, d.flujo, d.rend from read_parquet('{base_dir}/clases_diario_*.parquet') d
                       join act using (clase_id) where d.fecha <= '{T.date()}' order by d.clase_id, d.fecha""").df()
    # aum_ars / susc_ars: clases USD a pesos al A3500 de cada día (mismo criterio que los agregados)
    mon = pd.read_parquet(os.path.join(base_dir, 'clases_meta.parquet')).drop_duplicates('clase_id').set_index('clase_id').moneda
    a35 = fx.set_index('fecha').a3500
    allr['fecha'] = pd.to_datetime(allr.fecha)
    k = np.where(allr.clase_id.map(mon).eq('USD'), allr.fecha.map(a35), 1.0)
    allr['aum_ars'] = allr.aum * k
    allr['susc_ars'] = allr.flujo * k
    for cid, g in allr.groupby('clase_id', sort=False):
        g = g.drop(columns='clase_id').rename(columns={'flujo': 'suscripciones_netas', 'rend': 'rend_diario'})
        g = g.round({'vcp': 6, 'aum': 2, 'suscripciones_netas': 2, 'rend_diario': 8, 'aum_ars': 2, 'susc_ars': 2})
        g.to_csv(os.path.join(sd, f'{cid}.csv'), index=False, date_format='%Y-%m-%d')
    nf = serie_fondos(allr, mon, cmeta, out)
    print('publicado', out, '| fecha corte', T.date(), '| series:', len(act), '| series de fondos:', nf)
    return r


if __name__ == '__main__':
    publish(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
