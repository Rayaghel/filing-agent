import math

import numpy as np

from src import drivers


def _panel(n=200, beta=-1.0, seed=0):
    """Price that moves -1x the dollar each month, plus noise."""
    rng = np.random.default_rng(seed)
    dollar = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    noise = rng.normal(0, 0.005, n)
    logp = np.log(4) + beta * np.log(dollar / dollar[0]) + np.cumsum(noise)
    months = [f"{2006 + (i + 2) // 12}-{(i + 2) % 12 + 1:02d}" for i in range(n)]
    return {"months": months, "price": list(np.exp(logp)), "drivers": {"dollar": list(dollar)}}


def test_attribution_recovers_known_beta():
    att = drivers.attribution(_panel(beta=-1.0))
    assert abs(att["betas"]["dollar"] + 1.0) < 0.1
    assert att["r2"] > 0.8
    e = att["explain_12m"]
    # contributions + unexplained reproduce the actual move
    total = math.log(1 + e["contributions"]["dollar"]) + math.log(1 + e["unexplained"])
    assert abs(math.exp(total) - 1 - e["actual"]) < 1e-9


def test_forecast_uses_no_future_data():
    p = _panel()
    t = 150
    a = drivers.forecast_as_of(p, t)
    shocked = dict(p, price=p["price"][: t + 1] + [x * 5 for x in p["price"][t + 1:]])
    b = drivers.forecast_as_of(shocked, t)
    assert a == b


def test_scenario_price_log_and_level_drivers():
    betas = {"dollar": -1.0, "real_yield": -0.07}
    p = drivers.scenario_price(100, betas, {"dollar": 0.10, "real_yield": 1.0})
    assert abs(p - 100 * math.exp(-math.log(1.1) - 0.07)) < 1e-9


def test_path_interpolates_horizons():
    path = drivers.path_from_horizons(100, {3: math.log(1.03), 6: math.log(1.06), 12: math.log(1.12)})
    assert len(path) == 12
    assert abs(path[2] - 103) < 1e-6 and abs(path[11] - 112) < 1e-6
