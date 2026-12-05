"""``oos_returns`` on ``lab.duckdb``: out-of-sample returns per trial and decision period (P1-T20).

``LabStore`` is a ``TrialRegistry`` (same file, same connection) with one more table. The registry
part stays append-only; ``oos_returns`` is derived data and is replaced per (trial, mode, source)
when a trial is re-run, so a re-run is idempotent.

Each row is the return of one decision period: from the close of the previous decision day to the
close of ``period_end`` (the next decision day), for a portfolio decided at the close of the
previous decision day. ``in_sample_by_design`` is ``period_end <= registered date`` (Vietnam date
of ``trial_registry.registered_at``; engine.md section 12), fixed when the row is written.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pandas as pd

from vnstratlab.lab.trials import TrialError, TrialRegistry

if TYPE_CHECKING:
    from vnstratlab.lab.selector import Selection

OOS_TABLE = "oos_returns"
OOS_COLUMNS = (
    "trial_id",
    "horizon",
    "mode",
    "period_end",
    "ret",
    "turnover",
    "source",
    "feature_version",
    "engine_version",
    "run_id",
    "computed_at",
    "in_sample_by_design",
)
MODES = ("ideal", "executable")
STATS_TABLE = "trial_stats"
PBO_ZERO_FRACTION = "pbo_zero_fraction"
STATS_COLUMNS = (
    "trial_id",
    "horizon",
    "mode",
    "source",
    "segment",
    "periods",
    "sr",
    "skew",
    "kurt",
    "dsr",
    "n_trials",
    "var_sr",
    "pbo",
    "computed_at",
    "feature_version",
    "engine_version",
    PBO_ZERO_FRACTION,
)


@dataclass(frozen=True)
class SelectionRecord:
    run_id: str
    horizon: str
    asof: date
    created_at: datetime
    weights: dict[str, float]
    benchmark_weight: float


class LabStore(TrialRegistry):
    """Trial registry plus ``oos_returns``. ``read_only=True`` never creates or changes anything."""

    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        super().__init__(path, read_only=read_only)
        if not read_only:
            self._con.execute(
                f"""CREATE TABLE IF NOT EXISTS {OOS_TABLE} (
                    trial_id VARCHAR NOT NULL,
                    horizon VARCHAR NOT NULL,
                    mode VARCHAR NOT NULL,
                    period_end DATE NOT NULL,
                    ret DOUBLE NOT NULL,
                    turnover DOUBLE NOT NULL,
                    source VARCHAR NOT NULL,
                    feature_version VARCHAR NOT NULL,
                    engine_version VARCHAR NOT NULL,
                    run_id VARCHAR,
                    computed_at TIMESTAMPTZ NOT NULL,
                    in_sample_by_design BOOLEAN NOT NULL,
                    PRIMARY KEY (trial_id, mode, period_end, source)
                )"""
            )
            self._con.execute(
                f"""CREATE TABLE IF NOT EXISTS {STATS_TABLE} (
                    trial_id VARCHAR NOT NULL,
                    horizon VARCHAR NOT NULL,
                    mode VARCHAR NOT NULL,
                    source VARCHAR NOT NULL,
                    segment VARCHAR NOT NULL,
                    periods INTEGER NOT NULL,
                    sr DOUBLE,
                    skew DOUBLE,
                    kurt DOUBLE,
                    dsr DOUBLE,
                    n_trials INTEGER,
                    var_sr DOUBLE,
                    pbo DOUBLE,
                    computed_at TIMESTAMPTZ NOT NULL,
                    feature_version VARCHAR NOT NULL,
                    engine_version VARCHAR NOT NULL,
                    PRIMARY KEY (trial_id, mode, source, segment)
                )"""
            )
            self._con.execute(
                f"ALTER TABLE {STATS_TABLE} ADD COLUMN IF NOT EXISTS {PBO_ZERO_FRACTION} DOUBLE"
            )
            self._con.execute(
                """CREATE TABLE IF NOT EXISTS selection_runs (
                    run_id VARCHAR PRIMARY KEY,
                    source VARCHAR NOT NULL,
                    horizon VARCHAR NOT NULL,
                    "asof" DATE NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    gate1_passed JSON NOT NULL,
                    spa_pvalue DOUBLE,
                    mcs_members JSON NOT NULL,
                    weights_json JSON NOT NULL,
                    benchmark_weight DOUBLE NOT NULL,
                    status VARCHAR NOT NULL,
                    reason VARCHAR
                )"""
            )

    def __enter__(self) -> LabStore:
        return self

    def append_selection(
        self, source: str, horizon: str, decision: Selection, *, now: datetime | None = None
    ) -> str:
        """Append a complete strategy selection in one statement and return the run id."""
        if self.read_only:
            raise TrialError("lab store opened read-only: cannot append selection_runs")
        run_id = uuid4().hex
        self._con.execute(
            """INSERT INTO selection_runs (
                run_id, source, horizon, "asof", created_at, gate1_passed, spa_pvalue,
                mcs_members, weights_json, benchmark_weight, status, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                run_id,
                source,
                horizon,
                decision.asof,
                now if now is not None else datetime.now(UTC),
                json.dumps(decision.gate1_passed),
                decision.spa_pvalue,
                json.dumps(decision.mcs_members),
                json.dumps(decision.weights, allow_nan=False),
                decision.benchmark_weight,
                decision.status,
                decision.reason,
            ],
        )
        return run_id

    def selection_records(self, source: str, through: date) -> list[SelectionRecord]:
        """Most recent as-of selections first. Older lab stores may have no selection table."""
        if not self._con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'selection_runs'"
        ).fetchone():
            return []
        rows = self._con.execute(
            """SELECT run_id, horizon, "asof", created_at, weights_json, benchmark_weight
               FROM selection_runs WHERE source = ? AND "asof" <= ?
               ORDER BY "asof" DESC, created_at DESC, run_id DESC""",
            [source, through],
        ).fetchall()
        return [
            SelectionRecord(
                run_id, horizon, asof, created_at, json.loads(weights), benchmark_weight
            )
            for run_id, horizon, asof, created_at, weights, benchmark_weight in rows
        ]

    def _has_oos(self) -> bool:
        row = self._con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [OOS_TABLE]
        ).fetchone()
        return row is not None

    def replace_oos(
        self,
        trial_id: str,
        mode: str,
        source: str,
        rows: pd.DataFrame,
        *,
        horizon: str,
        feature_version: str,
        engine_version: str,
        registered_date: date,
        run_id: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Replace this trial's rows for ``mode`` and ``source`` with ``rows`` (columns
        ``period_end``, ``ret``, ``turnover``); returns the number of rows written."""
        if self.read_only:
            raise TrialError("lab store opened read-only: cannot write oos_returns")
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; expected one of {MODES}")
        stamp = now if now is not None else datetime.now(UTC)
        if stamp.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        ends = [pd.Timestamp(v).date() for v in rows["period_end"].tolist()]
        rets = rows["ret"].to_numpy(dtype=float)
        turns = rows["turnover"].to_numpy(dtype=float)
        records: list[list[Any]] = [
            [
                trial_id,
                horizon,
                mode,
                end,
                float(ret),
                float(turn),
                source,
                feature_version,
                engine_version,
                run_id,
                stamp,
                end <= registered_date,
            ]
            for end, ret, turn in zip(ends, rets, turns, strict=True)
        ]
        self._con.execute("BEGIN TRANSACTION")
        try:
            self._con.execute(
                f"DELETE FROM {OOS_TABLE} WHERE trial_id = ? AND mode = ? AND source = ?",  # noqa: S608
                [trial_id, mode, source],
            )
            if records:
                self._con.executemany(
                    f"INSERT INTO {OOS_TABLE} ({', '.join(OOS_COLUMNS)}) "  # noqa: S608
                    f"VALUES ({', '.join('?' * len(OOS_COLUMNS))})",
                    records,
                )
            self._con.execute("COMMIT")
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        return len(records)

    def oos_returns(
        self,
        trial_id: str | None = None,
        *,
        source: str | None = None,
        mode: str | None = None,
    ) -> pd.DataFrame:
        """Stored rows (``OOS_COLUMNS``), ordered by trial, mode, period_end."""
        if not self._has_oos():
            return pd.DataFrame(columns=list(OOS_COLUMNS))
        where: list[str] = []
        args: list[str] = []
        for column, value in (("trial_id", trial_id), ("source", source), ("mode", mode)):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        return self._con.execute(
            f"SELECT {', '.join(OOS_COLUMNS)} FROM {OOS_TABLE} {clause} "  # noqa: S608
            "ORDER BY trial_id, mode, period_end",
            args,
        ).df()

    # ------------------------------------------------------------------ trial_stats (P1-T21)

    def replace_trial_stats(self, frame: pd.DataFrame, source: str, horizon: str, mode: str) -> int:
        """Replace the stored ``trial_stats`` of (source, horizon, mode) with ``frame`` (columns
        ``STATS_COLUMNS``; NaN is stored as NULL); returns the number of rows written."""
        if self.read_only:
            raise TrialError("lab store opened read-only: cannot write trial_stats")
        records: list[list[Any]] = []
        for row in frame[list(STATS_COLUMNS)].itertuples(index=False, name=None):
            records.append([None if isinstance(v, float) and v != v else v for v in row])
        for rec in records:
            if rec[5] is not None:
                rec[5] = int(rec[5])
            if rec[10] is not None:
                rec[10] = int(rec[10])
            if isinstance(rec[13], pd.Timestamp):
                rec[13] = rec[13].to_pydatetime()
        self._con.execute("BEGIN TRANSACTION")
        try:
            self._con.execute(
                f"DELETE FROM {STATS_TABLE} WHERE source = ? AND horizon = ? AND mode = ?",  # noqa: S608
                [source, horizon, mode],
            )
            if records:
                self._con.executemany(
                    f"INSERT INTO {STATS_TABLE} ({', '.join(STATS_COLUMNS)}) "  # noqa: S608
                    f"VALUES ({', '.join('?' * len(STATS_COLUMNS))})",
                    records,
                )
            self._con.execute("COMMIT")
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        return len(records)

    def trial_stats_rows(
        self, *, source: str | None = None, horizon: str | None = None, mode: str | None = None
    ) -> pd.DataFrame:
        """Stored ``trial_stats`` rows (``STATS_COLUMNS``), ordered by horizon, trial, segment."""
        columns = {
            row[0]
            for row in self._con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                [STATS_TABLE],
            ).fetchall()
        }
        if not columns:
            return pd.DataFrame(columns=list(STATS_COLUMNS))
        projection = list(STATS_COLUMNS)
        if PBO_ZERO_FRACTION not in columns:
            projection[-1] = f"NULL::DOUBLE AS {PBO_ZERO_FRACTION}"
        where: list[str] = []
        args: list[str] = []
        for column, value in (("source", source), ("horizon", horizon), ("mode", mode)):
            if value is not None:
                where.append(f"{column} = ?")
                args.append(value)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        return self._con.execute(
            f"SELECT {', '.join(projection)} FROM {STATS_TABLE} {clause} "  # noqa: S608
            "ORDER BY horizon, trial_id, mode, segment",
            args,
        ).df()
