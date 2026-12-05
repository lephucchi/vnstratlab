"""Export the Lab selector's three horizon decisions from a prepared engine store."""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd

from vnstratlab.config.loader import load_config
from vnstratlab.config.models import Membership
from vnstratlab.data.pipeline import VN_TZ
from vnstratlab.data.protocol import universe_tickers
from vnstratlab.data.store import MarketStore, kind_of_source
from vnstratlab.engine import ENGINE_VERSION
from vnstratlab.lab.selector import run_selection
from vnstratlab.lab.store import LabStore
from vnstratlab.lab.walkforward import current_feature_version
from vnstratlab.paths import get_paths
from vnstratlab.strategies.base import HORIZONS

if TYPE_CHECKING:
    from vnstratlab.config.models import AppConfig
    from vnstratlab.paths import AppPaths


def watchlist(cfg: AppConfig, tickers: tuple[str, ...]) -> AppConfig:
    project = cfg.project.model_copy(update={"universe": "watchlist"})
    membership = Membership(
        effective_from=project.backfill_start,
        effective_to=None,
        tickers=tickers,
        source_url=None,
    )
    universe = cfg.universe.model_copy(
        update={
            "universe": "watchlist",
            "sector": "watchlist",
            "membership": (membership,),
            "known_exits": (),
        }
    )
    return cfg.model_copy(update={"project": project, "universe": universe})


def build_engine_report(cfg: AppConfig, paths: AppPaths, source: str, asof: date) -> dict[str, Any]:
    if not paths.lab_db.is_file():
        raise ValueError("Run registered executable backtests before exporting decisions.")
    feature_version = current_feature_version(paths, source)
    if feature_version is None:
        raise ValueError("The prepared market store has no features.")
    tickers = sorted(universe_tickers(cfg))
    kind = kind_of_source(source)
    with MarketStore(paths.market_db_for(kind), kind, read_only=True) as market:
        features = market.connection.execute(
            "SELECT DISTINCT ticker FROM features_daily"
        ).fetchall()
        if {row[0] for row in features} != set(tickers):
            raise ValueError("The configured universe differs from the prepared feature store.")
        coverage = market.connection.execute(
            "SELECT ticker, min(date), max(date) FROM prices_exec "
            "WHERE source = ? AND ticker IN "
            "(SELECT unnest(?::VARCHAR[])) AND date <= ? GROUP BY ticker ORDER BY ticker",
            [source, tickers, asof],
        ).fetchall()
    if len(coverage) != len(tickers):
        raise ValueError("Execution prices are missing for the requested universe.")
    with LabStore(paths.lab_db, read_only=True) as store:
        registered = {
            rec.trial_id: rec
            for rec in store.list()
            if rec.engine_version == ENGINE_VERSION
            and rec.feature_version == feature_version
            and rec.registered_at.astimezone(VN_TZ).date() <= asof
        }
        periods = store.oos_returns(source=source, mode="executable")
        periods = periods[
            periods["trial_id"].isin(registered)
            & pd.to_datetime(periods["period_end"]).le(pd.Timestamp(asof))
        ]
    if periods.empty:
        raise ValueError("No executable periods matched the versions and cutoff.")

    rows = []
    for horizon in HORIZONS:
        decision = run_selection(cfg, paths, source, horizon, asof, dry_run=True)
        members = [
            {
                "trial_id": tid,
                "strategy_id": registered[tid].strategy_id,
                "weight": weight,
            }
            for tid, weight in sorted(
                decision.weights.items(), key=lambda pair: (-pair[1], pair[0])
            )
            if weight > 0
        ]
        sample = periods[periods["horizon"].eq(horizon)]
        rows.append(
            {
                "horizon": horizon,
                "status": decision.status,
                "reason": decision.reason,
                "spa_pvalue": decision.spa_pvalue,
                "benchmark_weight": decision.benchmark_weight,
                "gate1_count": len(decision.gate1_passed),
                "trial_count": sum(rec.horizon == horizon for rec in registered.values()),
                "forward_periods": int(
                    sample.loc[~sample["in_sample_by_design"], "period_end"].nunique()
                ),
                "strategies": members,
            }
        )
    return {
        "kind": "vnstratlab_engine_selection",
        "version": 1,
        "mode": "executable",
        "source": source,
        "asof": asof.isoformat(),
        "market_through": min(end for _, _, end in coverage).isoformat(),
        "tickers": tickers,
        "engine_version": ENGINE_VERSION,
        "feature_version": feature_version,
        "selections": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--config-home", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--asof", type=date.fromisoformat, required=True)
    parser.add_argument("--tickers", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cfg = load_config(args.config_home or args.home)
    if args.tickers:
        cfg = watchlist(cfg, tuple(dict.fromkeys(ticker.upper() for ticker in args.tickers)))
    report = build_engine_report(cfg, get_paths(args.home), args.source, args.asof)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
