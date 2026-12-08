"""Registry of automated jobs and official-value fetchers."""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import settings
from app.ingestion import central_banks, fmp_bars, forexfactory, fred, markets, official, yields
from app.ingestion.base import run_source
from app.services import cot, equities, intermarket_data, overlays, news, pressers, retail, risk_sentiment, seasonality

JOBS = {
    "fred": fred.run_fred,
    "fed_rss": central_banks.runner(central_banks.FEEDS[0]),
    "ecb_rss": central_banks.runner(central_banks.FEEDS[1]),
    "boe_rss": central_banks.runner(central_banks.FEEDS[2]),
    "twelvedata": markets.run_prices,
    "finnhub": markets.run_finnhub,
    "fmp": markets.run_fmp,
    "fmp_bars": fmp_bars.run_fmp_bars,
    "forexfactory": forexfactory.run_forexfactory,
    "eurostat": official.runner("eurostat"),
    "ons": official.runner("ons"),
    "statcan": official.runner("statcan"),
    "abs": official.runner("abs"),
    "statssa": official.runner("statssa"),
    "sarb": official.runner("sarb"),
    "nbs": official.runner("nbs"),
    "risk": risk_sentiment.run_risk,
    "cftc": cot.run_cftc,
    "seasonality": seasonality.run_seasonality,
    "myfxbook": retail.run_myfxbook,
    "news": news.run_news,
    "intermarket": intermarket_data.run_intermarket,
    "overlays": overlays.run_overlays,
    "pressers": pressers.run_pressers,
    "equities": equities.run_equities,
    "yields": yields.run_yields,
}


def run(db: Session, key: str) -> dict:
    return run_source(db, key, JOBS[key])


def run_all(db: Session) -> list[dict]:
    return [run(db, k) for k in JOBS]


def official_fetchers() -> dict:
    """source key -> fetch(indicator, period). Used by background verification."""
    out = {}
    if settings.fred_api_key:
        out["fred"] = fred.official_value
        out["bls"] = fred.official_value
        out["bea"] = fred.official_value
    for key in official.AGENCIES:
        out[key] = official.official_value
    return out
