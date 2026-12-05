"""Build a private Lab snapshot using only the synthetic market and a temporary journal."""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from vnstratlab import demo
from vnstratlab.data.pipeline import VN_TZ, utc_now
from vnstratlab.lab.selector import Selection, run_selection
from vnstratlab.lab.store import LabStore
from vnstratlab.lab.walkforward import run_backtest
from vnstratlab.paths import get_paths
from vnstratlab.portfolio.paper import advance_paper, paper_status
from vnstratlab.strategies.base import HORIZONS

FIRST = date(2025, 1, 2)


def build(home: Path, through: date) -> dict[str, Any]:
    state = demo.new_state(home, FIRST, through)
    data = state.cfg.data
    synthetic = data.synthetic.model_copy(update={"start": date(2024, 1, 1)})
    cfg = state.cfg.model_copy(update={"data": data.model_copy(update={"synthetic": synthetic})})
    state.cfg = cfg
    paths = get_paths(home)
    demo.stage_ingest(state)
    demo.stage_rebuild(state)
    demo.stage_features(state)
    backtest = run_backtest(
        cfg,
        paths,
        source="synthetic",
        start=FIRST,
        end=through,
        modes=("executable",),
        register=True,
    )

    # A fixed benchmark policy defines the historical pilot portfolios. Today's lab
    # selections are reported separately and never applied to these earlier sessions.
    with LabStore(paths.lab_db) as lab:
        for horizon in HORIZONS:
            lab.append_selection(
                "synthetic",
                horizon,
                Selection(FIRST, reason="pilot benchmark policy"),
                now=datetime.combine(FIRST, time(16), tzinfo=VN_TZ),
            )
    advance_paper(cfg, paths, "synthetic", first=FIRST, through=through)
    selections = []
    for horizon in HORIZONS:
        result = run_selection(cfg, paths, "synthetic", horizon, through, dry_run=True)
        selections.append(
            {
                "horizon": horizon,
                "status": result.status,
                "benchmark_weight": result.benchmark_weight,
                "spa_pvalue": result.spa_pvalue,
            }
        )
    return {
        "source": "synthetic",
        "through": through.isoformat(),
        "trials": len(backtest.trials),
        "books": paper_status(paths, "synthetic"),
        "selections": selections,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--through", type=date.fromisoformat, default=utc_now().astimezone(VN_TZ).date()
    )
    args = parser.parse_args()
    with TemporaryDirectory(prefix="vnstratlab-private-lab-") as home:
        payload = build(Path(home), args.through)
    args.output.write_text(
        json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
