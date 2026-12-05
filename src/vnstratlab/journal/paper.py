"""The immutable replay inputs and derived daily records of the paper books."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from vnstratlab.engine import SimResult
    from vnstratlab.paths import AppPaths

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS paper_setup (id INTEGER PRIMARY KEY CHECK (id = 1), "
    "source TEXT NOT NULL, first_date TEXT NOT NULL, config_hash TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS paper_sessions (date TEXT PRIMARY KEY, input_json TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS book_equity (
        book TEXT NOT NULL, date TEXT NOT NULL, cash REAL NOT NULL, cash_available REAL NOT NULL,
        cash_pending REAL NOT NULL, positions_value REAL NOT NULL, equity REAL NOT NULL,
        PRIMARY KEY (book, date))""",
    """CREATE TABLE IF NOT EXISTS paper_fills (
        book TEXT NOT NULL, date TEXT NOT NULL, sequence INTEGER NOT NULL,
        order_id INTEGER NOT NULL,
        ticker TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL,
        fee REAL NOT NULL, tax REAL NOT NULL, PRIMARY KEY (book, date, sequence))""",
    """CREATE TABLE IF NOT EXISTS paper_positions (
        book TEXT NOT NULL, date TEXT NOT NULL, ticker TEXT NOT NULL, shares REAL NOT NULL,
        sellable REAL NOT NULL, value REAL NOT NULL, PRIMARY KEY (book, date, ticker))""",
)


class PaperError(RuntimeError):
    """The books cannot advance without valid local inputs or journal state."""


@dataclass(frozen=True)
class PaperSession:
    day: date
    prices: list[dict[str, Any]]
    actions: list[dict[str, Any]]
    targets: dict[str, dict[str, float]]
    selections: dict[str, str]


def paper_journal_path(paths: AppPaths, source: str) -> Path:
    """Keep the synthetic paper ledger separate from the journal used by local market data."""
    if source == "synthetic":
        return paths.journal_db.with_name("journal-synthetic.sqlite")
    return paths.journal_db


def open_paper_journal(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def has_setup(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_setup'"
        ).fetchone()
        is not None
    )


def setup(db: sqlite3.Connection) -> sqlite3.Row | None:
    if not has_setup(db):
        return None
    record: sqlite3.Row | None = db.execute(
        "SELECT source, first_date, config_hash FROM paper_setup WHERE id = 1"
    ).fetchone()
    return record


def load_sessions(db: sqlite3.Connection) -> list[PaperSession]:
    return [
        PaperSession(date.fromisoformat(day), **json.loads(raw))
        for day, raw in db.execute("SELECT date, input_json FROM paper_sessions ORDER BY date")
    ]


def append_sessions(db: sqlite3.Connection, events: list[PaperSession]) -> None:
    db.executemany(
        "INSERT INTO paper_sessions (date, input_json) VALUES (?, ?)",
        [
            (
                event.day.isoformat(),
                json.dumps(
                    {
                        "prices": event.prices,
                        "actions": event.actions,
                        "targets": event.targets,
                        "selections": event.selections,
                    },
                    sort_keys=True,
                    allow_nan=False,
                ),
            )
            for event in events
        ],
    )


def append_book_results(
    db: sqlite3.Connection, book: str, result: SimResult, days: set[date]
) -> None:
    def records(frame: Any, column: str) -> list[dict[str, Any]]:
        return frame.loc[frame[column].isin(days)].to_dict("records")  # type: ignore[no-any-return]

    db.executemany(
        "INSERT INTO book_equity VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                book,
                row["date"].isoformat(),
                row["cash_available"] + row["cash_pending"],
                row["cash_available"],
                row["cash_pending"],
                row["positions_value"],
                row["equity"],
            )
            for row in records(result.equity, "date")
        ],
    )
    db.executemany(
        "INSERT INTO paper_fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                book,
                row["session"].isoformat(),
                sequence,
                row["order_id"],
                row["ticker"],
                row["side"],
                row["qty"],
                row["price"],
                row["fee"],
                row["tax"],
            )
            for sequence, row in enumerate(result.trades.to_dict("records"))
            if row["session"] in days
        ],
    )
    db.executemany(
        "INSERT INTO paper_positions VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                book,
                row["date"].isoformat(),
                row["ticker"],
                row["shares"],
                row["sellable"],
                row["value"],
            )
            for row in records(result.positions, "date")
        ],
    )


def latest_equity(db: sqlite3.Connection) -> list[dict[str, Any]]:
    if not has_setup(db):
        return []
    rows = db.execute(
        "SELECT * FROM book_equity WHERE date = (SELECT max(date) FROM book_equity) ORDER BY book"
    ).fetchall()
    result = [dict(row) for row in rows]
    for item in result:
        positions = db.execute(
            "SELECT ticker, shares, sellable, value FROM paper_positions "
            "WHERE book = ? AND date = ? ORDER BY ticker",
            (item["book"], item["date"]),
        ).fetchall()
        item["positions"] = [dict(position) for position in positions]
    return result
