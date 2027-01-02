# Industria Fondos — base y métricas diarias de FCI (Argentina)

Pipeline diario (GitHub Actions) que reconstruye la industria de fondos comunes de inversión a partir de la **planilla diaria de cuotapartes de la CNV** y publica CSV livianos para un Google Sheets ("Industria Fondos") y una base Parquet consultable con DuckDB.

## Datos publicados (rama `data`)

Base: `https://raw.githubusercontent.com/chesterfield22/industria-fondos/data/`

| Archivo | Contenido |
|---|---|
| `meta.csv` | fecha de corte, cobertura, tipos de cambio, fuentes |
| `segmentos.csv` | AUM, suscripciones netas (1d, 7d, MTD, 30d, 90d, YTD, 365d) y rendimientos por tipo/subtipo (esquema 1816) |
| `segmentos_moneda.csv` | ídem, una fila por segmento y moneda: clases ARS en ARS M y clases USD en USD M, sin convertir (`mostrar` = 1: AUM ≥ ARS 1.000 M o moneda principal). El A3500 sólo interviene en `pct_total` |
| `diario_moneda.csv` | AUM y suscripciones netas diarias de la industria por moneda (ARS M y USD M), último año |
| `gerentes.csv`, `gerentes_tipo.csv`, `gerentes_subtipo.csv`, `tipo_gerente.csv` | sociedades gerentes, bancarias vs independientes |
| `gerentes_segmento.csv` | gerente × segmento (Total / tipo / subtipo): posición, AUM, share, suscripciones |
| `gerentes_iol.csv` | idem con IOL como gerente separado de Adcap (`IOL`, `Adcap ex IOL`) |
| `gerentes_iol_sin_mm.csv` | idem `gerentes_iol.csv`, excluyendo gerentes con al menos un fondo Money Market (posición y share dentro de ese universo) |
| `iol_adcap_diario.csv`, `iol_adcap_mensual.csv` | AUM de IOL y de Adcap (clases ARS, clases USD, total), participación de IOL y posición en el ranking de gerentes |
| `ranking.csv` | un fondo por fila (fondos con AUM ≥ ARS 1.000 M), con su clase de referencia: manual (`ref/clase_ref_manual.csv`) > cuota del informe 1816 > regla (mínimo ≤ ARS 50 M, ≥ 5% del AUM del fondo, menor honorario G+D). Rendimientos, posición, volatilidad y honorarios de esa clase; AUM y suscripciones del fondo completo. Fondo = Código CNV |
| `clases.csv` | catálogo de clases activas (selector) |
| `aum_diario.csv`, `flujo_diario.csv` | series diarias por tipo (ARS M) |
| `fx.csv` | A3500, MEP, CCL |
| `serie/<clase_id>.csv` | historia completa por clase: fecha, vcp, aum, suscripciones_netas, rend_diario (moneda de la clase) |
| `base/*.parquet` | base diaria completa por clase (2020–hoy) y tabla maestra |

## Metodología

- **Suscripciones netas** (por clase y día): `AUM_t − AUM_{t−1} × VCP_t / VCP_{t−1}`. Se suman clases y días; los flujos de clases USD se convierten a pesos al tipo de cambio de cada día.
- **Rendimientos** por horizonte: `VCP_T / VCP_base − 1`, con base = último VCP ≤ T − h días corridos (MTD: último del mes anterior; YTD: último del año anterior). Segmentos: promedio ponderado por AUM, neto de comisiones. Verificado contra el informe 1816 del 02/11/2026 (28 de 28 rendimientos de clase idénticos).
- **Fecha de corte**: última fecha hábil con ≥ 97% de las clases reportadas y ≥ 98,5% del AUM esperado (la CNV recibe reportes tardíos; la corrida de las 10:00 completa el día anterior). Clases que no reportaron T arrastran su último dato (máx. 7 días) y se informa el % de AUM arrastrado.
- **Tipo de cambio**: A3500 (BCRA, Com. A 3500) por defecto; también MEP y CCL. El informe 1816 usa un tipo de cambio propio (≈ 1.613 al 02/11/2026, no publicado).
- **Segmentación**: subtipos 1816 tomados del propio informe (≈ 97% del AUM), regla por categoría CAFCI para categorías unívocas, y para el resto el subtipo cuyo rendimiento diario (120 ruedas) más se parece. Correcciones manuales en `ref/segmento_manual.csv` (fondo_id, subtipo).
- **Tipo de gerente** (bancaria / independiente): tomado del informe 1816; manuales en `ref/gerente_tipo_manual.csv`.
- **Calidad de datos**: se eliminan picos transitorios de VCP (>40%) y AUM (×5) que revierten en ≤ 5 ruedas; saltos permanentes de VCP > 40% son "quiebres" (no se mide rendimiento ni flujo a través de ellos); tramos de AUM informados en otra moneda se normalizan; días con salto > 10% (ARS) / 5% (USD) no computan flujo.

## Validar contra un informe 1816

```
python pipeline/validar_1816.py Informe_Diario_FCI_AAAAMMDD.pdf base validacion.csv
```

## Consultas con DuckDB

```sql
INSTALL httpfs; LOAD httpfs;
SELECT * FROM read_parquet('https://raw.githubusercontent.com/chesterfield22/industria-fondos/data/base/clases_diario_2026.parquet')
WHERE clase_id = '3697' ORDER BY fecha DESC LIMIT 10;
```

**Vista en dólares** (sólo clases USD, en su moneda, sin tipo de cambio): `segmentos.csv` (`susc_usd_*_m`, `susc_usd_YTD/365d_pct_aum`, `rend_usd_*`, `n_fondos_usd`), `gerentes_segmento.csv` / `gerentes_iol*.csv` (`susc_usd_*_m`, `aum0_usd_*_m`, `susc_usd_*_pct`), `ranking.csv` (ídem por fondo) y `gerentes.csv` (`susc_usd_*_m`).

**Cada fondo en su moneda** (lo que muestra el Sheet desde el 28/12/2026): `ranking.csv` `*_mon_*` = clases en la moneda de la clase de referencia, en esa moneda; `moneda_otra`, `*_otra_*` = clases del fondo en la otra moneda, en la suya. `gerentes_segmento.csv` / `gerentes_iol*.csv`: `aum_ars_m`, `susc_ars_*` (sólo clases ARS) junto a las `usd`. `serie_fondo/*.csv`: `aum_solo_ars`, `susc_solo_ars`.

Fuentes:
- **Fondos (principal):** planilla diaria de cuotapartes descargada directo de la CNV (`pipeline/cnv.py`): últimas 10 fechas, la versión más reciente de cada una. La CNV recibe la planilla del día D ~20:20 (incompleta) y la revisada el día hábil siguiente entre las 13 y las 16; las corridas de 15:30, 17:00 y 18:30 ART la toman el mismo día. `meta.csv` informa `fuente_fondos`, `cnv_ultima_planilla` y `cnv_recibida`.
- **Fondos (historia y respaldo):** [ArgentinaDatos](https://github.com/enzonotario/esjs-argentina-datos-api) (réplica de la misma planilla desde 2020). Si la CNV falla, la corrida sigue sólo con ArgentinaDatos; si ArgentinaDatos falla, usa la base publicada anterior en la rama `data` más la CNV.
- BCRA (A3500); ArgentinaDatos/dolarapi (MEP, CCL); 1816 (segmentación y tipo de gerente).

## Google Sheets "Industria Fondos"

`sheets/build_sheet.py` genera la plantilla (sin datos): pestañas visibles Resumen, Segmentos, Gerentes, Ranking, Fondo y Notas; pestañas ocultas `_xxx` con `IMPORTDATA(<URL base> & archivo, ",", "en_US")`. La primera vez Google pide "Permitir acceso" a datos externos.

```
python sheets/build_sheet.py "Industria Fondos.xlsx"
```

Nota técnica: el importador de xlsx de Google sólo acepta LAMBDA/MAP/SCAN con la codificación de Excel (`_xlfn.LAMBDA`, `_xlpm.x`); la plantilla evita `LET` y usa `MATCH` sobre encabezados para ubicar columnas por nombre.

## Carteras (rama `carteras`)

Carteras semanales de cada FCI tomadas de la ficha del fondo en la CNV, con histórico en Parquet (consultable con DuckDB)
y un CSV por fondo para la hoja **Carteras**. Workflow `carteras.yml`; detalle en [docs/carteras.md](docs/carteras.md).
