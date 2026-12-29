# Alertas de rendimiento de los FCI IOL en Slack

Mensaje diario a **#alertas-fci-iol** con el rendimiento de IOL Cash Management, IOL Portafolio Potenciado e IOL Dólar
Ahorro Plus. Tiene dos partes: **Sugerido para canales** (sólo lo que cumple las reglas, en tono comercial) y
**Solo para vos** (la foto completa y los controles). Por ahora todo va únicamente a #alertas-fci-iol; vos elegís qué
reenviar.

## Cómo está armado

| Capa | Dónde | Qué hace |
|---|---|---|
| Métricas | `pipeline/alertas.py` (GitHub Actions, después de cada publicación) | Rendimiento por horizonte, **días devengados** con la convención inferida de cada fondo, TNA, posición y mediana de los comparables, volatilidad, control de saltos. Publica `alertas_fondos.csv` en la rama `data`. |
| Benchmarks de mercado públicos | idem | Plazo fijo en dólares por banco (BCRA, Régimen de Transparencia; respaldo ArgentinaDatos). Merval: intenta las fuentes de `merval_fuentes` (hoy ninguna responde desde GitHub; ver abajo). |
| Benchmarks propios, reglas y envío | `sheets/alertas.gs` (Apps Script de la planilla Industria Fondos) | Caución y TAMAR de `_tasas` (planilla Analisis), CER de Curva Pesos; calcula cada benchmark en la misma ventana que el fondo, aplica las reglas y manda el mensaje por webhook, una vez por fecha de corte. |

Los datos de clientes (Databricks, Power BI) **no pasan por este repo**: es público.

## Dónde se cambia cada cosa (nada está escrito en el código)

| Qué | Archivo |
|---|---|
| Umbrales (top N, cuartil, AUM mínimo, salto, convención, horizontes) | `ref/alertas_parametros.csv` |
| Qué se mide y destaca en cada subtipo, y qué horizontes salen | `ref/alertas_subtipos.csv` |
| Benchmarks y sus componentes (p. ej. 50% CER + 50% Merval) | `ref/alertas_benchmarks.csv` |
| Costos de la caución (comisión IOL, derechos BYMA, IVA) con su fuente y vigencia | `ref/alertas_costos.csv` |
| Dónde están las series propias, título, leyenda, nota al pie (p. ej. la diferencia con el ranking de 1816), cuándo se manda | hoja oculta `_alertas_cfg` de la planilla |
| Webhook de Slack | Propiedades del script (`SLACK_WEBHOOK_URL`) |

Un fondo IOL nuevo entra solo (se detecta por el nombre `IOL ...` de Adcap). Si cae en un subtipo nuevo, basta una fila
en `alertas_subtipos.csv`.

## Criterios

- **TNA sobre días devengados (T+1).** Cada fondo se mide con su propia convención, que se infiere de su historia:
  muchos T+1 cargan en la cuotaparte del viernes el devengamiento del fin de semana. Así, el 1d de un viernes son 3
  días, y el mes del 30/11 al 18/12 son 20 días (1/12 a 21/12), no 18. La tabla `alertas_convenciones.csv` muestra la
  convención de cada comparable.
- **Caución en la misma ventana.** Se capitaliza rueda por rueda (VWAP próximo hábil, con su plazo) en los días
  devengados del fondo, y se descuentan la comisión de IOL (0,15% mensual prorrateado) y los derechos de mercado de BYMA
  (0,045% cada 90 días), con IVA: hoy ~2,43% anual.
- **Potenciado:** se destaca si le gana a CER, a Merval o al 50/50. El Merval pasó a MSCI Merval (base 100.000) en
  octubre de 2026: las ventanas que cruzan ese cambio no se comparan y se avisa en Controles.
- **Dólar Ahorro Plus:** prioridad baja volatilidad (cuartil más bajo de vol 90d), rendimiento sobre la mediana de
  comparables y anualizado contra el plazo fijo en dólares de los bancos (ventanas de 30 días o más).
- **No se publica:** rendimientos negativos, posiciones fuera de lo destacable, saltos de valuación del día, fondos que
  no informaron el corte.

## Pendiente: fuente diaria del Merval

Desde GitHub Actions ni la API de IOL (serie histórica bCBA, con y sin ajuste) ni la de BYMA devuelven el Merval
(probado el 19/12/2026 con `probar_benchmarks.yml`). Mientras tanto, el Potenciado se compara contra CER y las
comparaciones con Merval y 50/50 salen en Controles como "sin dato". Para activarlas alcanza con una serie diaria del
cierre del Merval en cualquier planilla (p. ej. agregando el índice al importador de precios de IOL de Curva Pesos) y
completar `merval_planilla_id`, `merval_hoja` y `merval_col` en `_alertas_cfg`. Los cambios de base (como el MSCI Merval,
base 100.000, desde el 19/10/2026) se detectan solos.

## Instalación (una vez)

### 1. Webhook de Slack

1. Entrá a <https://api.slack.com/apps> con tu usuario de IOL y elegí **Create New App → From scratch**. Nombre:
   `Alertas FCI IOL`; workspace: el de IOL.
2. En el menú de la app, **Incoming Webhooks** → activá **Activate Incoming Webhooks**.
3. Abajo, **Add New Webhook to Workspace** → elegí **#alertas-fci-iol** → **Allow**. Si el workspace exige aprobación,
   Slack muestra **Request to Install**: lo aprueba un administrador.
4. Copiá la **Webhook URL** (`https://hooks.slack.com/services/...`). Es una credencial: quien la tenga puede publicar
   en el canal. No la pegues en el chat, en la planilla ni en el repo.

### 2. Apps Script

1. Planilla **Industria Fondos → Extensiones → Apps Script**. Agregá un archivo de secuencia de comandos `alertas` y
   pegá el contenido de `sheets/alertas.gs`.
2. **Configuración del proyecto (engranaje) → Propiedades del script → Agregar**: `SLACK_WEBHOOK_URL` = la URL del paso 1.
3. En el editor, elegí la función **alertasInstalar** y **Ejecutar**. Google pide permisos (planillas, conexiones
   externas, disparadores): aceptalos. Crea la hoja oculta `_alertas_cfg` y un disparador cada 15 minutos.
4. Ejecutá **alertasProbar**: arma el mensaje sin mandarlo y lo muestra en el registro de ejecución.
5. Ejecutá **alertasEnviarAhora** para probar el webhook (manda el corte publicado aunque ya se haya mandado; no cambia
   lo que se registró como enviado).

Desde ahí, el disparador (cada 15 minutos) manda la alerta desde las **9:30** del día hábil siguiente al corte (según `alertas_calendario.csv`), con el último corte
publicado: el **preliminar** de la noche anterior (~85-90% del AUM con dato del día; lo dice el mensaje). Cuando la CNV
publica la planilla revisada (13 a 16 hs), si cambió lo que se sugiere para canales, manda **una corrección**; si no
cambió, no manda nada. Todo se ajusta en `_alertas_cfg`: `hora_envio`, `dias_envio`, `correccion_definitivo`,
`frecuencia_min`.

Si la hoja `_alertas_cfg` ya existía de una instalación anterior, agregale estas filas (o borrala y volvé a correr
`alertasInstalar`).

## Pruebas

```
python tests/test_alertas.py            # calendario, días devengados, convención, ventanas
cp sheets/alertas.gs sheets/alertas.gs.js && node tests/alertas.test.js; rm sheets/alertas.gs.js
```

Las pruebas de `node` usan datos reales del 18/12/2026 (`tests/fixtures`) e imprimen el mensaje completo.

## Días sin operatoria de FCI

El calendario hábil es lunes a viernes, sin feriados bancarios (ArgentinaDatos) y sin los días en que los FCI no operan aunque
haya bancos (24 y 31/12). Estos últimos salen de dos lugares: `ref/alertas_dias_sin_operatoria.csv` (se cargan de antemano,
porque el VCP del día previo ya devenga hasta el siguiente hábil) y, para días pasados, de la propia CNV: si informó menos de
`cal_min_clases` de las clases habituales, no fue hábil. **Hay que cargar las fechas de cada fin de año.**
