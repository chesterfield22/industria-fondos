"""Tabla maestra: clase -> fondo -> gerente (corto) -> tipo de gerente -> segmento 1816.

Fuentes (en orden de prioridad):
  1. ref/segmento_manual.csv   : correcciones manuales por fondo (fondo_id, subtipo)  [lo edita el usuario]
  2. ref/map1816.csv           : clases listadas en el informe 1816 (nombre de cuota, gerente, AUM) -> fondo completo
  3. regla por categoría CAFCI : fondos de categoría unívoca (Mercado de Dinero, PyMEs, Infraestructura, ASG)
  4. correlación de rendimientos: fondo sin clasificar -> segmento cuyo rendimiento diario (120 ruedas) más se parece
Cada fondo queda con 'origen_segmento' para auditar.

Identificador de fondo: Código CNV (único por fondo en la planilla oficial). El fondoId de ArgentinaDatos mezcla espacios
de numeración (p. ej. 1470 = Axis Pesos y Axis IMSA Pymes), por eso no se usa para agrupar clases.

Clase de referencia por fondo (una por fondo para rankings), en orden de prioridad:
  1. ref/clase_ref_manual.csv  : (codigo_cnv, clase_id) elegida por el usuario
  2. informe 1816               : la cuota que lista el último informe (map1816.csv)
  3. regla                      : entre clases con suscripción mínima <= ARS 50 M (criterio 1816) y >= 5% del AUM del fondo,
                                  la de menor honorario G+D; empate -> mayor AUM. Replica la elección 1816 en ~71% de los
                                  fondos multiclase (mayor AUM: ~65%).
"""
import os, glob, re, sys, unicodedata, difflib
import numpy as np, pandas as pd

TIPO = {'MM ARS Clásico': 'Money Market', 'MM ARS Dinámico': 'Money Market', 'MM USD Clásico': 'Money Market', 'T+1': 'T+1',
        'RF ARS Lecap': 'Renta Fija', 'RF ARS CER': 'Renta Fija', 'RF ARS Disc': 'Renta Fija', 'RF MULT Corp': 'Renta Fija',
        'RF MULT Disc': 'Renta Fija', 'RF USD Linked': 'Renta Fija', 'RF USD CP': 'Renta Fija', 'RF USD corp loc': 'Renta Fija',
        'RF USD Disc': 'Renta Fija', 'RF USD GL Inc ARG': 'Renta Fija', 'RF USD GL Ex ARG': 'Renta Fija',
        'RV ARG Merval': 'Renta Variable', 'RV ARG Rofex 20': 'Renta Variable', 'RV ARG Otros': 'Renta Variable', 'RV Global': 'Renta Variable',
        'RM y Otros ARS': 'Renta Mixta', 'RM y Otros USD': 'Renta Mixta', 'PYME': 'Destino Esp.', 'INFRA': 'Destino Esp.', 'ASG': 'Destino Esp.'}
# candidatos por (categoria CAFCI, moneda) para la clasificación por correlación
CAND = {
    ('Renta Fija', 'ARS'): ['T+1', 'RF ARS Lecap', 'RF ARS CER', 'RF ARS Disc', 'RF MULT Corp', 'RF MULT Disc', 'RF USD Linked'],
    ('Renta Fija', 'USD'): ['RF USD CP', 'RF USD corp loc', 'RF USD Disc', 'RF USD GL Inc ARG', 'RF USD GL Ex ARG'],
    ('Renta Variable', 'ARS'): ['RV ARG Merval', 'RV ARG Rofex 20', 'RV ARG Otros'],
    ('Renta Variable', 'USD'): ['RV Global'],
    ('Renta Mixta', 'ARS'): ['RM y Otros ARS'], ('Renta Mixta', 'USD'): ['RM y Otros USD'],
    ('Retorno Total', 'ARS'): ['RM y Otros ARS'], ('Retorno Total', 'USD'): ['RM y Otros USD'],
    ('Mercado de Dinero', 'ARS'): ['MM ARS Clásico'], ('Mercado de Dinero', 'USD'): ['MM USD Clásico'],
    ('PyMEs', 'ARS'): ['PYME'], ('PyMes', 'ARS'): ['PYME'], ('Infraestructura', 'ARS'): ['INFRA'], ('Infraestructura', 'USD'): ['INFRA'], ('ASG', 'ARS'): ['ASG'],
}
EXCLUIR = ('Fondos Cerrados', 'Cerrado')  # fuera del universo 1816 (los RG900 sí están en el informe: Pionero Renta Pesos, Delta Performance)
# fondos cerrados con categoría mal cargada en la fuente (p. ej. 'Mercado de Dinero': FCIC Inmobiliario Reit Ciclo Nova,
# Allaria Argencons, Quinquela Predial): por nombre. Sumaban ~240.000 M de suscripciones YTD falsas a los Money Market
CERRADO_NOMBRE = r'\bFCIC\b|\bCerrado\b'


def norm(s):
    s = unicodedata.normalize('NFKD', str(s)).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'\s*-\s*clase\s*', ' ', s)
    s = re.sub(r'\bclase\b', ' ', s)
    s = re.sub(r'[^a-z0-9+ ]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def short_admin(a):
    s = re.sub(r'(S\.?G\.?F\.?C\.?I\.?|S\.?A\.?U?\.?|Sociedad Gerente.*|Asset Management|Administradora.*|de Fondos.*|Fondos Comunes.*|Gestion|Gestión|Argentina)', '', str(a), flags=re.I)
    return re.sub(r'\s+', ' ', s).strip(' .,-') or str(a)


FX1816 = 1613.0  # tipo de cambio implícito del informe 1816 al 02/11/2026 (AUM USD -> ARS); solo para validar AUM
SYN = [(r'\bctio\b', 'consultatio'), (r'\bu ?s ?s\b|\busd\b|\bdolares\b|\bdol\b', 'dolar'), (r'\$', ' pesos '),
       (r'\binfraestr\w*|\binfra\b', 'infraestructura'), (r'\bfcia?\b', ' '), (r'\bd\s*99\b', ' ')]


def norm2(s):
    s = norm(str(s).replace('$', ' pesos '))
    for a, b in SYN:
        s = re.sub(a, b, s)
    return re.sub(r'\s+', ' ', s).strip()


def aum_err(aum, aum16):
    if not np.isfinite(aum) or aum16 <= 0:
        return np.inf
    return min(abs(v - aum16) / aum16 for v in (aum, aum / FX1816, aum * FX1816))


TOL_AUM = 0.02   # emparejamiento por patrimonio a la fecha del informe: clase y fondo dentro de +-2%


def match_1816_aum(meta, d16, last, m16):
    """Emparejamiento cuota del informe -> clase, validado con el patrimonio a la fecha del informe.
    A = emparejamiento por nombre (match_1816). B = clases cuyo AUM y el de su fondo coinciden con los del informe (+-2%),
    la de nombre más parecido. Se usa A si su AUM de clase y de fondo coinciden; si no, B cuando el nombre o el gerente lo
    respaldan (cambios de nombre o de gerente: Galileo Pymes -> Delta, Gainvest -> StoneX); si no hay B, A como antes.
    Las clases USD se comparan en USD y en pesos al tipo de cambio implícito del informe."""
    A = match_1816(meta, last, m16)
    c = meta[['clase_id', 'fondo_id', 'clase', 'moneda', 'administradora']].merge(d16, on='clase_id')
    c = c[c.aum > 0].copy().set_index('clase_id', drop=False)
    c['key'] = c.clase.map(norm2)
    m16 = m16.copy(); m16['key'] = m16.cuota.map(norm2)
    # tipo de cambio implícito: cuotas USD emparejadas por nombre, informadas en pesos (ratio ~ 800-3.000)
    ex = A.dropna(subset=['clase_id']).merge(c[c.moneda == 'USD'][['aum']], left_on='clase_id', right_index=True)
    r = ex.aum_cuota_m * 1e6 / ex.aum
    r = r[(r > 800) & (r < 3000)]
    fx16 = float(r.median()) if len(r) >= 5 else np.nan
    usd = (c.moneda == 'USD').values
    c['ars'] = np.where(usd, c.aum * fx16, c.aum)
    c['usd'] = np.where(usd, c.aum, np.nan)
    c['f_ars'] = c.fondo_id.map(c.groupby('fondo_id').ars.sum(min_count=1))
    c['f_usd'] = c.fondo_id.map(c.assign(u=np.where(usd, c.aum, c.aum / fx16)).groupby('fondo_id').u.sum(min_count=1))
    c['adm'] = c.administradora.map(lambda a: norm(short_admin(a)))
    out = []
    for i, q in m16.iterrows():
        a_c, a_f = q.aum_cuota_m * 1e6, q.aum_fci_m * 1e6
        e = pd.Series(np.inf, index=c.index)
        if a_c > 0 and a_f > 0:
            e_ars = np.maximum(abs(c.ars / a_c - 1), abs(c.f_ars / a_f - 1))
            e_usd = np.maximum(abs(c.usd / a_c - 1), abs(c.f_usd / a_f - 1))
            e = np.fmin(e_ars.fillna(np.inf), e_usd.fillna(np.inf))
        ka = A.loc[i, 'clase_id']
        if pd.notna(ka) and e.get(ka, np.inf) <= TOL_AUM:
            out.append(dict(i=i, clase_id=ka, como='nombre + AUM', err_aum=float(e[ka]))); continue
        cand = c[e <= TOL_AUM]
        if len(cand):
            sim = cand.key.map(lambda k: difflib.SequenceMatcher(None, k, q.key).ratio())
            g = norm(q.gerente)
            ger = cand.adm.map(lambda a: bool(g) and (g in a or a in g))
            score = sim + 0.3 * ger
            j = score.idxmax()
            if sim[j] >= 0.6 or (sim[j] >= 0.3 and ger[j]):
                out.append(dict(i=i, clase_id=j, como='AUM' + (' + nombre' if sim[j] >= 0.6 else ' + gerente'), err_aum=float(e[j]))); continue
        out.append(dict(i=i, clase_id=ka, como=A.loc[i, 'como'] if pd.notna(ka) else A.loc[i, 'como'], err_aum=A.loc[i, 'err_aum']))
    res = pd.DataFrame(out).set_index('i').sort_index()
    return m16.drop(columns=['key']).join(res), fx16


def match_1816(meta, last, m16):
    """Empareja cada cuota del informe con una clase.
    1) nombre normalizado exacto; 2) dentro de las administradoras del mismo gerente: misma letra de clase y nombre parecido
    (o prefijo si el nombre viene truncado con '..'); siempre se elige la de AUM más cercano (con conversión ARS/USD)."""
    c = meta.merge(last, on='clase_id', how='left')
    c['key'] = c.clase.map(norm2)
    c['letra'] = c.clase.str.extract(r'Clase\s+([A-Z0-9]+)', expand=False)
    m16 = m16.copy(); m16['key'] = m16.cuota.map(norm2)
    out = []
    # paso 1: exactos
    for i, r in m16.iterrows():
        cand = c[c.key == r.key]
        if len(cand):
            e = cand.aum_ref.apply(lambda v: aum_err(v, r.aum_cuota_m * 1e6))
            j = e.idxmin()
            out.append(dict(i=i, clase_id=c.loc[j, 'clase_id'], como='exacto', err_aum=e[j]))
    ex = pd.DataFrame(out)
    adm = ex.merge(c[['clase_id', 'administradora']], on='clase_id').assign(g=lambda d: m16.loc[d.i, 'gerente'].values)
    g2adm = adm.groupby('g').administradora.apply(lambda s: set(s)).to_dict()
    done = set(ex.i) if len(ex) else set()
    for i, r in m16.iterrows():
        if i in done:
            continue
        pool = c[c.administradora.isin(g2adm.get(r.gerente, set()))]
        trunc = str(r.cuota).endswith('..')
        letra = None if trunc else (str(r.cuota).split()[-1] if len(str(r.cuota).split()) > 1 else None)
        base_key = norm2(str(r.cuota).rstrip('.'))
        if trunc:
            cand = pool[pool.key.str.startswith(base_key[:max(8, len(base_key) - 2)])]
        else:
            stem = ' '.join(base_key.split()[:-1])
            cand = pool[(pool.letra == letra)] if letra and len(letra) <= 2 else pool
            cand = cand.assign(sim=cand.key.map(lambda k: difflib.SequenceMatcher(None, ' '.join(k.split()[:-1]), stem).ratio()))
            cand = cand[cand.sim >= 0.6]
        if cand.empty:
            out.append(dict(i=i, clase_id=None, como='sin match', err_aum=np.nan)); continue
        e = cand.aum_ref.apply(lambda v: aum_err(v, r.aum_cuota_m * 1e6))
        j = e.idxmin()
        ok = e[j] < 0.20
        out.append(dict(i=i, clase_id=c.loc[j, 'clase_id'] if ok else None, como=('prefijo' if trunc else 'aprox') if ok else 'sin match (AUM)', err_aum=e[j]))
    res = pd.DataFrame(out).set_index('i').sort_index()
    return m16.drop(columns=['key']).join(res)


def corr_classify(base, meta_f, seg_ref, unclassified, window=250, k=3, min_obs=60):
    """Fondos que no figuran en el informe 1816: subtipo de los k fondos clasificados por 1816 cuyo rendimiento diario
    (250 ruedas) más se correlaciona con el suyo, dentro de los subtipos posibles para su tipo de renta y moneda.
    Validado contra los fondos que sí figuran en 1816: 54% de acierto (distancia a la mediana del segmento, 120 ruedas:
    48%). Fondos con menos de 60 ruedas: distancia (RMSE) a la mediana de cada segmento."""
    piv = base.pivot_table(index='fecha', columns='clase_id', values='rend').iloc[-window:]
    lab = {i: s for s, ids in seg_ref.items() for i in ids if i in piv.columns}
    seg_series = {}
    for seg, ids in seg_ref.items():
        cols = [i for i in ids if i in piv.columns]
        if cols:
            seg_series[seg] = piv[cols].median(axis=1)
    ref_ids = [i for i in lab if piv[i].count() >= min_obs]
    R = piv[ref_ids]
    res = []
    for _, f in unclassified.iterrows():
        cands = CAND.get((f.tipo_renta, f.moneda), [])
        if len(cands) == 1:                      # categoría unívoca: no hace falta correlación
            res.append((f.fondo_id, cands[0], 0.0)); continue
        rc = f.ref_clasif if 'ref_clasif' in f and pd.notna(f.ref_clasif) else f.ref_clase
        if rc not in piv.columns:
            res.append((f.fondo_id, None, None)); continue
        x = piv[rc]
        if x.count() >= min_obs:
            with np.errstate(divide='ignore', invalid='ignore'):
                cc = R.corrwith(x)
            cc = cc[R.notna().mul(x.notna(), axis=0).sum() >= min_obs]
            cc = cc.drop(rc, errors='ignore').dropna()
            cc = cc[cc.index.map(lab).isin(cands)]
            if len(cc):
                top = cc.sort_values(ascending=False).head(k)
                vote = top.groupby(top.index.map(lab)).sum()
                res.append((f.fondo_id, vote.idxmax(), float(1 - top.max()))); continue
        cands = [s for s in cands if s in seg_series]
        if x.count() < 20 or not cands:
            res.append((f.fondo_id, None, None)); continue
        d = {s: float(np.sqrt(((x - seg_series[s]) ** 2).mean())) for s in cands}
        best = min(d, key=d.get)
        res.append((f.fondo_id, best, d[best] + 1e-9))
    return pd.DataFrame(res, columns=['fondo_id', 'subtipo', 'rmse'])


def cod_fondo(meta):
    c = meta.codigo_cnv.astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
    ok = c.str.fullmatch(r'\d+')
    return pd.Series(np.where(ok, c, 'ad-' + meta.fondo_id.astype(str)), index=meta.index)


MIN_REF_ARS = 50e6    # 1816: no se consideran cuotas con suscripción mínima > ARS 50 M
MIN_REF_SHARE = 0.05  # y, en la regla, clases con al menos 5% del AUM del fondo


def regla_ref(c, fx):
    """c: clases activas con fondo_id, clase_id, moneda, aum, inversion_min, hon_gerente, hon_depositaria.
    Devuelve Serie fondo_id -> clase_id según la regla (paso 3)."""
    c = c.copy()
    k = np.where(c.moneda == 'USD', fx, 1.0)
    c['aum_ars'] = c.aum * k
    c['min_ars'] = pd.to_numeric(c.inversion_min, errors='coerce').fillna(0) * k
    c['hon'] = c.hon_gerente.fillna(0) + c.hon_depositaria.fillna(0)
    c['eleg'] = (c.min_ars <= MIN_REF_ARS) & (c.aum_ars >= MIN_REF_SHARE * c.groupby('fondo_id').aum_ars.transform('sum'))
    c = c.sort_values(['fondo_id', 'eleg', 'hon', 'aum_ars'], ascending=[True, False, True, False])
    return c.drop_duplicates('fondo_id').set_index('fondo_id').clase_id


def build(base_dir, ref_dir, fecha_ref):
    meta = pd.read_parquet(os.path.join(base_dir, 'clases_meta.parquet'))
    meta['fondo_id_ad'] = meta.fondo_id
    meta['fondo_id'] = cod_fondo(meta)
    import duckdb
    con = duckdb.connect()
    last = con.sql(f"""select clase_id, arg_max(aum, fecha) aum_ref from read_parquet('{base_dir}/clases_diario_*.parquet')
                       where fecha <= '{fecha_ref}' and fecha >= cast('{fecha_ref}' as date) - interval 10 day and aum > 0 group by 1""").df()
    # informes 1816: ref/informes_1816/map_AAAAMMDD.csv (uno por informe, fechado). Cada uno se empareja con el patrimonio
    # a su fecha; para cada fondo vale el informe más reciente en que aparece (los fondos chicos no figuran en todos)
    maps = sorted(glob.glob(os.path.join(ref_dir, 'informes_1816', 'map_*.csv')))
    if not maps:
        maps = [os.path.join(ref_dir, 'map1816.csv')]
    mts = []
    for k, path in enumerate(maps):
        m16 = pd.read_csv(path)
        f16 = str(m16.fecha.dropna().iloc[0]) if 'fecha' in m16 and m16.fecha.notna().any() else None
        r = None
        if f16:
            d16 = con.sql(f"""select clase_id, arg_max(aum, fecha) aum from read_parquet('{base_dir}/clases_diario_*.parquet')
                              where fecha = '{f16}' group by 1""").df()
            if len(d16) > 1000:
                r, fx16 = match_1816_aum(meta, d16, d16.rename(columns={'aum': 'aum_ref'}), m16)
                print(f'1816 {f16}: TC implícito {fx16:.1f} | ' + str(r.como.value_counts().to_dict()))
        if r is None:
            r = match_1816(meta, last, m16)
        mts.append(r.assign(informe=f16 or os.path.basename(path), orden=k))
    mt = pd.concat(mts, ignore_index=True)
    # por fondo, el informe más reciente: se descartan las cuotas de informes anteriores de fondos que figuran en uno posterior
    fid = mt.clase_id.map(meta.set_index('clase_id').fondo_id)
    ult = mt.assign(f=fid).dropna(subset=['f']).groupby('f').orden.transform('max')
    mt = mt.loc[ult.index[mt.loc[ult.index, 'orden'] == ult].tolist() + mt.index[fid.isna()].tolist()].sort_index()
    mt = mt[mt.clase_id.notna() | (mt.orden == mt.orden.max())]   # sin emparejar: sólo las del informe más reciente (log)
    # gerente corto: por administradora (moda de las clases emparejadas)
    mm = mt.dropna(subset=['clase_id']).merge(meta[['clase_id', 'fondo_id', 'administradora']], on='clase_id')
    adm_short = mm.groupby('administradora').gerente.agg(lambda s: s.value_counts().index[0]).to_dict()
    meta['gerente'] = meta.administradora.map(adm_short).fillna(meta.administradora.map(short_admin))
    tipo_g = pd.read_csv(os.path.join(ref_dir, 'gerente_tipo_1816.csv')).set_index('gerente_1816').tipo_gerente.to_dict()
    man_g = os.path.join(ref_dir, 'gerente_tipo_manual.csv')
    if os.path.exists(man_g):
        tipo_g.update(pd.read_csv(man_g).set_index('gerente').tipo_gerente.to_dict())
    meta['tipo_gerente'] = meta.gerente.map(tipo_g).fillna('Sin dato')
    # segmento por fondo
    fondo_seg = mm.groupby('fondo_id').subtipo.agg(lambda s: s.value_counts().index[0])
    meta['subtipo'] = meta.fondo_id.map(fondo_seg)
    meta['origen_segmento'] = np.where(meta.subtipo.notna(), 'informe 1816', None)
    meta = meta.merge(last, on='clase_id', how='left')
    # clase de referencia por fondo: manual > informe 1816 > regla
    fxv = pd.read_csv(os.path.join(base_dir, 'fx.csv'), parse_dates=['fecha']).set_index('fecha').a3500
    fxv = float(fxv[fxv.index <= pd.Timestamp(fecha_ref)].dropna().iloc[-1])
    act = meta[meta.aum_ref > 0]
    ref = regla_ref(act.rename(columns={'aum_ref': 'aum'}), fxv).rename('ref_clase').to_frame().assign(ref_origen='regla')
    r16 = mm[mm.clase_id.isin(act.clase_id)].merge(last, on='clase_id').sort_values('aum_ref', ascending=False) \
        .drop_duplicates('fondo_id').set_index('fondo_id').clase_id
    ref.loc[ref.index.isin(r16.index), 'ref_clase'] = r16.reindex(ref.index).dropna()
    ref.loc[ref.index.isin(r16.index), 'ref_origen'] = 'informe 1816'
    man_r = os.path.join(ref_dir, 'clase_ref_manual.csv')
    if os.path.exists(man_r):
        mr = pd.read_csv(man_r, dtype=str, comment='#').dropna(subset=['codigo_cnv', 'clase_id'])
        mr = mr[mr.clase_id.isin(meta.clase_id)].set_index('codigo_cnv').clase_id
        ref.loc[ref.index.isin(mr.index), 'ref_clase'] = mr.reindex(ref.index).dropna()
        ref.loc[ref.index.isin(mr.index), 'ref_origen'] = 'manual'
    meta = meta.merge(ref, left_on='fondo_id', right_index=True, how='left')
    fondos = meta.drop_duplicates('fondo_id').copy()
    # moneda del fondo para clasificarlo = la de su clase de referencia (la de más AUM), no la de la primera clase listada
    # (MAF Renta Balanceada: clases D y E en USD vacías, clase U en pesos -> iba a RM y Otros USD)
    mon_ref = fondos.ref_clase.map(meta.set_index('clase_id').moneda)
    fondos['moneda'] = mon_ref.fillna(fondos.moneda)
    # fondo sin clases activas (dejó de informar en el año): se clasifica por su clase de mayor patrimonio histórico, para
    # que sus rescates del año caigan en su subtipo y no en 'Sin clasificar' (Consultatio Renta Variable: -33.000 M YTD)
    hist = con.sql(f"""select clase_id, arg_max(aum, fecha) aum_h from read_parquet('{base_dir}/clases_diario_*.parquet')
                       where aum > 0 and fecha <= '{fecha_ref}' group by 1""").df()
    hist['clase_id'] = hist.clase_id.astype(str)
    hm = meta[['clase_id', 'fondo_id']].assign(clase_id=lambda x: x.clase_id.astype(str)).merge(hist, on='clase_id')
    ref_h = hm.sort_values('aum_h', ascending=False).drop_duplicates('fondo_id').set_index('fondo_id').clase_id
    fondos['ref_clasif'] = fondos.ref_clase.fillna(fondos.fondo_id.map(ref_h))
    unc = fondos[fondos.subtipo.isna() & ~fondos.tipo_renta.isin(EXCLUIR) & ~fondos.clase.fillna('').str.contains(CERRADO_NOMBRE, case=False, regex=True)]
    seg_ref = mm.groupby('subtipo').clase_id.apply(list).to_dict()
    base = con.sql(f"""select fecha, clase_id, rend from read_parquet('{base_dir}/clases_diario_*.parquet')
                       where fecha > cast('{fecha_ref}' as date) - interval 400 day and fecha <= '{fecha_ref}'""").df()
    cc = corr_classify(base, fondos, seg_ref, unc)
    cc = cc.dropna(subset=['subtipo']).set_index('fondo_id')
    fill = meta.fondo_id.map(cc.subtipo)
    meta.loc[meta.subtipo.isna() & fill.notna(), 'origen_segmento'] = np.where(
        meta.loc[meta.subtipo.isna() & fill.notna(), 'fondo_id'].map(cc.rmse) == 0, 'regla CAFCI', 'correlación')
    meta['subtipo'] = meta.subtipo.fillna(fill)
    man = os.path.join(ref_dir, 'segmento_manual.csv')
    if os.path.exists(man):
        mn = pd.read_csv(man, dtype={'fondo_id': str}).set_index('fondo_id').subtipo
        hit = meta.fondo_id.isin(mn.index)
        meta.loc[hit, 'subtipo'] = meta.loc[hit, 'fondo_id'].map(mn); meta.loc[hit, 'origen_segmento'] = 'manual'
    cerr = meta.tipo_renta.isin(EXCLUIR) | meta.clase.fillna('').str.contains(CERRADO_NOMBRE, case=False, regex=True)
    meta.loc[cerr, ['subtipo', 'origen_segmento']] = ['Fuera de universo', 'excluido']
    meta['subtipo'] = meta.subtipo.fillna('Sin clasificar')
    meta['tipo'] = meta.subtipo.map(TIPO).fillna(meta.subtipo)
    meta['fondo'] = meta.clase.str.replace(r'\s*-\s*Clase.*$', '', regex=True)
    return meta, mt


if __name__ == '__main__':
    meta, mt = build(sys.argv[1], sys.argv[2], sys.argv[3])
    meta.to_parquet(os.path.join(sys.argv[1], 'maestro.parquet'), index=False)
    mt.to_csv(os.path.join(sys.argv[2], 'match1816_log.csv'), index=False)
    print(mt.como.value_counts().to_dict())
    print(meta.drop_duplicates('fondo_id').origen_segmento.value_counts(dropna=False).to_dict())
