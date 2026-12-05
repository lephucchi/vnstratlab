"""Advance three independent local portfolios from their saved paper journal."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from vnstratlab.calendar import TradingCalendar
from vnstratlab.data.pipeline import VN_TZ, utc_now
from vnstratlab.data.store import MarketStore, kind_of_source
from vnstratlab.demo import COOLDOWN_SESSIONS, decision_targets
from vnstratlab.engine import ENGINE_VERSION, make_params
from vnstratlab.execution.paper import PaperExecutor
from vnstratlab.journal import paper as journal
from vnstratlab.journal.paper import PaperError, PaperSession
from vnstratlab.lab.store import LabStore
from vnstratlab.lab.walkforward import (
    WARMUP_SESSIONS,
    benchmark_targets,
    load_inputs,
    rebuild_trial,
)
from vnstratlab.risk import RiskLayer
from vnstratlab.strategies.base import HORIZONS

if TYPE_CHECKING:
    import sqlite3

    from vnstratlab.config.models import AppConfig, Horizon
    from vnstratlab.engine import SimResult
    from vnstratlab.lab.store import SelectionRecord
    from vnstratlab.lab.trials import TrialRecord
    from vnstratlab.lab.walkforward import WalkForwardInputs
    from vnstratlab.paths import AppPaths


@dataclass(frozen=True)
class PaperAdvance:
    sessions_added: int
    rows: list[dict[str, Any]]


def _config_hash(cfg: AppConfig) -> str:
    fields = {"market", "risk", "costs", "engine", "books", "universe"}
    saved = json.dumps(cfg.model_dump(mode="json", include=fields), sort_keys=True)
    return hashlib.sha256(f"{ENGINE_VERSION}:{saved}".encode()).hexdigest()


def _date(value: Any) -> date:
    stamp = pd.Timestamp(value)
    return date(stamp.year, stamp.month, stamp.day)


def _json_rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Preserve binary64 precision and encode missing dates as null."""
    return [
        {
            str(key): None
            if pd.isna(value)
            else value.isoformat()
            if isinstance(value, date)
            else value
            for key, value in row.items()
        }
        for row in frame.to_dict("records")
    ]


def _selections(
    paths: AppPaths, source: str, through: date
) -> tuple[list[SelectionRecord], dict[str, TrialRecord]]:
    if not paths.lab_db.is_file():
        return [], {}
    with LabStore(paths.lab_db, read_only=True) as lab:
        return lab.selection_records(source, through), {rec.trial_id: rec for rec in lab.list()}


def _targets(
    inputs: WalkForwardInputs,
    horizon: Horizon,
    first: date,
    selections: list[SelectionRecord],
    trials: dict[str, TrialRecord],
) -> dict[date, tuple[str, dict[str, float]]]:
    baselines = benchmark_targets(inputs, horizon)
    strategy_targets: dict[str, dict[date, pd.Series]] = {}
    decisions: dict[date, tuple[str, dict[str, float]]] = {}
    for day, benchmark in baselines.items():
        if day < first:
            continue
        selection = next(
            (
                row
                for row in selections
                if row.horizon == horizon
                and row.asof <= day
                and row.created_at.astimezone(VN_TZ).date() <= day
            ),
            None,
        )
        if selection is None:
            continue
        combined = benchmark * selection.benchmark_weight
        for trial_id, weight in selection.weights.items():
            if trial_id not in strategy_targets:
                trial = trials.get(trial_id)
                if (
                    trial is None
                    or trial.horizon != horizon
                    or trial.feature_version != inputs.feature_version
                    or trial.engine_version != ENGINE_VERSION
                    or trial.registered_at > selection.created_at
                ):
                    raise PaperError(
                        f"selection {selection.run_id} has an unavailable trial: {trial_id}"
                    )
                rebuilt = rebuild_trial(trial)
                if isinstance(rebuilt, str):
                    raise PaperError(f"selection {selection.run_id} trial {trial_id}: {rebuilt}")
                strategy_targets[trial_id] = decision_targets(
                    rebuilt[0],
                    horizon,
                    inputs.features,
                    inputs.feature_dates,
                    inputs.session_dates,
                    inputs.calendar,
                    set(inputs.sessions),
                    inputs.start,
                    inputs.end,
                )
            combined = combined.add(strategy_targets[trial_id][day] * weight, fill_value=0.0)
        decisions[day] = (
            selection.run_id,
            {str(ticker): float(weight) for ticker, weight in combined.items() if weight > 0},
        )
    return decisions


def _action_key(action: dict[str, Any]) -> tuple[str, str, str]:
    return str(action["ticker"]), str(action["ex_date"])[:10], str(action["type"])


def _action_publications(
    store: MarketStore, source: str
) -> dict[tuple[str, str, str], pd.Timestamp]:
    """Local observability is the completed ingest time, stored as naive UTC in DuckDB."""
    return {
        (ticker, ex.isoformat(), action): pd.to_datetime(stamp, utc=True).tz_convert(VN_TZ)
        for ticker, ex, action, stamp in store.connection.execute(
            """SELECT a.ticker, a.ex_date, a.type, r.finished_at FROM corporate_actions a
               JOIN ingest_runs r ON a.run_id = r.run_id
               WHERE a.source = ? AND r.finished_at IS NOT NULL""",
            [source],
        ).fetchall()
    }


def _new_sessions(
    cfg: AppConfig,
    paths: AppPaths,
    source: str,
    prior: list[PaperSession],
    first: date,
    through: date,
) -> list[PaperSession]:
    kind = kind_of_source(source)
    path = paths.market_db_for(kind)
    calendar = TradingCalendar.from_config(cfg)
    start = (
        prior[-1].day + timedelta(days=1)
        if prior
        else calendar.previous_trading_day(first, WARMUP_SESSIONS)
    )
    if start > through:
        return []
    if not path.is_file():
        raise PaperError("market store missing; run ingest, data rebuild and features build")
    known_reconstructed = {
        str(row["ticker"])
        for event in prior
        for row in event.prices
        if row["price_basis"] == "exec_reconstructed"
    }
    with MarketStore(path, kind, read_only=True) as store:
        if source not in store.derived_sources():
            raise PaperError(f"no rebuilt execution prices for {source}; run data rebuild")
        # Avoid a spurious failure when there is no new observed session, for example at a weekend.
        exists = store.connection.execute(
            "SELECT 1 FROM prices_exec WHERE source = ? AND date BETWEEN ? AND ? LIMIT 1",
            [source, max(start, first), through],
        ).fetchone()
        if not exists:
            return []
        inputs = load_inputs(
            store,
            cfg,
            source,
            start=start,
            end=through,
            known_reconstructed=known_reconstructed,
        )
        if inputs.frame.stale:
            raise PaperError("execution prices are stale; run data rebuild and features build")
        learned = _action_publications(store, source) if kind == "real" else {}

    selections, trials = _selections(paths, source, through)
    # Warm-up sessions provide past inputs for ATR without trading the books.
    by_book = {h: _targets(inputs, h, first, selections, trials) for h in HORIZONS}
    grouped = {_date(day): _json_rows(group) for day, group in inputs.frame.prices.groupby("date")}
    days = sorted(grouped)
    seen = {_action_key(action) for event in prior for action in event.actions}
    scheduled: dict[date, list[dict[str, Any]]] = defaultdict(list)
    open_time = time.fromisoformat(cfg.market.rules.sessions.value.ato.split("-", 1)[0])
    for action in _json_rows(inputs.frame.actions):
        key = _action_key(action)
        if key in seen:
            continue
        ex_date = date.fromisoformat(key[1])
        observed = learned.get(key)
        # Interim events enter a compatible pre-open after they became observable.
        if kind == "real" and observed is None:
            continue
        effective = next(
            (
                day
                for day in days
                if day >= ex_date
                and (observed is None or observed <= datetime.combine(day, open_time, tzinfo=VN_TZ))
            ),
            None,
        )
        if effective is not None:
            scheduled[effective].append(action)

    events = []
    quoted = {str(row["ticker"]) for event in prior for row in event.prices}
    for day in days:
        quoted.update(str(row["ticker"]) for row in grouped[day])
        picks = {h: by_book[h][day] for h in HORIZONS if day in by_book[h]}
        events.append(
            PaperSession(
                day,
                grouped[day],
                scheduled[day],
                {h: {t: w for t, w in pick[1].items() if t in quoted} for h, pick in picks.items()},
                {h: pick[0] for h, pick in picks.items()},
            )
        )
    return events


def _replay(cfg: AppConfig, events: list[PaperSession]) -> dict[Horizon, SimResult]:
    prices = pd.DataFrame(row for event in events for row in event.prices)
    actions = {event.day: pd.DataFrame(event.actions) for event in events if event.actions}
    calendar = TradingCalendar.from_config(cfg)
    results = {}
    for horizon in HORIZONS:
        capital = float(getattr(cfg.books, horizon).capital_vnd)
        targets = {
            event.day: pd.Series(event.targets[horizon], dtype=float)
            for event in events
            if horizon in event.targets
        }
        runtime = PaperExecutor(
            prices,
            actions,
            calendar,
            make_params(cfg, "executable", capital),
            risk=RiskLayer(cfg.risk),
            cooldown_sessions=COOLDOWN_SESSIONS[horizon],
            targets=targets,
        )
        runtime.fills(events[-1].day.isoformat())
        results[horizon] = runtime.result()
    return results


def _apply(
    db: sqlite3.Connection | None,
    cfg: AppConfig,
    paths: AppPaths,
    source: str,
    first: date | None,
    through: date,
    *,
    dry_run: bool,
) -> PaperAdvance:
    existing = journal.setup(db) if db is not None else None
    fingerprint = _config_hash(cfg)
    prior = []
    if db is not None and existing is not None:
        if existing["source"] != source or existing["config_hash"] != fingerprint:
            raise PaperError("paper book configuration or source changed; use a separate app home")
        stored_first = date.fromisoformat(existing["first_date"])
        if first is not None and first != stored_first:
            raise PaperError(f"existing paper books start on {stored_first}")
        first = stored_first
        prior = journal.load_sessions(db)
    if first is None:
        raise PaperError("first advance requires --from YYYY-MM-DD")
    if through < first:
        raise PaperError("--to must be on or after the first date")
    new = _new_sessions(cfg, paths, source, prior, first, through)
    days = {event.day for event in new if event.day >= first}
    if not days:
        return PaperAdvance(0, journal.latest_equity(db) if db is not None else [])
    results = _replay(cfg, [*prior, *new])
    if dry_run:
        rows = [{"book": h, **_json_rows(r.equity.tail(1))[0]} for h, r in results.items()]
        return PaperAdvance(len(days), rows)
    if db is None:
        raise PaperError("advancing paper books requires an open journal")
    if existing is None:
        args = (source, first.isoformat(), fingerprint)
        db.execute("INSERT INTO paper_setup VALUES (1, ?, ?, ?)", args)
    journal.append_sessions(db, new)
    for horizon, result in results.items():
        journal.append_book_results(db, horizon, result, days)
    return PaperAdvance(len(days), journal.latest_equity(db))


def advance_paper(
    cfg: AppConfig,
    paths: AppPaths,
    source: str,
    *,
    first: date | None,
    through: date,
    dry_run: bool = False,
) -> PaperAdvance:
    if source != "synthetic":
        local_now = utc_now().astimezone(VN_TZ)
        close = time.fromisoformat(cfg.market.rules.sessions.value.atc.rsplit("-", 1)[-1])
        if local_now < datetime.combine(through, close, tzinfo=VN_TZ):
            raise PaperError("the requested session has not closed in Vietnam")
    path = journal.paper_journal_path(paths, source)
    if dry_run and not path.is_file():
        return _apply(None, cfg, paths, source, first, through, dry_run=True)
    with closing(journal.open_paper_journal(path, read_only=dry_run)) as db, db:
        db.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        if not dry_run:
            for statement in journal.SCHEMA:
                db.execute(statement)
        return _apply(db, cfg, paths, source, first, through, dry_run=dry_run)


def paper_status(paths: AppPaths, source: str) -> list[dict[str, Any]]:
    path = journal.paper_journal_path(paths, source)
    if not path.is_file():
        return []
    with closing(journal.open_paper_journal(path, read_only=True)) as db:
        return journal.latest_equity(db)
