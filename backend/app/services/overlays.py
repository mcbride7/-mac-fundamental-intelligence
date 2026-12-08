"""Overlays: any asset's price against a macro driver on one chart.

  PMIs (manufacturing, services) · interest-rate differentials (policy rates, 3-month interbank rates, 2-year
  bond yields) · commodity prices (oil, metals, iron ore, coal, dairy, dry-bulk freight) · consumer sentiment ·
  inflation · speculators' positioning (COT) · risk gauges.

Series keys (one string each, so the page can put them in its address):
  PX:<key>          a daily market series the Intermarket loader knows: EURUSD, AUDNZD, WTI, COPPER, VIX,
                    SPR:AU-US:2Y (2-year yield gap) ...
  IND:<code>        an indicator's released figures (PMIs, sentiment, CPI, policy rates), placed on the day each
                    figure came out, so nothing on the chart is known before it was published
  RATE:<CCY>        the central bank's policy rate, held flat between decisions
  OV:<name>         extra histories collected by the "overlays" job (iron ore, coal, milk, freight, 3-month rates)
  COT:<code>        speculators' net position, % of open interest (weekly CFTC report)
  SUB:<a>|<b>       a minus b (a differential: AUD rate minus USD rate)
  DIV:<a>|<b>       a divided by b (a ratio: oil / milk for CAD/NZD)

Statistics use month-end values: correlation of levels, correlation of monthly changes, which lead (0-6 months)
of the driver lines up best with the price, and where the price sits against the level the driver implies.
"""
from __future__ import annotations

import logging
import math
import statistics
import time as _time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.config import settings
from app.ingestion.base import SourceUnavailable
from app.models import EconomicRelease, Indicator, IndicatorObservation, Source
from app.services import data_access as da

log = logging.getLogger(__name__)
PREFIX = "OV:"

CCY_COUNTRY = {"USD": "US", "EUR": "EA", "GBP": "GB", "JPY": "JP", "CHF": "CH", "CAD": "CA", "AUD": "AU",
               "NZD": "NZ", "ZAR": "ZA", "MXN": "MX", "CNY": "CN"}
COUNTRY_NAME = {"US": "US", "EA": "Euro area", "GB": "UK", "JP": "Japan", "CH": "Switzerland", "CA": "Canada",
                "AU": "Australia", "NZ": "New Zealand", "ZA": "South Africa", "MX": "Mexico", "CN": "China"}
POLICY = {"USD": "US_FED_RATE", "EUR": "EA_ECB_RATE", "GBP": "GB_BOE_RATE", "JPY": "JP_BOJ_RATE",
          "ZAR": "ZA_SARB_RATE", "AUD": "AU_RBA_RATE", "CAD": "CA_BOC_RATE", "CHF": "CH_SNB_RATE",
          "NZD": "NZ_RBNZ_RATE", "MXN": "MX_BANXICO_RATE", "CNY": "CN_LPR_1Y"}
# bond-yield country codes the yields job stores (2-year), for the market-priced rate gap
YIELD_CC = {"USD": "US", "EUR": "DE", "GBP": "GB", "JPY": "JP", "CHF": "CH", "CAD": "CA", "AUD": "AU"}

# extra histories: key -> (name, unit, source, series)
EXTRA: dict[str, tuple[str, str, str, str]] = {
    "IRONORE": ("Iron ore (monthly, IMF)", "USD/t", "fred", "PIORECRUSDM"),
    "COAL": ("Coal, Australian (monthly, IMF)", "USD/t", "fred", "PCOALAUUSDM"),
    "ALUMINIUM": ("Aluminium (monthly, IMF)", "USD/t", "fred", "PALUMUSDM"),
    "BDRY": ("Dry-bulk freight (BDRY fund, tracks Baltic Dry futures)", "USD", "fmp", "BDRY"),
    "MILK": ("Milk, Class III futures (dairy)", "USD/cwt", "fmp", "DCUSD"),
    "PLATINUM": ("Platinum", "USD/oz", "fmp", "PLUSD"),
    **{f"IR3M_{c}": (f"{COUNTRY_NAME[c if c != 'EZ' else 'EA']} 3-month interbank rate (OECD)", "%", "fred",
                     f"IR3TIB01{c}M156N")
       for c in ("US", "EZ", "GB", "JP", "CH", "CA", "AU", "NZ", "ZA", "MX")},
}
# OECD surveys with decades of history (they come out a few weeks after the PMIs): manufacturing business
# confidence and consumer confidence, % balance. The PMIs themselves only go back as far as FMP's calendar
# allows on the Starter plan (about 12 months).
OECD_CC = {"USD": "US", "EUR": "EZ", "GBP": "GB", "JPY": "JP", "CHF": "CH", "CAD": "CA", "AUD": "AU",
           "NZD": "NZ", "ZAR": "ZA", "MXN": "MX", "CNY": "CN"}
for _ccy, _cc in OECD_CC.items():
    _n = COUNTRY_NAME["EA" if _cc == "EZ" else _cc]
    EXTRA[f"BIZ_{_ccy}"] = (f"{_n} manufacturing confidence (OECD survey, long history)", "% balance", "fred",
                            f"BSCICP02{_cc}M460S")
    EXTRA[f"CONS_{_ccy}"] = (f"{_n} consumer confidence (OECD survey, long history)", "% balance", "fred",
                             "USACSCICP02STSAM" if _cc == "US" else f"CSCICP02{_cc}M460S")
IR3M_CC = {"USD": "US", "EUR": "EZ", "GBP": "GB", "JPY": "JP", "CHF": "CH", "CAD": "CA", "AUD": "AU",
           "NZD": "NZ", "ZAR": "ZA", "MXN": "MX"}

COMMODITIES = [("PX:WTI", "WTI crude oil"), ("PX:BRENT", "Brent crude oil"), ("PX:NATGAS", "Natural gas"),
               ("PX:XAUUSD", "Gold"), ("PX:XAGUSD", "Silver"), ("OV:PLATINUM", "Platinum"),
               ("PX:COPPER", "Copper"), ("OV:IRONORE", "Iron ore"), ("OV:COAL", "Coal (Australian)"),
               ("OV:ALUMINIUM", "Aluminium"), ("OV:BDRY", "Dry-bulk freight (Baltic Dry proxy)"),
               ("OV:MILK", "Milk / dairy"), ("PX:CORN", "Corn"), ("PX:WHEAT", "Wheat"), ("PX:SOYBEANS", "Soybeans")]
RISK = [("PX:VIX", "VIX (fear gauge)"), ("PX:SPX", "S&P 500"), ("PX:USD", "US dollar index"),
        ("PX:US10Y", "US 10-year yield"), ("PX:US2Y", "US 2-year yield"), ("PX:REAL10Y", "US 10-year real yield"),
        ("PX:HY", "US high-yield credit spread"), ("PX:LIQ", "US net liquidity (Fed)"), ("PX:CHINA", "China stocks (CSI 300)")]
# which commodities each currency lives off (for the presets)
CCY_COMMODITIES = {
    "AUD": ["OV:IRONORE", "PX:COPPER", "OV:COAL", "PX:XAUUSD", "OV:BDRY"],
    "NZD": ["OV:MILK", "OV:BDRY"],
    "CAD": ["PX:WTI", "PX:NATGAS"],
    "MXN": ["PX:WTI"],
    "ZAR": ["PX:XAUUSD", "OV:PLATINUM", "OV:IRONORE", "OV:COAL"],
    "CHF": ["PX:XAUUSD"],
    "JPY": ["PX:WTI"],  # Japan imports its energy: dearer oil weakens the yen
    "USD": ["PX:WTI"],
}
COT_CCY = {"EUR": "099741", "JPY": "097741", "GBP": "096742", "AUD": "232741", "CAD": "090741", "CHF": "092741",
           "ZAR": "122741", "USD": "098662"}
COT_ASSET = {"XAUUSD": "088691", "XAGUSD": "084691", "COPPER": "085692", "WTI": "067651", "NATGAS": "023651",
             "SPX": "13874A", "NASDAQ": "209742", "NASDAQ100": "209742", "BTC": "133741", "CORN": "002602",
             "SOYBEANS": "005602", "USD": "098662"}
# where a non-currency asset's macro drivers come from
ASSET_HOME = {"SPX": "USD", "NASDAQ": "USD", "DJIA": "USD", "NASDAQ100": "USD", "RUSSELL2000": "USD",
              "DAX": "EUR", "EUROSTOXX50": "EUR", "NIKKEI": "JPY", "ASHR": "CNY", "CHINA": "CNY"}
FX = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD", "ZAR", "MXN"]


# ---------------------------------------------------------------- collecting

def _store(db: Session, key: str, obs: list[tuple[date, float]]) -> int:
    series = PREFIX + key
    have = {d for (d,) in db.execute(select(IndicatorObservation.obs_date).where(IndicatorObservation.series == series))}
    new = [{"series": series, "obs_date": d, "value": v} for d, v in obs if d not in have and v is not None]
    for i in range(0, len(new), 2000):
        db.execute(insert(IndicatorObservation), new[i:i + 2000])
    db.commit()
    return len(new)


def _fmp_daily(symbol: str, start: date) -> list[tuple[date, float]]:
    from app.ingestion.fmp_bars import _get

    rows = _get("historical-price-eod/light", {"symbol": symbol, "from": start.isoformat()})
    out = []
    for r in rows:
        try:
            out.append((date.fromisoformat(str(r["date"])[:10]), float(r.get("price", r.get("close")))))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out)


BACKFILL_YEARS = 5
# FMP's Starter plan refuses calendar dates more than about a year back ("requires a higher plan")
CALENDAR_HISTORY_DAYS = 360


def backfill_calendar(db: Session, src: Source, years: int = BACKFILL_YEARS) -> tuple[int, list[str]]:
    """Past releases (PMIs, sentiment, rate decisions...) from FMP's calendar, 60 days per request, so the charts
    have years of history and not only what the site collected since it started. Done once, then only the gap
    since the last back-fill (the normal FMP run keeps the latest weeks)."""
    from app.ingestion.markets import FMP_LOOKBACK_DAYS, fmp_window

    if not settings.fmp_api_key:
        return 0, ["calendar history: no FMP_API_KEY"]
    cfg = dict(src.config or {})
    stop = date.today() - timedelta(days=FMP_LOOKBACK_DAYS)
    first = date.today() - timedelta(days=min(365 * years, CALENDAR_HISTORY_DAYS))
    done_from, done_to = cfg.get("calendar_from"), cfg.get("calendar_to")
    windows: list[tuple[date, date]] = []
    if not done_from or date.fromisoformat(done_from) > first + timedelta(days=5):
        a = first
        end = date.fromisoformat(done_from) if done_from else stop
        while a < end:
            windows.append((a, min(a + timedelta(days=59), end)))
            a += timedelta(days=60)
    if done_to and date.fromisoformat(done_to) < stop:
        windows.append((date.fromisoformat(done_to), stop))
    n, failed = 0, []
    for a, b in windows:
        try:
            r = fmp_window(db, src, a, b, history=True)
            n += r[0] if isinstance(r, tuple) else r
        except Exception as exc:  # noqa: BLE001  one window failing must not stop the rest
            db.rollback()
            failed.append(f"calendar {a}..{b}: {str(exc).splitlines()[0][:100]}")
    if not failed or len(failed) < len(windows):
        cfg["calendar_from"] = min(first, date.fromisoformat(done_from)).isoformat() if done_from else first.isoformat()
        cfg["calendar_to"] = stop.isoformat()
        src.config = cfg  # a new dict, so the change is saved
        db.commit()
    return n, failed


def run_overlays(db: Session, src: Source):
    from app.ingestion.fred import fetch_observations

    n, failed = 0, []
    start = date.today() - timedelta(days=365 * 12)
    for key, (_, _, source, series) in EXTRA.items():
        try:
            if source == "fred":
                obs = fetch_observations(series, start.isoformat())
            elif settings.fmp_api_key:
                obs = _fmp_daily(series, start)
            else:
                failed.append(f"{key}: no FMP_API_KEY")
                continue
            n += _store(db, key, obs)
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            failed.append(f"{key}: {str(exc).splitlines()[0][:100]}")
        _time.sleep(0.2)
    m, cal_failed = backfill_calendar(db, src)
    n += m
    failed += cal_failed
    _CACHE.clear()
    if failed and n == 0 and len(failed) >= len(EXTRA):
        raise SourceUnavailable("; ".join(failed[:3]))
    return (n, f"{len(failed)} part(s) failed: " + "; ".join(failed[:3])) if failed else n


# ---------------------------------------------------------------- building series

_CACHE: dict[str, tuple[float, object]] = {}


def _available(rel: EconomicRelease) -> date | None:
    """The day a figure became known: its release time, or for older rows without one, a typical lag."""
    if rel.released_at:
        return rel.released_at.date()
    p = rel.reference_period or ""
    try:
        if len(p) == 10:
            return date.fromisoformat(p)
        if "Q" in p:
            y, q = int(p[:4]), int(p[-1])
            return date(y + (q == 4), (q * 3) % 12 + 1, 28)
        y, m = int(p[:4]), int(p[5:7])
        return date(y + (m == 12), m % 12 + 1, 5)
    except (ValueError, IndexError):
        return None


def _indicator(db: Session, code: str) -> tuple[Indicator | None, dict[date, float]]:
    ind = da.indicator_by_code(db, code)
    if ind is None:
        return None, {}
    out: dict[date, float] = {}
    for r in da.current_series(db, ind.id, 1000):
        d = _available(r)
        if d:
            out[d] = r.actual
    return ind, out


def _step_daily(points: dict[date, float], until: date | None = None) -> dict[date, float]:
    """A rate that holds until the next decision: one value per day (weekdays)."""
    if not points:
        return {}
    days = sorted(points)
    until = until or date.today()
    out, d, i, cur = {}, days[0], 0, points[days[0]]
    while d <= until:
        while i < len(days) and days[i] <= d:
            cur = points[days[i]]
            i += 1
        if d.weekday() < 5:
            out[d] = cur
        d += timedelta(days=1)
    return out


def _cot(db: Session, code: str) -> dict[date, float]:
    from app.models import CotWeek

    return {w.report_date: round(100 * (w.ncl - w.ncs) / w.oi, 2)
            for w in db.scalars(select(CotWeek).where(CotWeek.code == code)) if w.oi}


def _monthly(s: dict[date, float]) -> dict[tuple[int, int], float]:
    out: dict[tuple[int, int], float] = {}
    for d in sorted(s):
        out[(d.year, d.month)] = s[d]
    return out


def _combine(a: dict[date, float], b: dict[date, float], op) -> dict[date, float]:
    if not a or not b:
        return {}
    common = a.keys() & b.keys()
    if len(common) >= 0.5 * min(len(a), len(b)) and len(common) > 20:
        return {d: v for d in sorted(common) if (v := op(a[d], b[d])) is not None}
    # different calendars (a monthly PMI and another country's): carry each one's last value forward
    out, days = {}, sorted(a.keys() | b.keys())
    la = lb = None
    ia, ib = sorted(a), sorted(b)
    pa = pb = 0
    for d in days:
        while pa < len(ia) and ia[pa] <= d:
            la = a[ia[pa]]
            pa += 1
        while pb < len(ib) and ib[pb] <= d:
            lb = b[ib[pb]]
            pb += 1
        if la is not None and lb is not None and (v := op(la, lb)) is not None:
            out[d] = v
    return out


class Builder:
    def __init__(self, db: Session):
        from app.services.intermarket import Loader

        self.db, self.ld, self.meta = db, Loader(db), {}

    def get(self, key: str) -> dict[date, float]:
        kind, _, rest = key.partition(":")
        name, unit = key, ""
        if kind == "PX":
            from app.services.intermarket import NAMES

            s = self.ld.get(rest)
            name = NAMES.get(rest) or _pair_name(rest)
            if rest.startswith("SPR:"):
                _, pair, tenor = rest.split(":")
                a, b = pair.split("-")
                name, unit = f"{tenor} yield gap {a}–{b}", "pp"
        elif kind == "IND":
            ind, s = _indicator(self.db, rest)
            name, unit = (ind.name, ind.unit) if ind else (rest, "")
        elif kind == "RATE":
            ind, pts = _indicator(self.db, POLICY.get(rest, ""))
            s = _step_daily(pts)
            name, unit = (f"{rest} policy rate" + (f" ({ind.name})" if ind else "")), "%"
        elif kind == "OV":
            s = {d: v for d, v in self.db.execute(select(IndicatorObservation.obs_date, IndicatorObservation.value)
                                                  .where(IndicatorObservation.series == PREFIX + rest))}
            if rest.startswith("IR3M_"):
                s = _step_daily(s)
            name, unit = EXTRA.get(rest, (rest, ""))[:2]
        elif kind == "COT":
            from app.services.cot import MARKETS

            s = _cot(self.db, rest)
            name, unit = f"Speculators' net position: {MARKETS.get(rest, (rest,))[0]}", "% of OI"
        elif kind in ("SUB", "DIV"):
            a, _, b = rest.partition("|")
            sa, sb = self.get(a), self.get(b)
            ma, mb = self.meta.get(a, {}), self.meta.get(b, {})
            if kind == "SUB":
                s = _combine(sa, sb, lambda x, y: round(x - y, 4))
                name, unit = f"{ma.get('name', a)} minus {mb.get('name', b)}", ma.get("unit", "")
            else:
                s = _combine(sa, sb, lambda x, y: round(x / y, 6) if y else None)
                name, unit = f"{ma.get('name', a)} ÷ {mb.get('name', b)}", "ratio"
        else:
            raise LookupError(f"Unknown series {key}")
        self.meta[key] = {"name": name, "unit": unit}
        return s


def _pair_name(k: str) -> str:
    return f"{k[:3]}/{k[3:]}" if len(k) == 6 and k[:3] in FX + ["XAU", "XAG"] else k


# ---------------------------------------------------------------- statistics

def _corr(x: list[float], y: list[float]) -> float | None:
    if len(x) < 8:
        return None
    try:
        return round(statistics.correlation(x, y), 2)
    except statistics.StatisticsError:
        return None


def _pct(a: float, b: float) -> float | None:
    return (b / a - 1) * 100 if a else None


def stats(price: dict[date, float], drv: dict[date, float], months: int, price_log: bool = True) -> dict:
    pm, dm = _monthly(price), _monthly(drv)
    keys = sorted(pm.keys() & dm.keys())[-months:]
    out: dict = {"months": len(keys)}
    if len(keys) < 8:
        return out | {"note": f"Only {len(keys)} month(s) where both lines have figures; statistics need 8. "
                              "FMP's plan gives about the last 12 months of past releases, so PMIs and sentiment "
                              "start there. For years of history use the OECD 'long history' surveys."}
    px, dv = [pm[k] for k in keys], [dm[k] for k in keys]
    out["corr_level"] = _corr(px, dv)
    out["corr_level_12m"] = _corr(px[-12:], dv[-12:]) if len(keys) >= 12 else None
    # monthly changes: % for prices, points for the driver
    allk = sorted(pm.keys() & dm.keys())
    idx = {k: i for i, k in enumerate(allk)}
    chg_p = {k: _pct(pm[allk[idx[k] - 1]], pm[k]) if price_log else pm[k] - pm[allk[idx[k] - 1]]
             for k in keys if idx[k] > 0}
    chg_d = {k: dm[k] - dm[allk[idx[k] - 1]] for k in allk if idx[k] > 0}
    ks = [k for k in keys if k in chg_p and chg_p[k] is not None and k in chg_d]
    out["corr_change"] = _corr([chg_p[k] for k in ks], [chg_d[k] for k in ks])
    # lead: the driver's change k months earlier against the price's change now
    best = None
    for lag in range(0, 7):
        pairs = []
        for k in ks:
            j = idx[k] - lag
            if j >= 1 and allk[j] in chg_d:
                pairs.append((chg_p[k], chg_d[allk[j]]))
        c = _corr([p for p, _ in pairs], [d for _, d in pairs])
        if c is not None and (best is None or abs(c) > abs(best[1]) + 0.03):
            best = (lag, c)
    if best:
        out["lead_months"], out["lead_corr"] = best
    # where the price "should" be given the driver (straight-line fit on levels over the window)
    try:
        slope, icpt = statistics.linear_regression(dv, px)
        resid = [p - (slope * d + icpt) for p, d in zip(px, dv)]
        sd = statistics.pstdev(resid)
        fair = slope * dv[-1] + icpt
        out["fair"] = round(fair, 5)
        out["gap_pct"] = round(_pct(fair, px[-1]), 2) if fair else None
        out["gap_z"] = round(resid[-1] / sd, 2) if sd else None
    except (statistics.StatisticsError, ZeroDivisionError):
        pass
    return out


def describe(asset: str, driver: str, st: dict) -> str:
    c, ch = st.get("corr_level"), st.get("corr_change")
    if c is None:
        return st.get("note", "")
    strength = lambda r: "strongly" if abs(r) >= 0.7 else "fairly closely" if abs(r) >= 0.4 else "loosely" if abs(r) >= 0.2 else "hardly"  # noqa: E731
    way = "with" if c >= 0 else "against"
    parts = [f"Over {st['months']} months {asset} has moved {strength(c)} {way} {driver} (r = {c:+.2f})."]
    if ch is not None:
        parts.append(f"Month-to-month changes: r = {ch:+.2f}" + (" — the link is mostly in the long trend, not month to month." if abs(ch) < 0.2 <= abs(c) else "."))
    if st.get("lead_months") and abs(st.get("lead_corr") or 0) >= 0.15:
        parts.append(f"Changes in the driver have led the price by about {st['lead_months']} month{'s' if st['lead_months'] > 1 else ''} (r = {st['lead_corr']:+.2f}).")
    r12 = st.get("corr_level_12m")
    if r12 is not None and abs(c) >= 0.3 and (r12 * c < 0 or abs(r12) < 0.2):
        parts.append(f"Careful: over the last 12 months the link has {'flipped' if r12 * c < 0 else 'faded'} (r = {r12:+.2f}).")
    z = st.get("gap_z")
    if z is not None and abs(c) >= 0.4:
        if abs(z) >= 1.5:
            parts.append(f"Price is {abs(st['gap_pct']):.1f}% {'above' if z > 0 else 'below'} the level this driver implies "
                         f"({z:+.1f} sd): out of line, watch for the gap to close.")
        else:
            parts.append(f"Price is in line with the driver ({z:+.1f} sd from its implied level).".replace("-0.0 sd", "0.0 sd"))
    return " ".join(parts)


# ---------------------------------------------------------------- views

def _legs(asset: str) -> tuple[str | None, str | None]:
    if len(asset) == 6 and asset[:3] in FX and asset[3:] in FX:
        return asset[:3], asset[3:]
    if asset in ("XAUUSD", "XAGUSD"):
        return None, "USD"
    if asset == "USD":
        return "USD", None
    home = ASSET_HOME.get(asset)
    return (home, None) if home else (None, "USD")


def catalog(db: Session) -> dict:
    from app.services.intermarket import NAMES
    from app.services.seasonality import ASSETS, GROUPS

    assets = [{"key": k, "name": v[0], "group": v[1]} for k, v in ASSETS.items() if v[1] not in ("Rates", "Volatility")]
    assets += [{"key": k, "name": n, "group": "Equities"} for k, n in (("DAX", "DAX (EWG fund)"),)]
    assets += [{"key": a + b, "name": f"{a}/{b}", "group": "Other crosses"}
               for a, b in (("AUD", "JPY"), ("AUD", "NZD"), ("AUD", "CAD"), ("NZD", "JPY"), ("CAD", "JPY"),
                            ("CHF", "JPY"), ("CAD", "NZD"), ("NZD", "CAD"), ("AUD", "CHF"), ("CAD", "CHF"), ("ZAR", "JPY"),
                            ("MXN", "JPY"), ("EUR", "ZAR"), ("GBP", "ZAR"))]
    inds = db.scalars(select(Indicator)).all()
    pmi = [i for i in inds if i.category == "business" and any(w in i.code for w in ("PMI", "ISM"))]
    sent = [i for i in inds if i.category == "consumers" and i.unit == "index"]
    infl = [i for i in inds if i.code.endswith("CPI_YOY")]
    opt = lambda key, name, country=None: {"key": key, "name": name, "country": country}  # noqa: E731
    groups = {
        "PMI": [opt(f"IND:{i.code}", i.name, i.country) for i in sorted(pmi, key=lambda i: (i.country, i.code))]
               + [opt(f"OV:BIZ_{c}", EXTRA[f"BIZ_{c}"][0], CCY_COUNTRY[c]) for c in OECD_CC],
        "Interest rates": (
            [opt(f"RATE:{c}", f"{c} policy rate", CCY_COUNTRY[c]) for c in POLICY]
            + [opt(f"OV:IR3M_{cc}", EXTRA[f'IR3M_{cc}'][0], c) for c, cc in IR3M_CC.items()]
            + [opt(f"PX:SPR:{YIELD_CC[c]}-US:2Y", f"2-year yield gap {YIELD_CC[c]}–US", c) for c in YIELD_CC if c != "USD"]),
        "Commodities": [opt(k, n) for k, n in COMMODITIES],
        "Consumer sentiment": [opt(f"IND:{i.code}", i.name, i.country) for i in sorted(sent, key=lambda i: i.country)]
                              + [opt(f"OV:CONS_{c}", EXTRA[f"CONS_{c}"][0], CCY_COUNTRY[c]) for c in OECD_CC],
        "Inflation": [opt(f"IND:{i.code}", i.name, i.country) for i in sorted(infl, key=lambda i: i.country)],
        "Positioning (COT)": [opt(f"COT:{c}", f"Speculators' net position: {n}") for c, (n, *_r) in __import__(
            "app.services.cot", fromlist=["MARKETS"]).MARKETS.items()],
        "Risk & liquidity": [opt(k, n) for k, n in RISK],
    }
    return {"assets": assets, "asset_groups": [g for g in GROUPS if g not in ("Rates", "Volatility")] + ["Other crosses"],
            "currencies": FX, "overlays": groups, "names": NAMES}


def presets(db: Session, asset: str) -> list[dict]:
    """Ready-made comparisons for an asset: what usually drives it."""
    base, quote = _legs(asset)
    codes = {i.code for i in db.scalars(select(Indicator))}
    pick = lambda ccy, *cands: next((f"IND:{c}" for c in cands if c in codes), None)  # noqa: E731

    def man(ccy):
        cc = CCY_COUNTRY.get(ccy, "")
        return pick(ccy, *( ["US_ISM_MANUF", "US_SPG_MANUF_PMI"] if ccy == "USD" else
                            ["CN_MANUF_PMI", "CN_CAIXIN_MANUF_PMI"] if ccy == "CNY" else
                            ["CA_MANUF_PMI", "CA_IVEY_PMI"] if ccy == "CAD" else [f"{cc}_MANUF_PMI"]))

    def svc(ccy):
        cc = CCY_COUNTRY.get(ccy, "")
        return pick(ccy, *(["US_ISM_SERVICES", "US_SPG_SERVICES_PMI"] if ccy == "USD" else
                           ["CN_SERVICES_PMI", "CN_CAIXIN_SERVICES_PMI"] if ccy == "CNY" else
                           ["EA_SERVICES_PMI", "EA_PMI_COMPOSITE"] if ccy == "EUR" else [f"{cc}_SERVICES_PMI"]))

    def conf(ccy):
        cc = CCY_COUNTRY.get(ccy, "")
        return pick(ccy, *(["US_UMICH", "US_CB_CONF"] if ccy == "USD" else [f"{cc}_CONSUMER_CONF"]))

    def cpi(ccy):
        return pick(ccy, f"{CCY_COUNTRY.get(ccy, '')}_CPI_YOY")

    out: list[dict] = []

    def add(group, label, keys, why=""):
        keys = [k for k in keys if k]
        if keys:
            out.append({"group": group, "label": label, "overlays": keys, "why": why})

    legs = [c for c in (base, quote) if c]
    if not legs:
        legs = ["USD"]
    for title, fn in (("Manufacturing PMI", man), ("Services PMI", svc)):
        add("PMI", title + " (" + " vs ".join(legs) + ")", [fn(c) for c in legs])
    if base and quote:
        for title, fn in (("Manufacturing PMI gap", man), ("Services PMI gap", svc)):
            a, b = fn(base), fn(quote)
            if a and b:
                add("PMI", f"{title} {base}–{quote}", [f"SUB:{a}|{b}"], "Positive = the base economy is growing faster")
    long = [c for c in legs if c in OECD_CC]
    add("PMI", "Manufacturing confidence, long history (" + " vs ".join(long) + ")", [f"OV:BIZ_{c}" for c in long],
        "OECD business surveys going back decades: use these for 5-10 year charts")
    if asset in ("COPPER", "WTI", "BRENT", "XAUUSD", "XAGUSD", "IRONORE", "AUDUSD", "NZDUSD") or base == "AUD":
        add("PMI", "China manufacturing PMI", [man("CNY")], "China is the biggest buyer of metals and energy")
    # rates
    if base and quote:
        add("Interest rates", f"Policy rate differential {base}–{quote}", [f"SUB:RATE:{base}|RATE:{quote}"],
            "Money flows to the higher-yielding currency")
        if base in YIELD_CC and quote in YIELD_CC:
            add("Interest rates", f"2-year yield gap {base}–{quote} (market-priced)",
                [f"PX:SPR:{YIELD_CC[base]}-{YIELD_CC[quote]}:2Y"], "Moves before the central bank does: it prices expected rates")
        if base in IR3M_CC and quote in IR3M_CC:
            add("Interest rates", f"3-month rate gap {base}–{quote} (long history)",
                [f"SUB:OV:IR3M_{IR3M_CC[base]}|OV:IR3M_{IR3M_CC[quote]}"])
    else:
        home = base or quote or "USD"
        add("Interest rates", f"{home} policy rate", [f"RATE:{home}"])
        if asset in ("XAUUSD", "XAGUSD", "BTC", "ETH", "NASDAQ", "NASDAQ100", "SPX"):
            add("Interest rates", "US 10-year real yield", ["PX:REAL10Y"], "Gold and growth stocks fall when real yields rise")
    # commodities
    for c in legs:
        links = CCY_COMMODITIES.get(c, []) if c != "USD" or not (base and quote) else []
        for k in links[:4]:
            n = dict(COMMODITIES).get(k, k)
            add("Commodities", f"{n} — {c}", [k])
    if base in CCY_COMMODITIES and quote in CCY_COMMODITIES and base != "USD" and quote != "USD":
        a, b = CCY_COMMODITIES[base][0], CCY_COMMODITIES[quote][0]
        if a != b:
            add("Commodities", f"{dict(COMMODITIES)[a]} ÷ {dict(COMMODITIES)[b]}", [f"DIV:{a}|{b}"],
                "Relative terms of trade: what each country sells, against each other")
    # sentiment, inflation
    add("Consumer sentiment", "Consumer sentiment (" + " vs ".join(legs) + ")", [conf(c) for c in legs])
    add("Consumer sentiment", "Consumer confidence, long history (" + " vs ".join(long) + ")",
        [f"OV:CONS_{c}" for c in long], "OECD consumer surveys going back decades")
    if base and quote and conf(base) and conf(quote):
        add("Consumer sentiment", f"Sentiment gap {base}–{quote}", [f"SUB:{conf(base)}|{conf(quote)}"],
            "Different survey scales: read the direction, not the level")
    if base and quote and cpi(base) and cpi(quote):
        add("Inflation", f"Inflation gap {base}–{quote} (CPI y/y)", [f"SUB:{cpi(base)}|{cpi(quote)}"],
            "Higher inflation means higher rates ahead, unless the central bank is behind")
    # recommended extras
    cot = [f"COT:{COT_CCY[c]}" for c in legs if c in COT_CCY and c != "USD"] or (
        [f"COT:{COT_ASSET[asset]}"] if asset in COT_ASSET else [])
    add("Recommended", "Speculators' positioning (COT)", cot[:2], "Crowded positions reverse sharply")
    if base in ("AUD", "NZD", "CAD", "MXN", "ZAR") or asset in ("SPX", "NASDAQ", "BTC", "COPPER"):
        add("Recommended", "Risk appetite (VIX)", ["PX:VIX"], "Commodity and emerging currencies fall when fear rises")
    if asset in ("BTC", "ETH", "NASDAQ", "NASDAQ100", "SPX"):
        add("Recommended", "US net liquidity", ["PX:LIQ"])
    if asset in ("XAUUSD", "XAGUSD", "COPPER", "WTI"):
        add("Recommended", "US dollar index", ["PX:USD"])
    return out


def chart(db: Session, asset: str, overlays: list[str], years: int = 5) -> dict:
    ck = f"{asset}|{','.join(overlays)}|{years}"
    hit = _CACHE.get(ck)
    if hit and _time.time() - hit[0] < 600:
        return hit[1]  # type: ignore[return-value]
    b = Builder(db)
    price = b.get(f"PX:{asset}")
    if not price:
        raise LookupError(f"No price history for {_pair_name(asset)} yet. Run Seasonality on Data health.")
    since = date.today() - timedelta(days=365 * years)
    pname = b.meta[f"PX:{asset}"]["name"]
    pts = sorted((d, v) for d, v in price.items() if d >= since)
    # weekly closes keep the page light (5 years = 260 points)
    step = 1 if years <= 1 else 5
    pts = [p for i, p in enumerate(pts) if i % step == 0 or i == len(pts) - 1]
    out = {"asset": {"key": asset, "name": pname, "points": [[d.isoformat(), round(v, 6)] for d, v in pts]},
           "overlays": [], "years": years}
    for key in overlays[:4]:
        try:
            s = b.get(key)
        except (LookupError, ValueError) as exc:
            out["overlays"].append({"key": key, "name": key, "unit": "", "points": [], "error": str(exc)})
            continue
        meta = b.meta.get(key, {"name": key, "unit": ""})
        shown = sorted((d, v) for d, v in s.items() if d >= since)
        if len(shown) > 400:
            shown = [p for i, p in enumerate(shown) if i % 5 == 0 or i == len(shown) - 1]
        st = stats(price, s, years * 12)
        out["overlays"].append({"key": key, **meta, "points": [[d.isoformat(), round(v, 6)] for d, v in shown],
                                "first": min(s).isoformat() if s else None, "stats": st,
                                "read": describe(pname, meta["name"], st)})
    _CACHE[ck] = (_time.time(), out)
    return out
