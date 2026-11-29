"""The set of companies the app tracks, and what each one mines.

`mix` is an approximate share of revenue by commodity. It drives the
commodity-sensitivity estimate and is a starting point only: it should be
replaced by segment data extracted from filings (planned LLM extraction step).
"""

COMMODITIES = {
    "copper":    {"label": "Copper",    "yahoo": "HG=F",  "unit": "USD/lb", "curve_root": "HG", "curve_exch": "CMX", "fred": "PCOPPUSDM"},
    "gold":      {"label": "Gold",      "yahoo": "GC=F",  "unit": "USD/oz", "curve_root": "GC", "curve_exch": "CMX"},
    "silver":    {"label": "Silver",    "yahoo": "SI=F",  "unit": "USD/oz", "curve_root": "SI", "curve_exch": "CMX"},
    "platinum":  {"label": "Platinum",  "yahoo": "PL=F",  "unit": "USD/oz", "curve_root": "PL", "curve_exch": "NYM"},
    "palladium": {"label": "Palladium", "yahoo": "PA=F",  "unit": "USD/oz", "curve_root": "PA", "curve_exch": "NYM"},
    "aluminum":  {"label": "Aluminum",  "fred": "PALUMUSDM", "unit": "USD/t"},
    "zinc":      {"label": "Zinc",      "fred": "PZINCUSDM", "unit": "USD/t"},
    "nickel":    {"label": "Nickel",    "fred": "PNICKUSDM", "unit": "USD/t"},
    "iron_ore":  {"label": "Iron ore",  "fred": "PIORECRUSDM", "unit": "USD/t"},
}

# ticker, display name, home country, listing type, approximate revenue mix
COMPANIES = [
    # --- Copper-focused ---
    ("FCX",  "Freeport-McMoRan",        "US", {"copper": 0.75, "gold": 0.20}),
    ("SCCO", "Southern Copper",         "US", {"copper": 0.80, "silver": 0.05, "zinc": 0.05}),
    ("TECK", "Teck Resources",          "CA", {"copper": 0.75, "zinc": 0.25}),
    ("HBM",  "Hudbay Minerals",         "CA", {"copper": 0.60, "gold": 0.35, "zinc": 0.05}),
    ("ERO",  "Ero Copper",              "CA", {"copper": 0.80, "gold": 0.20}),
    ("TGB",  "Taseko Mines",            "CA", {"copper": 0.90, "gold": 0.05}),
    # --- Diversified majors ---
    ("RIO",  "Rio Tinto",               "AU/UK", {"iron_ore": 0.55, "aluminum": 0.25, "copper": 0.15}),
    ("VALE", "Vale",                    "BR", {"iron_ore": 0.75, "nickel": 0.10, "copper": 0.10}),
    # --- Gold majors & mid-tiers ---
    ("NEM",  "Newmont",                 "US", {"gold": 0.85, "copper": 0.08, "silver": 0.04}),
    ("B",    "Barrick Mining",          "CA", {"gold": 0.80, "copper": 0.20}),
    ("AEM",  "Agnico Eagle",            "CA", {"gold": 0.97}),
    ("KGC",  "Kinross Gold",            "CA", {"gold": 0.97}),
    ("AU",   "AngloGold Ashanti",       "UK/ZA", {"gold": 0.97}),
    ("GFI",  "Gold Fields",             "ZA", {"gold": 0.95}),
    ("EQX",  "Equinox Gold",            "CA", {"gold": 1.0}),
    ("SSRM", "SSR Mining",              "US", {"gold": 0.80, "silver": 0.15}),
    ("BTG",  "B2Gold",                  "CA", {"gold": 1.0}),
    ("CMCL", "Caledonia Mining",        "ZW", {"gold": 1.0}),
    ("DRD",  "DRDGOLD",                 "ZA", {"gold": 1.0}),
    # --- Silver ---
    ("PAAS", "Pan American Silver",     "CA", {"silver": 0.35, "gold": 0.60}),
    ("AG",   "First Majestic Silver",   "CA", {"silver": 0.55, "gold": 0.45}),
    ("HL",   "Hecla Mining",            "US", {"silver": 0.45, "gold": 0.35, "zinc": 0.10}),
    ("CDE",  "Coeur Mining",            "US", {"gold": 0.70, "silver": 0.30}),
    # --- PGMs ---
    ("SBSW", "Sibanye-Stillwater",      "ZA", {"palladium": 0.25, "platinum": 0.25, "gold": 0.25}),
    # --- Royalty & streaming ---
    ("WPM",  "Wheaton Precious Metals", "CA", {"gold": 0.55, "silver": 0.40}),
    ("FNV",  "Franco-Nevada",           "CA", {"gold": 0.75, "silver": 0.10}),
    ("RGLD", "Royal Gold",              "US", {"gold": 0.75, "silver": 0.10, "copper": 0.10}),
    ("TFPM", "Triple Flag Precious Metals", "CA", {"gold": 0.70, "silver": 0.20}),
    # --- Aluminum & critical minerals ---
    ("AA",   "Alcoa",                   "US", {"aluminum": 0.85}),
    ("CENX", "Century Aluminum",        "US", {"aluminum": 0.95}),
    ("MP",   "MP Materials",            "US", {}),
]


def company_list() -> list[dict]:
    return [
        {"ticker": t, "name": n, "country": c, "mix": m}
        for t, n, c, m in COMPANIES
    ]


def get_company(ticker: str) -> dict | None:
    for c in company_list():
        if c["ticker"] == ticker.upper():
            return c
    return None
