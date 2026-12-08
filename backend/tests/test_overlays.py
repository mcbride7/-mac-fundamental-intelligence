import math
import random
from datetime import date, datetime, time, timedelta, timezone


def _put(db, key, pts, prefix="SEAS:"):
    from app.models import IndicatorObservation

    for d, v in pts:
        db.add(IndicatorObservation(series=prefix + key, obs_date=d, value=v))


def _release(db, code, period, value, when):
    from app.models import EconomicRelease
    from app.services import data_access as da

    ind = da.indicator_by_code(db, code)
    db.add(EconomicRelease(indicator_id=ind.id, reference_period=period, actual=value,
                           released_at=datetime.combine(when, time(1), tzinfo=timezone.utc)))


def _months(n, end=None):
    end = end or date.today().replace(day=1)
    out = []
    y, m = end.year, end.month
    for _ in range(n):
        out.append(date(y, m, 1))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(out))


def test_pmi_leads_price_and_rate_differential(client, db):
    from app.services import overlays as ov

    random.seed(3)
    months = _months(48)
    pmi = [50 + 4 * math.sin(i / 5) + random.gauss(0, 0.3) for i in range(len(months))]
    # the PMI for month m comes out early in month m+1; AUD/USD follows the PMI two months later
    days = [months[0] + timedelta(days=i) for i in range((date.today() - months[0]).days)]
    price = {}
    for d in days:
        k = (d.year - months[0].year) * 12 + d.month - months[0].month
        src = pmi[max(0, k - 3)]
        price[d] = 0.70 + 0.01 * (src - 50) + random.gauss(0, 0.001)
    _put(db, "AUDUSD", sorted(price.items()))
    for i, m in enumerate(months[:-1]):
        nxt = months[i + 1]
        _release(db, "AU_MANUF_PMI", m.strftime("%Y-%m"), round(pmi[i], 1), nxt + timedelta(days=1))
    # rates: RBA 4.35 then a cut; Fed 5.50 then cuts
    _release(db, "AU_RBA_RATE", months[0].strftime("%Y-%m"), 4.35, months[0])
    _release(db, "AU_RBA_RATE", months[30].strftime("%Y-%m"), 4.10, months[30] + timedelta(days=3))
    _release(db, "US_FED_RATE", months[0].strftime("%Y-%m"), 5.50, months[0])
    _release(db, "US_FED_RATE", months[20].strftime("%Y-%m"), 4.50, months[20] + timedelta(days=10))
    db.commit()
    ov._CACHE.clear()

    r = client.get("/api/overlays/chart", params={
        "asset": "audusd", "overlays": "IND:AU_MANUF_PMI,SUB:RATE:AUD|RATE:USD", "years": 4}).json()
    assert r["asset"]["name"] == "AUD/USD" and len(r["asset"]["points"]) > 150
    pm, diff = r["overlays"]
    st = pm["stats"]
    assert st["corr_level"] > 0.6 and st["lead_months"] in (1, 2, 3) and st["lead_corr"] > 0.3
    assert "AUD/USD" in pm["read"] and "led the price" in pm["read"]
    vals = [v for _, v in diff["points"]]
    assert min(vals) == -1.15 and max(vals) == -0.15 and -0.4 in [round(v, 2) for v in vals]  # 4.10-4.50
    assert diff["unit"] == "%" and "minus" in diff["name"]


def test_presets_catalog_ratio_and_errors(client, db):
    from app.services import overlays as ov

    d0 = date.today() - timedelta(days=400)
    days = [d0 + timedelta(days=i) for i in range(400)]
    _put(db, "WTI", [(d, 70 + i * 0.01) for i, d in enumerate(days)])
    _put(db, "MILK", [(d, 17 + i * 0.001) for i, d in enumerate(days)], prefix="OV:")
    _put(db, "USDCAD", [(d, 1.35) for d in days])
    _put(db, "NZDUSD", [(d, 0.60) for d in days])
    db.commit()
    ov._CACHE.clear()

    cat = client.get("/api/overlays/catalog", params={"asset": "CADNZD"}).json()
    assert {"PMI", "Interest rates", "Commodities", "Consumer sentiment"} <= set(cat["overlays"])
    assert any(a["key"] == "CADNZD" for a in cat["assets"])
    labels = {p["label"]: p for p in cat["presets"]}
    assert any("Policy rate differential CAD–NZD" == l for l in labels)
    ratio = next(p for p in cat["presets"] if p["overlays"][0].startswith("DIV:"))
    assert ratio["overlays"] == ["DIV:PX:WTI|OV:MILK"]
    assert any(p["group"] == "Recommended" for p in cat["presets"])

    r = client.get("/api/overlays/chart", params={"asset": "CADNZD", "overlays": "DIV:PX:WTI|OV:MILK,BAD:X"}).json()
    assert r["asset"]["name"] == "CAD/NZD"
    oil_milk, bad = r["overlays"]
    assert oil_milk["unit"] == "ratio" and abs(oil_milk["points"][0][1] - 70 / 17) < 0.2
    assert bad["error"] and bad["points"] == []
    assert client.get("/api/overlays/chart", params={"asset": "EURZAR"}).status_code == 404

    # gold: real yield preset, metals use the US
    gold = {p["label"] for p in client.get("/api/overlays/catalog", params={"asset": "XAUUSD"}).json()["presets"]}
    assert "US 10-year real yield" in gold and "USD policy rate" in gold
    # long-history OECD surveys are offered next to the PMIs and sentiment
    aud = {p["label"]: p["overlays"] for p in client.get("/api/overlays/catalog", params={"asset": "AUDUSD"}).json()["presets"]}
    assert aud["Manufacturing confidence, long history (AUD vs USD)"] == ["OV:BIZ_AUD", "OV:BIZ_USD"]
    assert aud["Consumer confidence, long history (AUD vs USD)"] == ["OV:CONS_AUD", "OV:CONS_USD"]
    assert ov.EXTRA["CONS_USD"][3] == "USACSCICP02STSAM" and ov.EXTRA["BIZ_EUR"][3] == "BSCICP02EZM460S"
    # too little overlap: the note says why
    st = ov.stats({date(2026, m, 1): 1.0 + m for m in range(1, 13)}, {date(2026, m, 5): 50.0 for m in range(9, 13)}, 60)
    assert "Only 4 month(s)" in st["note"] and "12 months" in st["note"]


def test_calendar_backfill_runs_once_then_tops_up(db, monkeypatch):
    from sqlalchemy import select

    from app.ingestion import markets
    from app.models import Source
    from app.services import overlays as ov

    monkeypatch.setattr(ov.settings, "fmp_api_key", "k")
    calls = []
    monkeypatch.setattr(markets, "fmp_window", lambda db, src, a, b, history=False: calls.append((a, b, history)) or 2)
    src = db.scalar(select(Source).where(Source.key == "overlays"))
    n, failed = ov.backfill_calendar(db, src, years=5)  # the plan allows ~1 year: no 5-year requests
    assert not failed and n == 2 * len(calls) and all(h for *_, h in calls)
    assert calls[0][0] == date.today() - timedelta(days=ov.CALENDAR_HISTORY_DAYS) and len(calls) == 6
    assert src.config["calendar_to"] == (date.today() - timedelta(days=markets.FMP_LOOKBACK_DAYS)).isoformat()
    calls.clear()
    ov.backfill_calendar(db, src, years=5)
    assert calls == []  # nothing new to fetch
