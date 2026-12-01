"""Copper smelter activity from free Sentinel-2 satellite imagery (pilot).

Smelters run furnaces at 1,200°C+ and pour molten slag and copper; this heat shows
up in Sentinel-2's short-wave infrared bands (B11 at 1.6 µm, B12 at 2.2 µm) as
"hot pixels" where B12 is unusually bright compared with B11 (Normalized Hotspot
Index, NHI = (B12 - B11) / (B12 + B11) > threshold). Counting hot pixels in clear
images, month by month, gives an activity index per smelter.

Data: Sentinel-2 L2A via Microsoft Planetary Computer (free, no account). Only a
small window around each site is read from the cloud-optimised images.

Limits (shown in the UI): 20 m pixels, one look every ~5 days, clouds block the
view, and a hot pixel means "something very hot was visible at that moment" —
it is a proxy for activity, not a production figure.
"""
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import numpy as np

from src.config import PROCESSED_DIR

DIR = PROCESSED_DIR / "smelters"
STAC = "https://planetarycomputer.microsoft.com/api/stac/v1"

# name, owner, country, approximate lat/lon (refined from imagery), capacity (kt copper/yr, approx), notes
SMELTERS = [
    ("Chuquicamata", "Codelco", "Chile", -22.305, -68.905, 400, ""),
    ("Caletones (El Teniente)", "Codelco", "Chile", -34.110, -70.452, 400, ""),
    ("Altonorte", "Glencore", "Chile", -23.788, -70.330, 350, ""),
    ("Potrerillos", "Codelco", "Chile", -26.432, -69.468, 170, ""),
    ("Chagres", "Anglo American", "Chile", -32.790, -70.950, 140, ""),
    ("Hernán Videla Lira (Paipote)", "Enami", "Chile", -27.430, -70.270, 100, ""),
    ("Ventanas", "Codelco", "Chile", -32.750, -71.480, 120, "Smelter closed May 2023 (control); the refinery next door still shows a little heat"),
    ("Ilo", "Southern Copper", "Peru", -17.545, -71.360, 360, ""),
    ("Kennecott (Garfield)", "Rio Tinto", "USA", 40.722, -112.200, 300, "Long maintenance shutdown 2023"),
    ("Miami", "Freeport-McMoRan", "USA", 33.405, -110.870, 220, ""),
    ("Hayden", "ASARCO / Grupo México", "USA", 33.005, -110.780, 200, "Idle since late 2019 (control)"),
    ("Atlantic Copper (Huelva)", "Freeport-McMoRan", "Spain", 37.235, -6.935, 300, ""),
    ("Hamburg", "Aurubis", "Germany", 53.525, 10.025, 400, ""),
    ("Pirdop", "Aurubis", "Bulgaria", 42.680, 24.180, 230, ""),
    ("Rönnskär", "Boliden", "Sweden", 64.670, 21.270, 230, ""),
    ("Głogów", "KGHM", "Poland", 51.680, 16.050, 450, ""),
    ("Mufulira", "Mopani", "Zambia", -12.550, 28.240, 200, ""),
    ("Tsumeb", "Dundee Precious Metals", "Namibia", -19.240, 17.710, 60, ""),
    ("Gresik (PT Smelting)", "Mitsubishi / Freeport", "Indonesia", -7.150, 112.650, 300, ""),
    ("Manyar (Gresik)", "Freeport Indonesia", "Indonesia", -7.070, 112.600, 400, "Started 2024; fire Oct 2024"),
    ("Naoshima", "Mitsubishi Materials", "Japan", 34.470, 133.990, 250, ""),
    ("Onsan", "LS MnM", "South Korea", 35.440, 129.350, 600, ""),
    ("Guixi", "Jiangxi Copper", "China", 28.300, 117.200, 900, ""),
]


def smelter_list() -> list[dict]:
    DIR.mkdir(parents=True, exist_ok=True)
    _seed()
    refined = json.loads((DIR / "locations.json").read_text()) if (DIR / "locations.json").exists() else {}
    out = []
    for name, owner, country, lat, lon, cap, note in SMELTERS:
        r = refined.get(name, {})
        out.append({"name": name, "owner": owner, "country": country, "lat": r.get("lat", lat),
                    "lon": r.get("lon", lon), "capacity_kt": cap, "note": note,
                    "located": r.get("status", "approximate")})
    return out


# ---------------------------------------------------------------- imagery

_CATALOG = None


def _catalog():
    global _CATALOG
    if _CATALOG is None:
        import planetary_computer as pc
        from pystac_client import Client
        _CATALOG = Client.open(STAC, modifier=pc.sign_inplace)
    return _CATALOG


def _bbox(lat, lon, half):
    return [lon - half, lat - half, lon + half, lat + half]


def _read(item, band, lat, lon, half):
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds
    with rasterio.open(item.assets[band].href) as src:
        b = transform_bounds("EPSG:4326", src.crs, *_bbox(lat, lon, half))
        win = from_bounds(*b, src.transform)
        arr = src.read(1, window=win, boundless=True, fill_value=0).astype(np.float32)
        return arr, src.window_transform(win), src.crs


def hot_pixels(item, lat, lon, half, nhi_min=0.1, b12_min=0.3):
    """Hot pixels in one image: count, and their lon/lat (for locating the smelter)."""
    off = 1000 if item.properties.get("s2:processing_baseline", "00.00") >= "04.00" else 0
    b12, tr, crs = _read(item, "B12", lat, lon, half)
    valid = b12 > 0
    if valid.mean() < 0.8:                      # mostly outside this image's footprint
        return None
    r12 = (b12 - off) / 1e4
    cand = r12 > b12_min
    if not cand.any():
        return {"hot": 0, "points": []}
    b11, _, _ = _read(item, "B11", lat, lon, half)
    r11 = (b11[: r12.shape[0], : r12.shape[1]] - off) / 1e4
    nhi = (r12 - r11) / (r12 + r11 + 1e-6)
    hot = cand & (nhi > nhi_min)
    rows, cols = np.nonzero(hot)
    pts = []
    if len(rows):
        from rasterio.transform import xy
        from rasterio.warp import transform
        xs, ys = xy(tr, rows, cols)
        lons, lats = transform(crs, "EPSG:4326", list(xs), list(ys))
        pts = list(zip(lats, lons))
    return {"hot": int(hot.sum()), "points": pts}


def scenes(lat, lon, half, start, end, max_cloud=30):
    items = list(_catalog().search(collections=["sentinel-2-l2a"], bbox=_bbox(lat, lon, half),
                                   datetime=f"{start}/{end}", query={"eo:cloud_cover": {"lt": max_cloud}}).items())
    # group by day (overlapping tiles repeat the same pass); least cloudy tile first
    by_day = {}
    for it in items:
        by_day.setdefault(it.datetime.date().isoformat(), []).append(it)
    return [(d, sorted(v, key=lambda i: i.properties["eo:cloud_cover"])) for d, v in sorted(by_day.items())]


def look(day_items, lat, lon, half, **kw):
    """Hot pixels for one day, from the first tile that covers the whole window."""
    for it in day_items:
        r = hot_pixels(it, lat, lon, half, **kw)
        if r is not None:
            return {**r, "cloud": it.properties["eo:cloud_cover"]}
    return None


# ---------------------------------------------------------------- locating sites

LOCATE_YEARS = {"Ventanas": ("2021-01-01", "2022-12-31"), "Hayden": ("2017-01-01", "2018-12-31"),
                "Manyar (Gresik)": ("2025-06-01", "2026-10-31")}


def locate(name, lat, lon, half=0.05, n=14):
    """Search a ~11 km box over clear images; re-centre on where heat repeatedly appears."""
    start, end = LOCATE_YEARS.get(name, ("2023-01-01", "2024-12-31"))
    days = scenes(lat, lon, half, start, end, max_cloud=15)
    if len(days) > n:                                   # spread the sample across the period
        days = [days[int(i * len(days) / n)] for i in range(n)]
    cells, seen_days = {}, 0
    for d, its in days:
        r = look(its, lat, lon, half)
        if not r or not r["hot"]:
            continue
        seen_days += 1
        for la, lo in r["points"]:
            k = (round(la / 0.004), round(lo / 0.004))          # ~400 m grid
            cells[k] = cells.get(k, 0) + 1
    if not cells:
        return {"status": "no heat seen", "lat": lat, "lon": lon, "days_checked": len(days)}
    (ki, kj), hits = max(cells.items(), key=lambda kv: kv[1])
    new_lat, new_lon = ki * 0.004, kj * 0.004
    shift_km = ((new_lat - lat) ** 2 + ((new_lon - lon) * np.cos(np.radians(lat))) ** 2) ** 0.5 * 111
    return {"status": "located" if seen_days >= 3 else "weak", "lat": round(new_lat, 4), "lon": round(new_lon, 4),
            "days_with_heat": seen_days, "days_checked": len(days), "shift_km": round(shift_km, 1)}


def locate_all(workers: int = 6) -> dict:
    DIR.mkdir(parents=True, exist_ok=True)
    path = DIR / "locations.json"
    done = json.loads(path.read_text()) if path.exists() else {}
    todo = [s for s in SMELTERS if s[0] not in done]

    def work(s):
        name, _, _, lat, lon, _, _ = s
        try:
            return name, locate(name, lat, lon)
        except Exception as e:
            return name, {"status": f"error: {e}", "lat": lat, "lon": lon}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for name, r in ex.map(work, todo):
            done[name] = r
            print(f"  {name:32} {r}", flush=True)
            path.write_text(json.dumps(done, indent=1))
    return done


# ---------------------------------------------------------------- monthly activity

def _months(start: str, end: str) -> list[str]:
    y, m = int(start[:4]), int(start[5:7])
    out = []
    while f"{y}-{m:02d}" <= end:
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def month_activity(lat, lon, month, half=0.012, per_month=4, days=None):
    """Up to `per_month` clear looks in a ~2.7 km box: share of looks with heat, average hot pixels."""
    import calendar
    if days is None:
        y, m = int(month[:4]), int(month[5:7])
        days = scenes(lat, lon, half, f"{month}-01", f"{month}-{calendar.monthrange(y, m)[1]:02d}", max_cloud=30)
    days = sorted(days, key=lambda d: d[1][0].properties["eo:cloud_cover"])[:per_month]
    looks = []
    for d, its in days:
        r = look(its, lat, lon, half)
        if r is not None:
            looks.append({"day": d, "hot": r["hot"], "cloud": round(r["cloud"], 1)})
    if not looks:
        return {"looks": 0}
    hot = [x["hot"] for x in looks]
    return {"looks": len(looks), "share_hot": sum(h > 0 for h in hot) / len(hot),
            "mean_hot": float(np.mean(hot)), "days": looks}


SEED = Path(__file__).resolve().parent.parent / "seed" / "smelters"


def _seed() -> None:
    """Copy the bundled history (built once, ~25 min) so a new server only reads new months."""
    if SEED.exists():
        for f in SEED.glob("*.json"):
            if not (DIR / f.name).exists():
                shutil.copy(f, DIR / f.name)


def _site_path(name):
    return DIR / f"site_{name.split(' (')[0].replace(' ', '_')}.json"


def build(start: str = "2019-01", end: str | None = None, workers: int = 8) -> None:
    """Fill per-smelter monthly activity (cached; only missing months and the current month are read).

    One catalogue search per smelter covers the whole period; then each month's
    clearest images are read in parallel.
    """
    end = end or date.today().isoformat()[:7]
    current = date.today().isoformat()[:7]
    DIR.mkdir(parents=True, exist_ok=True)
    _seed()
    for s in smelter_list():
        path = _site_path(s["name"])
        data = json.loads(path.read_text()) if path.exists() else {}
        todo = [m for m in _months(start, end) if m not in data or m == current or data[m].get("error")]
        if not todo:
            continue
        t0 = time.time()
        by_month = {}
        for d, its in scenes(s["lat"], s["lon"], 0.012, f"{todo[0]}-01", f"{todo[-1]}-28T23:59:59Z"
                             if todo[-1] != end else date.today().isoformat(), max_cloud=30):
            by_month.setdefault(d[:7], []).append((d, its))

        def work(m):
            err = ""
            for attempt in range(3):
                try:
                    return m, month_activity(s["lat"], s["lon"], m, days=by_month.get(m, []))
                except Exception as e:
                    err = str(e)
                    time.sleep(3 * (attempt + 1))
            return m, {"looks": 0, "error": err[:200]}

        with ThreadPoolExecutor(max_workers=workers) as ex:
            for m, r in ex.map(work, todo):
                data[m] = r
        path.write_text(json.dumps(data))
        print(f"  {s['name']}: {len(todo)} months in {time.time() - t0:.0f}s", flush=True)


def load_site(name: str) -> dict:
    p = _site_path(name)
    return json.loads(p.read_text()) if p.exists() else {}



# ---------------------------------------------------------------- index + validation

# Known events used to check that the index sees what really happened.
EVENTS = [
    {"smelter": "Ventanas", "event": "Closed by Codelco, May 2023", "before": ("2021-01", "2023-03"),
     "after": ("2023-07", "2026-12"), "expect": "down"},
    {"smelter": "Hayden", "event": "Idled by ASARCO, late 2019 (strike/market)", "before": ("2019-01", "2019-09"),
     "after": ("2020-06", "2026-12"), "expect": "down"},
    {"smelter": "Kennecott (Garfield)", "event": "Smelter rebuild, Apr–Nov 2023", "before": ("2022-01", "2023-02"),
     "after": ("2023-05", "2023-10"), "expect": "down"},
    {"smelter": "Manyar (Gresik)", "event": "New smelter starts up, mid-2024", "before": ("2022-01", "2024-03"),
     "after": ("2024-07", "2026-12"), "expect": "up"},
    {"smelter": "Mufulira", "event": "Mopani recapitalised (IRH), 2024 restart of full operations", "before": ("2021-01", "2023-06"),
     "after": ("2024-06", "2026-12"), "expect": "info"},
]


INDEX_HALF = 0.012     # half-width (degrees) of the box counted for the index, ~2.7 km
MIN_BASELINE = 3.0     # hot pixels per clear image in a normal month


def _smooth(vals: list, w: int = 3) -> list:
    out = []
    for i in range(len(vals)):
        win = [v for v in vals[max(0, i - w + 1): i + 1] if v is not None]
        out.append(sum(win) / len(win) if win else None)
    return out


def site_series(name: str, months: list[str]) -> dict:
    """Monthly activity for one smelter: raw hot-pixel mean, and % of its own normal level."""
    data = load_site(name)
    raw = [data.get(m, {}).get("mean_hot") if data.get(m, {}).get("looks") else None for m in months]
    share = [data.get(m, {}).get("share_hot") if data.get(m, {}).get("looks") else None for m in months]
    vals = [v for v in raw if v is not None]
    # "Normal" = 75th percentile of the months it was seen: robust to clouds and to idle spells.
    base = float(np.percentile(vals, 75)) if len(vals) >= 6 else None
    # Hot-pixel counts are strongly seasonal (sun angle; at Guixi/Onsan June is 20-40x
    # January), so each month is compared with the same calendar month in other years.
    by_cal = {}
    for m, v in zip(months, raw):
        if v is not None:
            by_cal.setdefault(m[5:7], []).append(v)
    cal_base = {k: float(np.percentile(v, 75)) for k, v in by_cal.items() if len(v) >= 3}
    pct = []
    for m, v in zip(months, raw):
        b = max(cal_base.get(m[5:7], base or 0), (base or 0) * 0.15)   # floor: avoid dividing by ~0
        pct.append(None if (v is None or not base or not b) else min(v / b, 2.0) * 100)
    return {"raw": raw, "share": share, "pct": pct, "pct_3m": _smooth(pct), "baseline": base, "cal_base": cal_base,
            "looks": [data.get(m, {}).get("looks", 0) for m in months]}


def status(name: str, pct_3m: list, measurable: bool, cal_base: dict | None = None) -> dict:
    """Running / running low / possible stop, from the seasonally adjusted 3-month level.

    Possible stop: under 15% of normal for the season. Running low: under 40%.
    A single look "shows heat" when it has at least 30% of that calendar month's normal
    hot-pixel count (a stray pixel or two is noise, e.g. a refinery next to a closed smelter).
    """
    if not measurable:
        return {"status": "unmeasurable", "why": "Too little heat is visible here to judge."}
    data = load_site(name)
    looks = sorted((l for m in sorted(data)[-3:] for l in data[m].get("days", [])), key=lambda l: l["day"])[-4:]
    seen = sum(l["hot"] >= max(2.0, 0.3 * (cal_base or {}).get(l["day"][5:7], 0)) for l in looks)
    cur = next((v for v in reversed(pct_3m) if v is not None), None)
    tail = f"; heat in {seen} of the last {len(looks)} clear images" if looks else ""
    if cur is None:
        return {"status": "unknown", "why": "No clear images recently."}
    if cur < 15:
        return {"status": "possible_stop", "why": f"Heat at {cur:.0f}% of normal for the season over 3 months{tail}."}
    if cur < 40:
        return {"status": "low", "why": f"Heat at {cur:.0f}% of normal for the season over 3 months{tail}."}
    return {"status": "running", "why": f"Heat at {cur:.0f}% of normal for the season{tail}."}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def index(start: str = "2019-01", end: str | None = None) -> dict:
    end = end or date.today().isoformat()[:7]
    months = _months(start, end)
    sites = {s["name"]: {**s, **site_series(s["name"], months)} for s in smelter_list()}

    def agg(names):
        out = []
        for i in range(len(months)):
            num = den = 0.0
            for n in names:
                st = sites[n]
                # carry the last smoothed value forward up to 3 months through cloudy gaps
                v = next((st["pct_3m"][j] for j in range(i, max(-1, i - 4), -1) if st["pct_3m"][j] is not None), None)
                if v is not None:
                    num += v * st["capacity_kt"]
                    den += st["capacity_kt"]
            out.append(round(num / den, 1) if den else None)
        return out

    # Sites whose normal level is only a few hot pixels per image swing 0%↔200% on noise;
    # they stay in the table but are left out of the index. Closed controls (Ventanas,
    # Hayden) count: lost capacity is real.
    for st in sites.values():
        st["measurable"] = bool(st["baseline"] and st["baseline"] >= MIN_BASELINE)
    names = [n for n, st in sites.items() if st["measurable"]]
    by_country = {}
    for n in names:
        st = sites[n]
        by_country.setdefault(st["country"], []).append(n)
    checks = []
    for e in EVENTS:
        st = sites.get(e["smelter"])
        if not st:
            continue
        def window(a, b):
            return _mean([st["raw"][i] for i, m in enumerate(months) if a <= m <= b])
        b, a = window(*e["before"]), window(*e["after"])
        ok = None
        if b is not None and a is not None and e["expect"] in ("up", "down"):
            ok = (a < 0.5 * b) if e["expect"] == "down" else (a > 2 * b + 1)
        checks.append({**e, "before_hot": None if b is None else round(b, 1),
                       "after_hot": None if a is None else round(a, 1), "passed": ok})
    return {
        "months": months,
        "world": agg(names),
        "countries": {c: agg(ns) for c, ns in sorted(by_country.items(), key=lambda kv: -sum(sites[n]["capacity_kt"] for n in kv[1]))},
        "sites": [{k: st[k] for k in ("name", "owner", "country", "lat", "lon", "capacity_kt", "note", "baseline", "measurable")}
                  | {"pct_3m": [None if v is None else round(v, 1) for v in st["pct_3m"]],
                     "raw": [None if v is None else round(v, 1) for v in st["raw"]],
                     "looks": st["looks"], **status(st["name"], st["pct_3m"], st["measurable"], st["cal_base"]),
                     "last_look": next((l["day"] for m in sorted(load_site(st["name"]), reverse=True)
                                        for l in sorted(load_site(st["name"])[m].get("days", []), key=lambda x: x["day"], reverse=True)), None)}
                    for st in sites.values()],
        "checks": checks,
    }


def icsg_test(ix: dict) -> dict:
    """Does the satellite index track ICSG's refined-production growth? (year-to-date, same months)"""
    from src.supply import copper_monthly
    cm = copper_monthly()
    rows = []
    for m, r in cm.items():
        yoy = r.get("icsg_refined_yoy")
        if yoy is None or m not in ix["months"]:
            continue
        y, mm = int(m[:4]), int(m[5:7])
        cur = [ix["world"][ix["months"].index(f"{y}-{k:02d}")] for k in range(1, mm + 1) if f"{y}-{k:02d}" in ix["months"]]
        prev = [ix["world"][ix["months"].index(f"{y-1}-{k:02d}")] for k in range(1, mm + 1) if f"{y-1}-{k:02d}" in ix["months"]]
        a, b = _mean(cur), _mean(prev)
        if a and b and len(prev) == mm:
            rows.append({"month": m, "icsg_refined_ytd_yoy": yoy, "satellite_ytd_yoy": round((a / b - 1) * 100, 1)})
    out = {"rows": rows, "n": len(rows)}
    if len(rows) >= 6:
        from scipy.stats import spearmanr
        r, p = spearmanr([x["icsg_refined_ytd_yoy"] for x in rows], [x["satellite_ytd_yoy"] for x in rows])
        out.update({"spearman": round(float(r), 2), "p_naive": round(float(p), 3)})
    return out


def price_test(ix: dict) -> dict:
    """Do changes in smelter heat line up with copper price moves (same or following months)?"""
    import pandas as pd
    from scipy.stats import spearmanr, t as tdist
    from src.market import commodity_history
    h = commodity_history("copper")
    p = pd.Series(h["close"], index=[d[:7] for d in h["dates"]])
    p = np.log(p[~p.index.duplicated(keep="last")])
    w = pd.Series(ix["world"], index=ix["months"], dtype=float)
    df = pd.DataFrame({"p": p, "w": w}).dropna()
    d3 = df.w.diff(3)
    out = {}
    for key, y in (("same_3m", df.p - df.p.shift(3)), ("next_3m", df.p.shift(-3) - df.p),
                   ("next_6m", df.p.shift(-6) - df.p)):
        m = pd.concat([d3, y], axis=1).dropna()
        if len(m) < 12:
            continue
        r = float(spearmanr(m.iloc[:, 0], m.iloc[:, 1])[0])
        n = max(len(m) // 3, 4)                     # overlapping 3-month windows: ~1/3 independent
        tt = r * np.sqrt((n - 2) / max(1 - r * r, 1e-9))
        out[key] = {"rho": round(r, 2), "n": len(m), "eff_n": n, "p": round(float(2 * tdist.sf(abs(tt), n - 2)), 2)}
    return out


def summary() -> dict:
    ix = index()
    try:
        ix["price_test"] = price_test(ix)
    except Exception as e:
        ix["price_test"] = {"error": str(e)}
    try:
        ix["icsg_test"] = icsg_test(ix)
    except Exception as e:
        ix["icsg_test"] = {"error": str(e)}
    ix["updated"] = date.today().isoformat()
    (DIR / "summary.json").write_text(json.dumps(ix))
    return ix


# ---------------------------------------------------------------- pictures

def _stretch(a, lo=2, hi=98):
    v = a[a > 0]
    if not v.size:
        return np.zeros_like(a, dtype=np.uint8)
    l, h = np.percentile(v, lo), np.percentile(v, hi)
    return (np.clip((a - l) / max(h - l, 1e-6), 0, 1) * 255).astype(np.uint8)


def snapshot(name: str, day: str | None = None, half: float = 0.02, out=None, size: int = 440) -> dict | None:
    """Save a picture of one clear look: natural colour | short-wave infrared, hot pixels marked.

    day: 'YYYY-MM-DD' (that day) or 'YYYY-MM' (clearest day that month); default = latest clear look.
    """
    from PIL import Image, ImageDraw
    s = next(x for x in smelter_list() if x["name"] == name)
    lat, lon = s["lat"], s["lon"]
    if day and len(day) == 10:
        rng = (day, day)
    elif day:
        import calendar
        y, m = int(day[:4]), int(day[5:7])
        rng = (f"{day}-01", f"{day}-{calendar.monthrange(y, m)[1]:02d}")
    else:
        from datetime import timedelta
        rng = ((date.today() - timedelta(days=75)).isoformat(), date.today().isoformat())
    days = scenes(lat, lon, half, *rng, max_cloud=20 if not day else 60)
    if not day:
        days = days[::-1]            # newest first
    else:
        days = sorted(days, key=lambda d: d[1][0].properties["eo:cloud_cover"])
    for d, its in days:
        for it in its:
            r = hot_pixels(it, lat, lon, half)
            if r is None:
                continue
            off = 1000 if it.properties.get("s2:processing_baseline", "00.00") >= "04.00" else 0
            rgb = [_read(it, b, lat, lon, half)[0] for b in ("B04", "B03", "B02")]
            sw = [_read(it, b, lat, lon, half)[0] for b in ("B12", "B11", "B8A")]
            r12, r11 = (sw[0] - off) / 1e4, (sw[1] - off) / 1e4
            hot = (r12 > 0.3) & ((r12 - r11) / (r12 + r11 + 1e-6) > 0.1)
            nat = Image.fromarray(np.dstack([_stretch(np.minimum(b, np.percentile(b, 99.5))) for b in rgb])).resize((size, size))
            swir = Image.fromarray(np.dstack([_stretch(b) for b in sw])).resize((size, size), Image.NEAREST)
            mask = Image.fromarray((hot * 255).astype(np.uint8)).resize((size, size), Image.NEAREST)
            canvas = Image.new("RGB", (size * 2 + 12, size + 34), (18, 18, 20))
            for x0, img in ((0, nat), (size + 12, swir)):
                img = img.copy()
                red = Image.new("RGB", img.size, (255, 40, 40))
                img.paste(red, (0, 0), mask.point(lambda v: 210 if v else 0))
                canvas.paste(img, (x0, 34))
            dr = ImageDraw.Draw(canvas)
            f = INDEX_HALF / half                     # the box the index actually counts
            a, b = int(size * (1 - f) / 2), int(size * (1 + f) / 2)
            for x0 in (0, size + 12):
                dr.rectangle([x0 + a, 34 + a, x0 + b, 34 + b], outline=(255, 215, 0), width=1)
            km = half * 2 * 111
            dr.text((6, 4), f"{name} · {d} · {int(hot.sum())} hot pixels (red) · cloud {it.properties['eo:cloud_cover']:.0f}%", fill=(235, 235, 235))
            dr.text((6, 18), f"left: natural colour   right: short-wave infrared   image {km:.1f} km wide · yellow = area counted", fill=(160, 160, 165))
            out = out or (DIR / "images" / f"{_site_path(name).stem}.png")
            out.parent.mkdir(parents=True, exist_ok=True)
            canvas.save(out, optimize=True)
            return {"day": d, "hot": int(hot.sum()), "path": str(out), "cloud": it.properties["eo:cloud_cover"]}
    return None

if __name__ == "__main__":
    import sys
    if "--locate" in sys.argv:
        locate_all()
    build(*[a for a in sys.argv[1:] if not a.startswith("--")])
    summary()
