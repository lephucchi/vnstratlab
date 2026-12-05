"""Point-in-time selector replay and executable synthetic reports (P1-T23)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from typer.testing import CliRunner

from vnstratlab import demo
from vnstratlab.cli import app
from vnstratlab.config.loader import load_config
from vnstratlab.lab import meta_backtest
from vnstratlab.lab.walkforward import run_backtest
from vnstratlab.paths import get_paths


def test_decision_schedule_uses_only_completed_periods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = load_config(tmp_path)
    dates = pd.date_range("2020-01-03", periods=4, freq="W-FRI")
    asof = dates[2].date()
    returns = pd.DataFrame(
        {"trial_a": [0.01, 0.04, 0.07, -0.70], "trial_b": [-0.03, 0.02, 0.01, 0.90]}, index=dates
    )
    benchmark = pd.Series([0.01, 0.02, 0.03, 0.95], index=dates)
    targets = {
        "trial_a": {asof: pd.Series({"ACB": 1.0})},
        "trial_b": {asof: pd.Series({"BID": 1.0})},
    }
    s17 = {asof: pd.Series({"ACB": 0.5, "BID": 0.5})}

    def select(known: pd.DataFrame, bench: pd.Series, **_: object) -> SimpleNamespace:
        assert known.index.max() == bench.index.max() == dates[2]
        assert known.iloc[-1].to_dict() == {"trial_a": 0.07, "trial_b": 0.01}
        return SimpleNamespace(weights={"trial_b": 0.4}, benchmark_weight=0.6)

    monkeypatch.setattr(meta_backtest, "select", select)
    decisions = meta_backtest.decision_schedule(
        cfg, "short", [asof], returns, returns, benchmark, targets, s17
    )
    assert decisions.targets["gated"][asof].to_dict() == pytest.approx({"ACB": 0.3, "BID": 0.7})
    assert decisions.targets["equal_weight_strategies"][asof].to_dict() == {"ACB": 0.5, "BID": 0.5}
    assert decisions.targets["last_winner"][asof].to_dict() == {"ACB": 1.0}
    assert decisions.targets["s17"][asof].to_dict() == s17[asof].to_dict()


def test_switching_evidence_uses_paired_one_sided_blocks() -> None:
    pvalue = meta_backtest.paired_block_pvalue
    effect = pd.Series([0.01, 0.02, 0.03, 0.02, 0.01, 0.02, 0.03, 0.02])
    assert pvalue(effect, block_size=4, reps=99, seed=12) == 0.01
    assert pvalue(-effect, block_size=4, reps=99, seed=12) == 1.0
    assert pvalue(effect.iloc[:-1], block_size=4, reps=99, seed=12) is None
    months = pd.date_range("2016-01-31", periods=27, freq="ME")
    assert meta_backtest._independent_annual_outcomes([dt.date() for dt in months]) == 2
    assert meta_backtest._independent_annual_outcomes([dt.date() for dt in months.delete(11)]) == 1


def test_synthetic_cli_replay_writes_three_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    home = tmp_path / "market"
    monkeypatch.setenv("APP_HOME", str(home))
    st = demo.new_state(home, date(2015, 1, 1), date(2017, 7, 31))
    demo.stage_ingest(st)
    demo.stage_rebuild(st)
    demo.stage_features(st)
    run_backtest(
        st.cfg,
        get_paths(home),
        source="synthetic",
        strategy_id="S17_equal_weight",
        modes=("executable",),
        register=True,
    )

    runner = CliRunner()
    for horizon in ("short", "medium", "long"):
        out = tmp_path / "reports"
        cutoff = ["--asof", "2017-05-01"] if horizon == "long" else []
        result = runner.invoke(
            app,
            [
                "meta-backtest",
                "--source",
                "synthetic",
                "--horizon",
                horizon,
                "--out",
                str(out),
                *cutoff,
            ],
        )
        assert result.exit_code == 0, (result.output, result.exception)
        report = (out / f"meta-backtest-{horizon}.md").read_text(encoding="utf-8")
        assert report == result.output
        assert "SYNTHETIC DATA" in report
        assert "| Gated selector |" in report
        assert "| Equal weight of strategies |" in report
        assert "| Last-window winner |" in report
        assert "| S17 equal-weight stocks |" in report
        assert "ADR-004 switching evidence" in report
        if horizon == "long":
            assert "1 complete non-overlapping 12-month outcomes" in report
            assert "to 2017-04-28 close" in report
