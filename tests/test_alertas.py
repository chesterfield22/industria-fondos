"""Pruebas de pipeline/alertas.py (correr: python -m pytest tests/test_alertas.py, o python tests/test_alertas.py)."""
import os, sys
import numpy as np, pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'pipeline'))
import alertas as A

REF = os.path.join(os.path.dirname(__file__), '..', 'ref')
P = A.parametros(REF)
FER = {pd.Timestamp('2026-12-08'), pd.Timestamp('2026-12-25')}
HAB, _ = A.calendario([], FER, '2026-11-01', '2027-01-15')


def test_calendario_y_proximo_habil():
    assert pd.Timestamp('2026-12-08') not in HAB and pd.Timestamp('2026-12-05') not in HAB
    assert A.prox_habil(HAB, '2026-12-18') == pd.Timestamp('2026-12-21')      # viernes -> lunes
    assert A.prox_habil(HAB, '2026-12-24') == pd.Timestamp('2026-12-28')      # Navidad + fin de semana
    assert A.prox_habil(HAB, '2026-12-07') == pd.Timestamp('2026-12-09')      # feriado en el medio


def test_dias_devengados_por_convencion():
    # viernes 17->18/12: un día corrido; devengando hasta el próximo hábil son 3 (18 -> 21)
    assert A.dias_dev('dia', '2026-12-17', '2026-12-18', HAB)[0] == 1
    assert A.dias_dev('proximo_habil', '2026-12-17', '2026-12-18', HAB)[0] == 3
    # lunes 18->21/12: al revés
    assert A.dias_dev('dia', '2026-12-18', '2026-12-21', HAB)[0] == 3
    assert A.dias_dev('proximo_habil', '2026-12-18', '2026-12-21', HAB)[0] == 1
    # una semana completa da 7 en las dos
    assert A.dias_dev('dia', '2026-12-11', '2026-12-18', HAB)[0] == A.dias_dev('proximo_habil', '2026-12-11', '2026-12-18', HAB)[0] == 7


def _serie(conv, tna=0.25, ruido=0.0, seed=1):
    rng = np.random.default_rng(seed)
    f = [d for d in HAB if d <= pd.Timestamp('2027-01-10')]
    v, out = 1000.0, []
    for i, d in enumerate(f):
        if i:
            n = A.dias_dev(conv, f[i - 1], d, HAB)[0]
            v *= 1 + tna * n / 365 * (1 + ruido * rng.standard_normal())
        out.append((d, v))
    return pd.DataFrame(out, columns=['fecha', 'vcp'])


def test_inferir_convencion():
    p = dict(P, conv_min_obs=20)
    assert A.inferir_convencion(_serie('proximo_habil'), HAB, p)[0] == 'proximo_habil'
    assert A.inferir_convencion(_serie('dia'), HAB, p)[0] == 'dia'
    # con mucho ruido (valuación a mercado) no se elige ninguna
    assert A.inferir_convencion(_serie('proximo_habil', ruido=3.0), HAB, p)[0] == 'indeterminada'


def test_ventanas_tna():
    s = _serie('proximo_habil', tna=0.25)
    w = A.ventanas({'x': s}, 'x', pd.Timestamp('2026-12-18'), ['1d', '7d', 'MTD'], 'proximo_habil', HAB)
    assert w['1d']['dias_dev'] == 3 and abs(w['1d']['tna'] - 0.25) < 1e-9
    # la TNA de una ventana es rendimiento capitalizado × 365 / días: apenas por encima de la tasa diaria simple
    assert 0.25 < w['7d']['tna'] < 0.2505 and w['MTD']['dias_dev'] == 20 and 0.25 < w['MTD']['tna'] < 0.252


def test_dias_sin_operatoria_de_fci():
    # 24 y 31/12/2026: los bancos abren (o tienen asueto) pero los FCI no operan; el VCP del 23/12 devenga hasta el 28/12
    hab, _ = A.calendario([], FER | A.dias_sin_operatoria(REF), '2026-12-01', '2027-01-15')
    assert A.dias_dev('proximo_habil', '2026-12-22', '2026-12-23', hab)[0] == 5
    assert A.dias_dev('proximo_habil', '2026-12-23', '2026-12-28', hab)[0] == 1
    assert A.dias_dev('proximo_habil', '2026-12-29', '2026-12-30', hab)[0] == 5      # 30/12 -> 04/01
    # VCP reales de IOL Cash Management A: 12.935,207 (22/12), 12.980,049 (23/12), 12.992,189 (28/12)
    s = pd.DataFrame({'fecha': pd.to_datetime(['2026-12-22', '2026-12-23', '2026-12-28']), 'vcp': [12935.207, 12980.049, 12992.189]})
    w = A.ventanas({'x': s}, 'x', pd.Timestamp('2026-12-28'), ['1d'], 'proximo_habil', hab)['1d']
    assert w['dias_dev'] == 1 and abs(w['tna'] - 0.3414) < 1e-3


def test_dia_con_pocas_clases_no_es_habil():
    obs = pd.Series({pd.Timestamp('2026-12-22'): 3968, pd.Timestamp('2026-12-23'): 3978, pd.Timestamp('2026-12-24'): 322,
                     pd.Timestamp('2026-12-28'): 3900, pd.Timestamp('2026-12-29'): 300})
    d = A.dias_sin_dato(obs, 0.5)
    assert d == {pd.Timestamp('2026-12-24'), pd.Timestamp('2026-12-25')}       # el 29, todavía incompleto, no se descarta


if __name__ == '__main__':
    for k, f in list(globals().items()):
        if k.startswith('test_'):
            f(); print('ok -', k)
