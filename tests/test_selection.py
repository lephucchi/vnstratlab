"""Executable model selection and its persisted evidence (P1-T22)."""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vnstratlab.config.loader import load_config
from vnstratlab.lab.selector import run_selection, select
from vnstratlab.lab.store import LabStore
from vnstratlab.paths import get_paths


def sample() -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(52)
    index = pd.date_range("2020-01-03", periods=104, freq="W-FRI")
    bench = pd.Series(rng.normal(0.001, 0.012, len(index)), index=index)
    models = pd.DataFrame(
        {
            "edge": bench + rng.normal(0.04, 0.004, len(index)),
            "weak": bench + rng.normal(-0.004, 0.004, len(index)),
            "worse": bench + rng.normal(-0.02, 0.004, len(index)),
            "missing": np.nan,
        },
        index=index,
    )
    return models, bench


def test_gates_and_cap_select_the_dominant_model(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    models, bench = sample()
    cutoff = date(2021, 9, 3)
    got = select(models, bench, asof=cutoff, horizon="short", cfg=cfg)
    assert got.gate1_passed == ("edge",)
    assert got.weights == {"edge": cfg.lab.weights["short"].max_weight}
    assert got.benchmark_weight == pytest.approx(0.6)

    # Exercise the real MCS bootstrap with multiple gate-1 survivors.
    options = {
        "asof": cutoff,
        "horizon": "short",
        "cfg": cfg,
        "gate1_passed": ("edge", "weak", "worse"),
    }
    ensemble = select(models, bench, **options)
    assert ensemble.status == "selected"
    assert ensemble.mcs_members == ("edge",)
    assert ensemble.weights == got.weights
    assert ensemble.spa_pvalue is not None
    assert ensemble.spa_pvalue <= cfg.lab.gate2.spa_alpha
    assert ensemble == select(
        models.loc[: pd.Timestamp(cutoff)], bench.loc[: pd.Timestamp(cutoff)], **options
    )


def test_spa_falls_back_when_no_candidate_beats_benchmark(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    models, bench = sample()
    got = select(
        models,
        bench,
        asof=date(2021, 9, 3),
        horizon="short",
        cfg=cfg,
        gate1_passed=("weak", "worse"),
    )
    assert got.status == "hold_benchmark"
    assert got.weights == {}
    assert got.benchmark_weight == 1.0
    assert got.spa_pvalue is not None
    assert got.spa_pvalue > cfg.lab.gate2.spa_alpha


@pytest.mark.parametrize("include_weak", [True, False])
def test_mcs_caps_identical_dominant_trials_as_one_model(
    tmp_path: Path, include_weak: bool
) -> None:
    cfg = load_config(tmp_path)
    models, bench = sample()
    candidates = models[["edge", "weak"]] if include_weak else models[["edge"]]
    candidates = candidates.assign(copy=candidates["edge"])
    got = select(
        candidates,
        bench,
        asof=date(2021, 9, 3),
        horizon="short",
        cfg=cfg,
        gate1_passed=list(candidates),
    )
    assert got.status == "selected"
    assert set(got.gate1_passed) == set(candidates)
    assert got.mcs_members == ("copy",)
    assert got.weights == {"copy": cfg.lab.weights["short"].max_weight}
    assert got.benchmark_weight == pytest.approx(0.6)


def test_mcs_keeps_the_higher_return_when_profiles_have_a_constant_gap(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    models, bench = sample()
    candidates = models[["edge", "weak"]].assign(stronger=models["edge"] + 0.01)
    got = select(
        candidates,
        bench,
        asof=date(2021, 9, 3),
        horizon="short",
        cfg=cfg,
        gate1_passed=list(candidates),
    )
    assert got.status == "selected"
    assert got.mcs_members == ("stronger",)


def test_fallback_evidence_is_appended_and_dry_run_does_not_write(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    paths = get_paths(tmp_path)
    cutoff = date(2021, 9, 3)
    dry = run_selection(cfg, paths, "synthetic", "short", cutoff, dry_run=True)
    assert dry.status == "hold_benchmark"
    assert not paths.lab_db.exists()
    for _ in range(2):
        assert run_selection(cfg, paths, "synthetic", "short", cutoff, dry_run=False) == dry
    with LabStore(paths.lab_db, read_only=True) as store:
        rows = store._con.execute(
            "SELECT status, benchmark_weight, weights_json FROM selection_runs ORDER BY created_at"
        ).fetchall()
    assert rows == [("hold_benchmark", 1.0, "{}")] * 2
