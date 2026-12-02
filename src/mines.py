"""Mine-site activity from NASA night-time lights (Black Marble, VIIRS), pilot.

A working mine lights its pit, plant, camp and haul roads all night; a stopped one goes
dark. NASA's Black Marble monthly product (VNP46A3, ~500 m pixels, moonlight- and
cloud-corrected) gives one composite per month. We add up the light in an ~11 km box
around each mine and compare it with the mine's own recent normal.

What we tested first (see EVENTS): it clearly caught Cobre Panamá's shutdown (-85%)
and the 2022 Las Bambas blockade (about -25%); it did NOT see Peñasquito's 2023 strike
(the lights stayed on). Radar and daytime imagery were tried and rejected: rain, snow
and sun angle swamped the signal.

Data: NASA LAADS DAAC, needs a free Earthdata token (env EARTHDATA_TOKEN on the
server; in a cloud session the network proxy adds it). Only the small block around each
mine is read from each tile (~2 MB instead of ~60 MB).
"""
import io
import json
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import requests

from src.config import PROCESSED_DIR

DIR = PROCESSED_DIR / "mines"
SEED = Path(__file__).resolve().parent.parent / "seed" / "mines"
BASE = "https://ladsweb.modaps.eosdis.nasa.gov/archive/allData/5200/VNP46A3"
HALF = 0.05          # half-width of the box in degrees (~11 km box)
START_YEAR = 2019

# name, tickers, country, lat, lon, kind, note
MINES = [
    ("Morenci", ["FCX"], "USA", 33.08, -109.35, "open pit", ""),
    ("Bagdad", ["FCX"], "USA", 34.58, -113.20, "open pit", ""),
    ("Cerro Verde", ["FCX"], "Peru", -16.53, -71.59, "open pit", ""),
    ("Grasberg", ["FCX"], "Indonesia", -4.06, 137.11, "underground", "Mud rush Sep 2025 halted underground mining"),
    ("Toquepala", ["SCCO"], "Peru", -17.25, -70.61, "open pit", ""),
    ("Cuajone", ["SCCO"], "Peru", -17.04, -70.71, "open pit", ""),
    ("Buenavista (Cananea)", ["SCCO"], "Mexico", 30.97, -110.33, "open pit", ""),
    ("La Caridad", ["SCCO"], "Mexico", 30.33, -109.57, "open pit", ""),
    ("Highland Valley", ["TECK"], "Canada", 50.49, -121.05, "open pit", ""),
    ("Quebrada Blanca", ["TECK"], "Chile", -21.00, -68.80, "open pit", "QB2 ramp-up 2023-25"),
    ("Antamina", ["TECK"], "Peru", -9.54, -77.05, "open pit", "Teck 22.5%"),
    ("Constancia", ["HBM"], "Peru", -14.47, -71.78, "open pit", ""),
    ("Copper Mountain", ["HBM"], "Canada", 49.33, -120.53, "open pit", ""),
    ("Gibraltar", ["TGB"], "Canada", 52.52, -122.27, "open pit", ""),
    ("Bingham Canyon", ["RIO"], "USA", 40.52, -112.15, "open pit", ""),
    ("Oyu Tolgoi", ["RIO"], "Mongolia", 43.00, 106.86, "underground + pit", ""),
    ("Escondida", ["RIO"], "Chile", -24.27, -69.07, "open pit", "Rio 30%"),
    ("Carajás", ["VALE"], "Brazil", -6.07, -50.17, "open pit", "Iron ore"),
    ("Salobo", ["VALE"], "Brazil", -5.79, -50.53, "open pit", "Copper"),
    ("Peñasquito", ["NEM", "WPM"], "Mexico", 24.66, -101.68, "open pit", "Strike Jun-Oct 2023"),
    ("Boddington", ["NEM"], "Australia", -32.75, 116.37, "open pit", ""),
    ("Cadia", ["NEM"], "Australia", -33.45, 148.99, "underground", ""),
    ("Lihir", ["NEM"], "Papua New Guinea", -3.12, 152.64, "open pit", ""),
    ("Nevada Gold Mines (Goldstrike)", ["B", "NEM"], "USA", 40.98, -116.36, "pit + underground", ""),
    ("Pueblo Viejo", ["B"], "Dominican Rep.", 18.93, -70.17, "open pit", ""),
    ("Lumwana", ["B"], "Zambia", -12.25, 25.83, "open pit", ""),
    ("Detour Lake", ["AEM"], "Canada", 50.02, -79.69, "open pit", ""),
    ("Canadian Malartic", ["AEM"], "Canada", 48.12, -78.13, "open pit", ""),
    ("Tasiast", ["KGC"], "Mauritania", 20.57, -15.53, "open pit", ""),
    ("Paracatu", ["KGC"], "Brazil", -17.19, -46.87, "open pit", ""),
    ("Fort Knox", ["KGC"], "USA", 65.00, -147.36, "open pit", "No summer data this far north"),
    ("Geita", ["AU"], "Tanzania", -2.87, 32.17, "pit + underground", ""),
    ("Greenstone", ["EQX"], "Canada", 49.72, -86.93, "open pit", "Started 2024"),
    ("Çöpler", ["SSRM"], "Türkiye", 39.426, 38.545, "open pit", "Landslide Feb 2024; suspended"),
    ("Mountain Pass", ["MP"], "USA", 35.48, -115.53, "open pit", ""),
    ("Cobre Panamá", [], "Panama", 8.838, -80.655, "open pit", "First Quantum; shut Nov 2023 (control)"),
    ("Las Bambas", [], "Peru", -14.09, -72.33, "open pit", "MMG; blockade Apr-Jun 2022 (control)"),
]

EVENTS = [
    {"mine": "Cobre Panamá", "event": "Government-ordered shutdown, Nov 2023", "before": ("2022-01", "2023-10"),
     "after": ("2024-03", "2025-12"), "expect": "down"},
    {"mine": "Las Bambas", "event": "Community blockade, Apr-Jun 2022", "before": ("2021-03", "2022-03"),
     "after": ("2022-04", "2022-06"), "expect": "down"},
    {"mine": "Peñasquito", "event": "Workers' strike, Jun-Oct 2023", "before": ("2022-06", "2023-05"),
     "after": ("2023-06", "2023-09"), "expect": "down"},
    {"mine": "Çöpler", "event": "Heap-leach landslide, Feb 2024 (rescue work kept the site lit)",
     "before": ("2022-03", "2024-01"), "after": ("2024-03", "2024-12"), "expect": "down"},
    {"mine": "Grasberg", "event": "Underground mud rush halts Grasberg Block Cave, Sep 2025",
     "before": ("2025-03", "2025-08"), "after": ("2025-10", "2026-03"), "expect": "down"},
]


# ---------------------------------------------------------------- remote HDF5 reading

class RangeFile(io.RawIOBase):
    """File-like object over HTTP range requests, so h5py reads only the bytes it needs."""

    def __init__(self, url, session, block=256 * 1024):
        self.url, self.s, self.block, self.pos, self.cache = url, session, block, 0, {}
        for k in range(5):                   # LAADS gives transient 502/503s under load
            try:
                r = self.s.get(url, headers={"Range": "bytes=0-0"}, timeout=60, allow_redirects=True)
            except requests.RequestException:
                r = None
            if r is not None and r.status_code < 500:
                break
            time.sleep(5 * (k + 1))
        if r is None or r.status_code not in (200, 206) or "Content-Range" not in r.headers:
            raise RuntimeError(f"NASA download refused ({r.status_code}); is the Earthdata token set?")
        self.size = int(r.headers["Content-Range"].split("/")[1])

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _blk(self, i):
        if i not in self.cache:
            a = i * self.block
            b = min(self.size, a + self.block) - 1
            err = None
            for k in range(4):
                try:
                    r = self.s.get(self.url, headers={"Range": f"bytes={a}-{b}"}, timeout=90)
                    r.raise_for_status()
                    self.cache[i] = r.content
                    break
                except Exception as e:
                    err = e
                    time.sleep(2 * (k + 1))
            else:
                raise RuntimeError(f"range read failed: {err}")
        return self.cache[i]

    def readinto(self, buf):
        n = min(len(buf), self.size - self.pos)
        if n <= 0:
            return 0
        out, p = bytearray(), self.pos
        while len(out) < n:
            i = p // self.block
            off = p - i * self.block
            chunk = self._blk(i)[off: off + n - len(out)]
            out += chunk
            p += len(chunk)
        buf[:n] = out
        self.pos += n
        return n


def _session():
    s = requests.Session()
    tok = os.environ.get("EARTHDATA_TOKEN", "").strip()
    if tok:
        s.headers["Authorization"] = f"Bearer {tok}"
    s.headers["User-Agent"] = "filing-agent/0.1"
    return s


def _get_json(url, s):
    for k in range(5):
        try:
            return s.get(url, timeout=90).json()["content"]
        except Exception:
            time.sleep(3 * (k + 1))
    return None


def tile_of(lat, lon):
    return int((lon + 180) // 10), int((90 - lat) // 10)


def mine_list() -> list[dict]:
    return [{"name": n, "tickers": t, "country": c, "lat": la, "lon": lo, "kind": k, "note": no}
            for n, t, c, la, lo, k, no in MINES]


def _read_tile(url, pts, s):
    """Sum of night-light radiance in the box around each point (snow-free composite, else snow)."""
    import h5py
    f = RangeFile(url, s)
    out = {}
    with h5py.File(io.BufferedReader(f, 256 * 1024), "r") as h:
        g = h["HDFEOS/GRIDS/VIIRS_Grid_DNB_2d/Data Fields"]
        for name, (lat, lon) in pts.items():
            hh, vv = tile_of(lat, lon)
            lon0, lat0 = -180 + hh * 10, 90 - vv * 10
            res = None
            for key in ("AllAngle_Composite_Snow_Free", "AllAngle_Composite_Snow_Covered"):
                ds = g[key]
                px = 10 / ds.shape[0]
                r0, r1 = int((lat0 - (lat + HALF)) / px), int((lat0 - (lat - HALF)) / px) + 1
                c0, c1 = int((lon - HALF - lon0) / px), int((lon + HALF - lon0) / px) + 1
                a = ds[max(r0, 0):r1, max(c0, 0):c1].astype(np.float32)
                fill = np.ravel(ds.attrs.get("_FillValue", [65535]))[0]
                valid = a != fill
                a = a * float(np.ravel(ds.attrs.get("scale_factor", [1]))[0])
                if valid.mean() >= 0.8:
                    res = {"sum": round(float(a[valid].sum()), 1), "lit": int((a[valid] > 5).sum()),
                           "valid": round(float(valid.mean()), 2), "snow": key.endswith("Covered")}
                    break
            out[name] = res
    return out


def _month_of(year, doy):
    return (date(year, 1, 1) + timedelta(int(doy) - 1)).isoformat()[:7]


def _seed():
    DIR.mkdir(parents=True, exist_ok=True)
    if SEED.exists():
        for p in SEED.glob("*.json"):
            if not (DIR / p.name).exists():
                shutil.copy(p, DIR / p.name)


_PROC_SESSION = None


def _tile_job(job):
    """One (month, tile) read, run in a worker process."""
    global _PROC_SESSION
    m, tk, url, pts = job
    if _PROC_SESSION is None:
        _PROC_SESSION = _session()
    try:
        return m, _read_tile(url, pts, _PROC_SESSION)
    except Exception as e:
        print(f"  {m} {tk} failed: {e}", flush=True)
        return m, {}


def build(workers: int = 8) -> int:
    """Fetch every month not yet stored (and re-check months missing any mine). Returns months fetched."""
    _seed()
    s = _session()
    cache_p = DIR / "nightlights.json"
    data = json.loads(cache_p.read_text()) if cache_p.exists() else {}
    mines = {m["name"]: (m["lat"], m["lon"]) for m in mine_list()}
    jobs = []
    today = date.today()
    for y in range(START_YEAR, today.year + 1):   # monthly folders are named by day-of-year of the 1st
        for mo in range(1, 13):
            d = date(y, mo, 1)
            if (today - d).days < 35:              # NASA posts a month ~4-6 weeks after it ends
                break
            m = d.isoformat()[:7]
            missing = [n for n in mines if n not in data.get(m, {})]
            if missing:
                jobs.append((y, f"{d.timetuple().tm_yday:03d}", m, missing))

    def listing(job):                        # month folder -> tile files (cheap JSON)
        y, doy, m, names = job
        return m, names, _get_json(f"{BASE}/{y}/{doy}.json", s) or []

    tile_jobs = []                           # one job per (month, tile): spreads the slow reads evenly
    with ThreadPoolExecutor(max_workers=8) as ex:
        for m, names, files in ex.map(listing, jobs):
            by_tile = {}
            for n in names:
                hh, vv = tile_of(*mines[n])
                by_tile.setdefault(f".h{hh:02d}v{vv:02d}.", {})[n] = mines[n]
            for tk, pts in by_tile.items():
                f = next((x for x in files if tk in x["name"]), None)
                if f:
                    tile_jobs.append((m, tk, f["downloadsLink"], pts))
                elif files:                  # month listed but no such tile: don't retry forever
                    data.setdefault(m, {}).update({n: None for n in pts})

    done = 0                                 # processes, not threads: h5py serialises on a global lock
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for fut in as_completed([ex.submit(_tile_job, j) for j in tile_jobs]):
            m, out = fut.result()
            data.setdefault(m, {}).update(out)
            done += 1
            if done % 20 == 0:
                cache_p.write_text(json.dumps(data, sort_keys=True))
                print(f"  {done}/{len(tile_jobs)} tiles", flush=True)
    cache_p.write_text(json.dumps(data, sort_keys=True))
    return len(jobs)


# ---------------------------------------------------------------- activity + flags

def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def summary() -> dict:
    """Per mine: monthly light, % of its same-season normal, status; plus event checks."""
    _seed()
    p = DIR / "nightlights.json"
    data = json.loads(p.read_text()) if p.exists() else {}
    months = sorted(data)
    sites = []
    for m in mine_list():
        raw = [(data.get(mo, {}).get(m["name"]) or {}).get("sum") for mo in months]
        # Normal = the same season in the previous 3 years (that month +-1), so snow and
        # summer twilight at high latitudes don't look like slowdowns
        pct = []
        for i in range(len(months)):
            ref = [raw[j] for k in (12, 24, 36) for j in (i - k - 1, i - k, i - k + 1)
                   if 0 <= j < len(raw) and raw[j] is not None]
            base = float(np.median(ref)) if len(ref) >= 3 else None
            pct.append(None if (raw[i] is None or not base) else round(raw[i] / base * 100, 1))
        pct3 = [None] * len(pct)
        for i in range(len(pct)):
            w = [v for v in pct[max(0, i - 2): i + 1] if v is not None]
            pct3[i] = round(sum(w) / len(w), 1) if w else None
        vals = [v for v in raw if v is not None]
        visible = bool(vals) and float(np.median(vals)) >= 150
        cur = next((v for v in reversed(pct3) if v is not None), None)
        last_m = next((months[i] for i in range(len(months) - 1, -1, -1) if raw[i] is not None), None)
        if not visible:
            st, why = "unmeasurable", "Too little light here to judge (dark site, or location needs checking)."
        elif cur is None:
            st, why = "unknown", "No recent cloud-free month."
        elif cur < 55:
            st, why = "possible_stop", f"Night light at {cur:.0f}% of its normal over the last 3 months."
        elif cur < 80:
            st, why = "lower", f"Night light at {cur:.0f}% of its normal over the last 3 months."
        else:
            st, why = "normal", f"Night light at {cur:.0f}% of its normal."
        # level vs the site's whole 2019+ history: catches a long stoppage that the
        # same-season normal has already absorbed (and a restart still short of full)
        long_run = None
        if visible and last_m:
            i = months.index(last_m)
            recent = _mean(raw[max(0, i - 2): i + 1])
            long_run = round(recent / float(np.median(vals)) * 100) if recent else None
            if long_run is not None and long_run < 75 and st in ("normal", "lower"):
                why += f" Still only {long_run}% of its 2019-{months[-1][:4]} typical level."
        # also compare with the same months a year earlier (slow declines)
        yoy = None
        if last_m and len(months) > 15:
            i = months.index(last_m)
            a, b = _mean(raw[i - 2: i + 1]), _mean(raw[i - 14: i - 11])
            yoy = None if not (a and b) else round((a / b - 1) * 100, 1)
        sites.append({**m, "raw": raw, "pct": pct, "pct_3m": pct3, "status": st, "why": why,
                      "visible": visible, "last_month": last_m, "yoy_pct": yoy,
                      "long_run_pct": long_run})
    by = {s["name"]: s for s in sites}
    checks = []
    for e in EVENTS:
        s = by.get(e["mine"])
        if not s:
            continue
        b = _mean([s["raw"][i] for i, mo in enumerate(months) if e["before"][0] <= mo <= e["before"][1]])
        a = _mean([s["raw"][i] for i, mo in enumerate(months) if e["after"][0] <= mo <= e["after"][1]])
        ch = None if not (a and b) else round((a / b - 1) * 100, 1)
        checks.append({**e, "before": round(b) if b else None, "after": round(a) if a else None, "change_pct": ch,
                       "passed": None if ch is None else ch <= -20})
    out = {"months": months, "sites": sites, "checks": checks, "updated": date.today().isoformat(),
           "source": "NASA Black Marble VNP46A3 (VIIRS night lights), monthly"}
    (DIR / "summary.json").write_text(json.dumps(out))
    return out


def for_ticker(ticker: str) -> list[dict]:
    p = DIR / "summary.json"
    if not p.exists():
        return []
    S = json.loads(p.read_text())
    return [{**s, "months": S["months"]} for s in S["sites"] if ticker in s["tickers"]]


if __name__ == "__main__":
    n = build()
    print(f"fetched {n} months")
    summary()
