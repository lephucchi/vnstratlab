"""Point-in-time strategy selection (P1-T22), using executable period returns."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import numpy as np
import pandas as pd

from vnstratlab.lab.stats import historical_evidence, sharpe

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from vnstratlab.config.models import AppConfig, Horizon, WeightSettings
    from vnstratlab.paths import AppPaths

_ZERO_STD = 1e-12


@dataclass(frozen=True)
class Selection:
    asof: date
    status: Literal["selected", "hold_benchmark"] = "hold_benchmark"
    gate1_passed: tuple[str, ...] = ()
    spa_pvalue: float | None = None
    mcs_members: tuple[str, ...] = ()
    weights: dict[str, float] = field(default_factory=dict)
    benchmark_weight: float = 1.0
    reason: str | None = None


@dataclass(frozen=True)
class SelectionInputs:
    returns: pd.DataFrame
    turnover: pd.DataFrame
    benchmark: pd.Series
    benchmark_turnover: pd.Series
    historical: pd.DataFrame


def gate1_candidates(oos: pd.DataFrame, cfg: AppConfig, horizon: Horizon) -> tuple[str, ...]:
    """Return the passing trial ids from historical returns already limited to the cutoff."""
    gate = cfg.lab.gate1
    minimum = gate.min_periods[horizon]
    series = {str(tid): oos[tid].dropna() for tid in oos}
    evidence = historical_evidence(series, min_periods=minimum, seed=cfg.lab.seed)
    if not evidence.pbo <= gate.pbo_max:
        return ()
    return tuple(
        tid
        for tid, returns in series.items()
        if len(returns) >= minimum and evidence.dsr[tid] >= gate.dsr_min
    )


def _hedge(returns: pd.DataFrame, settings: WeightSettings) -> dict[str, float]:
    """Shrink the Sharpe softmax and redistribute excess until every member is capped."""
    ids = [str(column) for column in returns]
    scores = np.array([sharpe(returns[tid].to_numpy()) for tid in ids])
    scores = np.where(np.isfinite(scores), scores, 0.0)
    hedge = np.exp((settings.eta or 0.0) * (scores - scores.max()))
    raw = settings.lambda_ / len(ids) + (1.0 - settings.lambda_) * hedge / hedge.sum()
    cap = settings.max_weight
    if len(ids) * cap <= 1.0:
        return dict.fromkeys(ids, cap)

    free = np.ones(len(ids), dtype=bool)
    weights = np.zeros(len(ids))
    while free.any():
        active = raw[free]
        if not active.any():
            active = np.ones(len(active))
        proposed = active * ((1.0 - weights.sum()) / active.sum())
        capped = proposed > cap
        if not capped.any():
            weights[free] = proposed
            break
        at_cap = np.flatnonzero(free)[capped]
        weights[at_cap] = cap
        free[at_cap] = False
    return {tid: float(weight) for tid, weight in zip(ids, weights, strict=True)}


def _mcs_candidates(excess: pd.DataFrame) -> pd.DataFrame:
    """Collapse zero-variance pairwise differences before MCS studentizes the losses.

    A constant positive return advantage dominates deterministically. Identical profiles
    share a representative (lowest trial ID), so duplicates cannot multiply allocation caps.
    """
    retained: list[str] = []
    ranked = excess.mean().sort_values(ascending=False, kind="stable")
    for trial in ranked.index:
        tid = str(trial)
        if not any((excess[tid] - excess[other]).std() <= _ZERO_STD for other in retained):
            retained.append(tid)
    return excess[retained].sort_index(axis=1)


def select(
    oos: pd.DataFrame,
    benchmark: pd.Series,
    *,
    asof: date,
    horizon: Horizon,
    cfg: AppConfig,
    gate1_passed: Sequence[str] | None = None,
) -> Selection:
    """Select from executable, net returns indexed by period end, through ``asof`` inclusive.

    Keep an empty column for each registered trial without returns. Callers with separate
    historical evidence can supply the gate-1 pass list computed at the same cutoff.
    """
    from arch.bootstrap import MCS, SPA

    cutoff = pd.Timestamp(asof)
    oos = oos.set_axis(pd.DatetimeIndex(oos.index)).sort_index().sort_index(axis=1)
    oos = oos.loc[oos.index <= cutoff].replace([np.inf, -np.inf], np.nan)
    benchmark = benchmark.set_axis(pd.DatetimeIndex(benchmark.index)).sort_index()
    passed = (
        gate1_candidates(oos, cfg, horizon)
        if gate1_passed is None
        else tuple(str(tid) for tid in oos if tid in gate1_passed)
    )
    if not passed:
        return Selection(asof, reason="no trials passed gate 1")

    settings = cfg.lab.weights[horizon]
    candidate = oos[list(passed)]
    if settings.window is not None:
        candidate = candidate.tail(settings.window)
    reference = benchmark.reindex(candidate.index).replace([np.inf, -np.inf], np.nan)
    minimum = max(2, cfg.lab.gate1.min_periods[horizon], cfg.lab.gate2.block_size[horizon])
    if int(reference.count()) < minimum:
        return Selection(asof, gate1_passed=passed, reason="insufficient S17 benchmark periods")

    excess = candidate.sub(reference, axis=0)
    enough = excess.count() >= minimum
    excess = excess.loc[:, enough].dropna()
    excess = excess.loc[:, excess.std() > _ZERO_STD]
    if len(excess) < minimum or excess.empty:
        return Selection(asof, gate1_passed=passed, reason="insufficient varying common returns")

    gate2 = cfg.lab.gate2
    spa = SPA(
        np.zeros(len(excess)),
        -excess,
        reps=gate2.bootstrap_reps,
        block_size=gate2.block_size[horizon],
        seed=cfg.lab.seed,
    )
    spa.compute()
    pvalue = float(spa.pvalues["consistent"])
    if not math.isfinite(pvalue) or pvalue > gate2.spa_alpha:
        return Selection(
            asof,
            gate1_passed=passed,
            spa_pvalue=pvalue if math.isfinite(pvalue) else None,
            reason="SPA did not establish an edge over S17",
        )

    mcs_excess = _mcs_candidates(excess)
    if mcs_excess.shape[1] == 1:
        members = tuple(str(tid) for tid in mcs_excess)
    else:
        mcs = MCS(
            -mcs_excess,
            size=cfg.lab.mcs_alpha,
            method="max",
            reps=gate2.bootstrap_reps,
            block_size=gate2.block_size[horizon],
            seed=cfg.lab.seed,
        )
        mcs.compute()
        members = tuple(str(tid) for tid in mcs.included)
    if not members:
        return Selection(
            asof, gate1_passed=passed, spa_pvalue=pvalue, reason="no models survived MCS"
        )
    weights = _hedge(candidate.loc[excess.index, list(members)], settings)
    return Selection(
        asof,
        "selected",
        passed,
        pvalue,
        members,
        weights,
        benchmark_weight=max(0.0, 1.0 - sum(weights.values())),
    )


def load_selection_inputs(
    cfg: AppConfig,
    paths: AppPaths,
    source: str,
    horizon: Horizon,
    *,
    asof: date | None = None,
    retrospective: bool = False,
) -> SelectionInputs:
    """Read current-version executable trials and simulate a separate no-risk S17 benchmark.

    A retrospective replay uses the fixed research registry even at dates before registration.
    The period-end cutoff always applies, including in a retrospective replay.
    """
    from vnstratlab.data.pipeline import VN_TZ
    from vnstratlab.data.store import MarketStore, kind_of_source
    from vnstratlab.engine import ENGINE_VERSION
    from vnstratlab.lab.store import LabStore
    from vnstratlab.lab.walkforward import (
        current_feature_version,
        default_start,
        load_inputs,
        run_benchmark,
    )

    empty = pd.Series(dtype=float)
    if not paths.lab_db.is_file():
        return SelectionInputs(pd.DataFrame(), pd.DataFrame(), empty, empty, pd.DataFrame())
    version = current_feature_version(paths, source)
    if version is None:
        return SelectionInputs(pd.DataFrame(), pd.DataFrame(), empty, empty, pd.DataFrame())
    with LabStore(paths.lab_db, read_only=True) as lab:
        ids = [
            rec.trial_id
            for rec in lab.list(horizon)
            if rec.engine_version == ENGINE_VERSION
            and rec.feature_version == version
            and (
                retrospective or asof is None or rec.registered_at.astimezone(VN_TZ).date() <= asof
            )
        ]
        rows = lab.oos_returns(source=source, mode="executable")
    rows = rows.loc[rows["trial_id"].isin(ids)]
    rows = rows.assign(period_end=pd.to_datetime(rows["period_end"]))
    if asof is not None:
        rows = rows.loc[rows["period_end"] <= pd.Timestamp(asof)]
    returns = rows.pivot(index="period_end", columns="trial_id", values="ret").reindex(columns=ids)
    turnover = rows.pivot(index="period_end", columns="trial_id", values="turnover").reindex(
        columns=ids
    )
    hist = rows.loc[rows["in_sample_by_design"].eq(True)]
    historical = hist.pivot(index="period_end", columns="trial_id", values="ret").reindex(
        columns=ids
    )
    if rows.empty:
        return SelectionInputs(returns, turnover, empty, empty, historical)

    end = pd.Timestamp(rows["period_end"].max()).date()
    kind = kind_of_source(source)
    with MarketStore(paths.market_db_for(kind), kind, read_only=True) as market:
        start = default_start(market)
        if end <= start:
            return SelectionInputs(returns, turnover, empty, empty, historical)
        inputs = load_inputs(market, cfg, source, start=start, end=end)
    reference = run_benchmark(inputs, cfg, horizon).set_index("period_end")
    reference.index = pd.DatetimeIndex(reference.index)
    return SelectionInputs(returns, turnover, reference["ret"], reference["turnover"], historical)


def run_selection(
    cfg: AppConfig, paths: AppPaths, source: str, horizon: Horizon, asof: date, *, dry_run: bool
) -> Selection:
    """Run one lab cycle and append its evidence unless this is a dry run."""
    from vnstratlab.lab.store import LabStore

    data = load_selection_inputs(cfg, paths, source, horizon, asof=asof)
    passed = gate1_candidates(data.historical, cfg, horizon)
    decision = select(
        data.returns, data.benchmark, asof=asof, horizon=horizon, cfg=cfg, gate1_passed=passed
    )
    if not dry_run:
        with LabStore(paths.lab_db) as store:
            store.append_selection(source, horizon, decision)
    return decision
