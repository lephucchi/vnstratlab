"""Replay the gated selector and three baselines using executable books (P1-T23)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from vnstratlab.data.store import MarketStore, kind_of_source
from vnstratlab.demo import decision_targets
from vnstratlab.engine import ENGINE_VERSION, make_params, run_simulation
from vnstratlab.engine.loop import build_bars
from vnstratlab.lab.metrics import max_drawdown
from vnstratlab.lab.selector import gate1_candidates, load_selection_inputs, select
from vnstratlab.lab.stats import sharpe
from vnstratlab.lab.store import LabStore
from vnstratlab.lab.walkforward import (
    _periods,
    _simulate,
    benchmark_targets,
    data_label,
    load_inputs,
    period_stats,
    rebuild_trial,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from vnstratlab.config.models import AppConfig, Horizon
    from vnstratlab.paths import AppPaths


class MetaBacktestError(RuntimeError):
    """Executable history or decision days are unavailable for the requested replay."""


@dataclass(frozen=True)
class Decisions:
    targets: dict[str, dict[date, pd.Series]]
    gated_days: int
    fallback_days: int


@dataclass(frozen=True)
class MetaBacktest:
    source: str
    horizon: Horizon
    first_decision: date
    returns: pd.DataFrame
    turnover: pd.DataFrame
    max_drawdowns: dict[str, float]
    gated_days: int
    fallback_days: int
    unavailable_trials: int
    independent_annual_outcomes: int | None
    p_value: float | None
    drawdown_gap: float
    minimum_periods: int


def decision_schedule(
    cfg: AppConfig,
    horizon: Horizon,
    days: Sequence[date],
    history: pd.DataFrame,
    historical: pd.DataFrame,
    benchmark: pd.Series,
    trial_targets: Mapping[str, Mapping[date, pd.Series]],
    s17_targets: Mapping[date, pd.Series],
) -> Decisions:
    """Form stock targets at each close using only completed returns as of that close."""
    portfolios: dict[str, dict[date, pd.Series]] = {
        "gated": {},
        "equal_weight_strategies": {},
        "last_winner": {},
        "s17": {},
    }
    window = cfg.lab.weights[horizon].window
    gated_days = 0
    for day in days:
        cutoff = pd.Timestamp(day)
        known = history.loc[history.index <= cutoff]
        passed = gate1_candidates(historical.loc[historical.index <= cutoff], cfg, horizon)
        s17 = s17_targets[day]
        choice = select(
            known,
            benchmark.loc[benchmark.index <= cutoff],
            asof=day,
            horizon=horizon,
            cfg=cfg,
            gate1_passed=passed,
        )
        eligible = {trial_id: targets[day] for trial_id, targets in trial_targets.items()}
        sleeve = s17 * choice.benchmark_weight
        for trial_id, weight in choice.weights.items():
            sleeve = sleeve.add(eligible[trial_id] * weight, fill_value=0.0)
        portfolios["gated"][day] = sleeve
        gated_days += int(bool(choice.weights))
        if eligible:
            portfolios["equal_weight_strategies"][day] = pd.DataFrame(eligible).fillna(0.0).sum(
                axis=1
            ) / len(eligible)
        else:
            portfolios["equal_weight_strategies"][day] = s17
        ranking_window = known if window is None else known.tail(window)
        scores = {
            trial_id: sharpe(ranking_window[trial_id].dropna().to_numpy(dtype=float))
            for trial_id in eligible
        }
        ranked = sorted(
            (trial_id for trial_id, score in scores.items() if math.isfinite(score)),
            key=lambda trial_id: (-scores[trial_id], trial_id),
        )
        portfolios["last_winner"][day] = eligible[ranked[0]] if ranked else s17
        portfolios["s17"][day] = s17
    return Decisions(portfolios, gated_days, len(days) - gated_days)


def paired_block_pvalue(
    difference: pd.Series, *, block_size: int, reps: int, seed: int
) -> float | None:
    """One-sided circular block bootstrap for mean(last-winner minus gated) > 0."""
    values = difference.to_numpy(dtype=float)
    n = len(values)
    if n < 2 * block_size:
        return None
    mean = float(values.mean())
    centered = values - mean
    rng = np.random.default_rng(seed)
    offsets = np.arange(block_size)
    n_blocks = math.ceil(n / block_size)
    exceedances = 0
    for _ in range(reps):
        starts = rng.integers(0, n, size=n_blocks)
        indices = (starts[:, None] + offsets).ravel()[:n] % n
        exceedances += int(float(centered[indices].mean()) >= mean)
    return (exceedances + 1) / (reps + 1)


def _independent_annual_outcomes(days: Sequence[date]) -> int:
    """Count completed disjoint 12-month blocks, breaking a block at a missing month."""
    complete = 0
    months = 0
    for previous, current in pairwise(days):
        if (current.year - previous.year) * 12 + current.month - previous.month != 1:
            months = 0
            continue
        months += 1
        if months == 12:
            complete += 1
            months = 0
    return complete


def run_meta_backtest(
    cfg: AppConfig, paths: AppPaths, source: str, horizon: Horizon, *, asof: date | None = None
) -> MetaBacktest:
    """Replay equal-capital books from the first completed stored trial return."""
    history = load_selection_inputs(cfg, paths, source, horizon, asof=asof, retrospective=True)
    available = history.returns.dropna(how="all")
    if len(available) < 2:
        raise MetaBacktestError("need at least two executable trial periods; run `backtest --all`")
    first = pd.Timestamp(available.index.min()).date()
    last = pd.Timestamp(available.index.max()).date()
    kind = kind_of_source(source)
    with MarketStore(paths.market_db_for(kind), kind, read_only=True) as store:
        inputs = load_inputs(store, cfg, source, start=first, end=last)
    benchmark_weights = benchmark_targets(inputs, horizon)
    days = sorted(benchmark_weights)
    if len(days) < 2:
        raise MetaBacktestError("there are fewer than two complete decision dates for this replay")

    trial_targets: dict[str, dict[date, pd.Series]] = {}
    histories = history.returns.copy()
    historical = history.historical.copy()
    with LabStore(paths.lab_db, read_only=True) as registry:
        for record in registry.list():
            if record.trial_id not in histories or record.engine_version != ENGINE_VERSION:
                continue
            strategy = rebuild_trial(record)
            if isinstance(strategy, str):
                histories[record.trial_id] = np.nan
                historical[record.trial_id] = np.nan
                continue
            targets = decision_targets(
                strategy[0],
                horizon,
                inputs.features,
                inputs.feature_dates,
                inputs.session_dates,
                inputs.calendar,
                set(inputs.sessions),
                inputs.start,
                inputs.end,
            )
            trial_targets[record.trial_id] = {day: targets[day] for day in days}
    if not trial_targets:
        raise MetaBacktestError("no registered trial can be replayed for this horizon")

    decisions = decision_schedule(
        cfg,
        horizon,
        days[:-1],
        histories,
        historical,
        history.benchmark,
        trial_targets,
        benchmark_weights,
    )
    returns: dict[str, pd.Series] = {}
    turnover: dict[str, pd.Series] = {}
    max_drawdowns: dict[str, float] = {}
    bars = build_bars(inputs.frame.prices)
    capital = float(getattr(cfg.books, horizon).capital_vnd)
    params = make_params(cfg, "executable", capital, lots=True, odd_lots=True)
    for selector, targets in decisions.targets.items():
        if selector == "s17":
            result = run_simulation(
                inputs.frame.prices,
                inputs.frame.actions,
                targets,
                inputs.calendar,
                params,
                bars=bars,
            )
        else:
            result = _simulate(inputs, cfg, horizon, "executable", targets, bars)
        periods = _periods(result, days).set_index("period_end")
        returns[selector] = periods["ret"]
        turnover[selector] = periods["turnover"]
        max_drawdowns[selector] = max_drawdown(result.returns)
    returns_frame = pd.DataFrame(returns)
    turnover_frame = pd.DataFrame(turnover)
    p_value = paired_block_pvalue(
        returns_frame["last_winner"] - returns_frame["gated"],
        block_size=cfg.lab.gate2.block_size[horizon],
        reps=cfg.lab.gate2.bootstrap_reps,
        seed=cfg.lab.seed,
    )
    drawdown_gap = max_drawdowns["last_winner"] - max_drawdowns["gated"]
    return MetaBacktest(
        source,
        horizon,
        days[0],
        returns_frame,
        turnover_frame,
        max_drawdowns,
        decisions.gated_days,
        decisions.fallback_days,
        len(histories.columns) - len(trial_targets),
        _independent_annual_outcomes(days) if horizon == "long" else None,
        p_value,
        drawdown_gap,
        cfg.lab.gate1.min_periods[horizon],
    )


def _percentage(value: float) -> str:
    return f"{value:.2%}" if math.isfinite(value) else "n/a"


def format_meta_backtest(result: MetaBacktest) -> str:
    """Render a Markdown research report for one horizon."""
    labels = {
        "gated": "Gated selector",
        "equal_weight_strategies": "Equal weight of strategies",
        "last_winner": "Last-window winner",
        "s17": "S17 equal-weight stocks",
    }
    lines = [
        f"# Meta-backtest: {result.horizon} horizon",
        "",
        f"**{data_label(result.source)}**",
        "",
        f"Period: {result.first_decision} close to {result.returns.index[-1]} close.",
        "",
        "| Selector | Annual return | Max drawdown | Sharpe | Avg. traded turnover | Decisions |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, label in labels.items():
        stats = period_stats(result.returns[name], result.turnover[name], result.horizon)
        sr = stats["sharpe"]
        sharpe_text = f"{sr:.2f}" if math.isfinite(sr) else "n/a"
        drawdown = _percentage(result.max_drawdowns[name])
        lines.append(
            f"| {label} | {_percentage(stats['cagr'])} | {drawdown} | "
            f"{sharpe_text} | {_percentage(stats['turnover'])} | {int(stats['periods'])} |"
        )
    n = len(result.returns)
    p = "n/a" if result.p_value is None else f"{result.p_value:.4f}"
    p_check = "pass" if result.p_value is not None and result.p_value < 0.10 else "not met"
    gap = result.drawdown_gap * 100
    drawdown_check = "pass" if result.drawdown_gap >= -0.01 else "not met"
    lines.extend(
        [
            "",
            f"The gated selector used trial weights on {result.gated_days} decisions and the S17 "
            f"fallback on {result.fallback_days}. "
            f"Unavailable registered trials: {result.unavailable_trials}.",
            "",
            "## ADR-004 switching evidence",
            "",
            f"- One-sided paired block-bootstrap p-value (last-window winner minus gated): {p} "
            f"(criterion: p < 0.10; {p_check}).",
            f"- Max drawdown difference (last-window winner minus gated): {gap:+.2f} pp "
            f"(criterion: at least -1.00 pp; {drawdown_check}).",
            f"- Matched periods: {n} (minimum {result.minimum_periods}; "
            f"{'pass' if n >= result.minimum_periods else 'not met'}).",
            "",
            "The switching decision belongs to release gate G3. Historical replay is in-sample "
            "by design for trial parameters registered later.",
            "",
            "## Method",
            "",
            "The current registered trial set is held fixed for this research replay. At each "
            "close the selector sees only returns ending by that close. Targets take effect from "
            "the next open. The last-window baseline ranks trials by trailing Sharpe using the "
            "configured ranking window. If no trial has finite Sharpe, it uses S17 targets.",
            "",
            "Each selector starts with the same configured capital and is replayed through the "
            "same executable simulator with fees, tax, slippage, lots, and settlement. The three "
            "strategy-based books apply the same risk layer; the standalone S17 comparator "
            "uses the no-risk-layer benchmark. Drawdown uses daily equity and turnover includes "
            "fills caused by selector changes.",
        ]
    )
    if result.independent_annual_outcomes is not None:
        lines.extend(
            [
                "",
                f"**Long-horizon independent decisions:** {n} monthly decisions cover "
                f"{result.independent_annual_outcomes} complete non-overlapping 12-month outcomes. "
                "This is a calendar coverage count, not a test of statistical independence. "
                "The replay rebalances monthly; the proposed 12-tranche execution is not modeled.",
            ]
        )
    return "\n".join(lines) + "\n"
