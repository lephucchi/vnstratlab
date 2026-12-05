"""Restart, isolation and point-in-time selection for executable paper portfolios."""

from __future__ import annotations

import shutil
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path

import pandas as pd
import pytest
from typer.testing import CliRunner

from vnstratlab import demo
from vnstratlab.calendar import TradingCalendar
from vnstratlab.cli import app
from vnstratlab.config.models import AppConfig
from vnstratlab.data.pipeline import VN_TZ
from vnstratlab.data.store import MarketStore
from vnstratlab.engine import ENGINE_VERSION, make_params
from vnstratlab.execution.base import Executor
from vnstratlab.execution.paper import PaperExecutor
from vnstratlab.execution.sim import SimExecutor
from vnstratlab.journal import paper as journal
from vnstratlab.lab.selector import Selection
from vnstratlab.lab.store import LabStore
from vnstratlab.lab.trials import store_feature_version
from vnstratlab.paths import AppPaths, get_paths
from vnstratlab.portfolio.paper import _action_publications, advance_paper, paper_status
from vnstratlab.risk import RiskLayer
from vnstratlab.strategies.base import HORIZONS
from vnstratlab.strategies.builtin.s17_equal_weight import S17EqualWeight
from vnstratlab.strategies.registry import make_trial_spec

START = date(2016, 1, 15)  # Friday; the 20 observed sessions include a month-end decision.
END = date(2016, 2, 11)
SPLIT = date(2016, 1, 26)


@pytest.fixture(scope="module")
def seed(tmp_path_factory: pytest.TempPathFactory) -> tuple[AppPaths, AppConfig]:
    paths = get_paths(tmp_path_factory.mktemp("paper-seed"))
    data = demo.new_state(paths.home, date(2015, 10, 1), date(2016, 2, 12))
    demo.stage_ingest(data)
    demo.stage_rebuild(data)
    demo.stage_features(data)
    with MarketStore(paths.synthetic_market_db, "synthetic", read_only=True) as store:
        version = store_feature_version(store)
    trial = make_trial_spec(S17EqualWeight({}, ("short",)), "short", version, ENGINE_VERSION)
    with LabStore(paths.lab_db) as lab:
        lab.register(trial, "paper selection fixture", now=datetime(2016, 1, 1, tzinfo=VN_TZ))
        for horizon in HORIZONS:
            lab.append_selection(
                "synthetic",
                horizon,
                Selection(START),
                now=datetime.combine(START, time(15), tzinfo=VN_TZ),
            )
        lab.append_selection(
            "synthetic",
            "short",
            Selection(START, "selected", weights={trial.trial_id: 0.4}, benchmark_weight=0.6),
            now=datetime.combine(START, time(16), tzinfo=VN_TZ),
        )
        # It advertises an older as-of, but never existed while the sessions were taking place.
        lab.append_selection(
            "synthetic",
            "short",
            Selection(START, "selected", weights={"invalid": 1.0}),
            now=datetime(2016, 2, 15, 16, tzinfo=VN_TZ),
        )
    return paths, data.cfg


def copy_market(seed: AppPaths, destination: AppPaths) -> None:
    destination.data_dir.mkdir(parents=True)
    shutil.copyfile(seed.synthetic_market_db, destination.synthetic_market_db)
    shutil.copyfile(seed.lab_db, destination.lab_db)


def test_twenty_session_restart_and_saved_execution_inputs(
    seed: tuple[AppPaths, AppConfig], tmp_path: Path
) -> None:
    base, cfg = seed
    uninterrupted = get_paths(tmp_path / "uninterrupted")
    restarted = get_paths(tmp_path / "restarted")
    for paths in (uninterrupted, restarted):
        copy_market(base, paths)
    path = journal.paper_journal_path(restarted, "synthetic")
    dry = advance_paper(cfg, restarted, "synthetic", first=START, through=SPLIT, dry_run=True)
    assert dry.sessions_added == 8
    assert not path.exists()
    done = advance_paper(cfg, restarted, "synthetic", first=START, through=SPLIT)
    assert done.sessions_added == dry.sessions_added
    assert {r["book"] for r in done.rows} == set(HORIZONS)
    assert not restarted.journal_db.exists()
    assert paper_status(restarted, "yahoo") == []
    with closing(journal.open_paper_journal(path, read_only=True)) as db:
        assert db.execute("SELECT max(date) FROM paper_sessions").fetchone()[0] == SPLIT.isoformat()
        stored = journal.load_sessions(db)
        assert stored[-1].day == SPLIT
        assert len(stored) > done.sessions_added  # ATR has preceding prices on initial advances.
        ids = {rid for event in stored for rid in event.selections.values()}
        with LabStore(restarted.lab_db, read_only=True) as lab:
            selected = next(
                row
                for row in lab.selection_records("synthetic", SPLIT)
                if row.weights and row.created_at.astimezone(VN_TZ).date() <= SPLIT
            )
        assert ids == {selected.run_id}

    # A correction in DuckDB cannot reprice already journalled paper sessions on restart.
    with MarketStore(restarted.synthetic_market_db, "synthetic") as store:
        store.connection.execute(
            "UPDATE prices_exec SET open=open*0.99, close=close*0.99 WHERE date <= ?", [SPLIT]
        )
    assert advance_paper(cfg, restarted, "synthetic", first=None, through=END).sessions_added == 12
    assert advance_paper(cfg, restarted, "synthetic", first=None, through=END).sessions_added == 0
    assert (
        advance_paper(cfg, uninterrupted, "synthetic", first=START, through=END).sessions_added
        == 20
    )
    with (
        closing(journal.open_paper_journal(path, read_only=True)) as resumed,
        closing(
            journal.open_paper_journal(
                journal.paper_journal_path(uninterrupted, "synthetic"), read_only=True
            )
        ) as fresh,
    ):
        for table in ("book_equity", "paper_fills", "paper_positions"):
            copy = resumed.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall()  # noqa: S608
            expected = fresh.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall()  # noqa: S608
            assert list(map(tuple, copy)) == list(map(tuple, expected))
        assert resumed.execute("SELECT count(*) FROM book_equity").fetchone()[0] == 60
        capital = resumed.execute(
            "SELECT equity FROM book_equity WHERE date = ?", [START.isoformat()]
        )
        assert [r[0] for r in capital.fetchall()] == [11_000_000.0] * 3
        assert resumed.execute("SELECT count(*) FROM paper_fills").fetchone()[0] > 0
    assert paper_status(restarted, "synthetic") == paper_status(uninterrupted, "synthetic")
    changed = cfg.model_copy(update={"risk": cfg.risk.model_copy(update={"max_positions": 2})})
    with pytest.raises(journal.PaperError, match="configuration or source changed"):
        advance_paper(changed, restarted, "synthetic", first=None, through=END)


def test_paper_and_sim_share_execution_protocol(seed: tuple[AppPaths, AppConfig]) -> None:
    from vnstratlab.lab.walkforward import load_inputs

    paths, cfg = seed
    cal = TradingCalendar.from_config(cfg)
    with MarketStore(paths.synthetic_market_db, "synthetic", read_only=True) as store:
        inputs = load_inputs(store, cfg, "synthetic", start=date(2015, 12, 1), end=END)
    params = make_params(cfg, "executable", 11_000_000.0)
    prices = inputs.frame.prices
    sim: Executor = SimExecutor(
        prices, None, cal, params, risk=RiskLayer(cfg.risk), cooldown_sessions=5
    )
    paper: Executor = PaperExecutor(
        prices,
        {},
        cal,
        params,
        risk=RiskLayer(cfg.risk),
        cooldown_sessions=5,
        targets={},
    )
    orders = pd.DataFrame({"ticker": ["ACB"], "side": ["buy"], "qty": [100]})
    for executor in (sim, paper):
        executor.fills(START.isoformat())
    pd.testing.assert_frame_equal(sim.submit(orders), paper.submit(orders))
    fills = paper.fills("2016-01-18")
    assert not fills.empty
    pd.testing.assert_frame_equal(sim.fills("2016-01-18"), fills)


def test_cli_paper_status_and_dry_run(
    seed: tuple[AppPaths, AppConfig], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = get_paths(tmp_path / "cli-books")
    copy_market(seed[0], paths)
    monkeypatch.setenv("APP_HOME", str(paths.home))
    args = ["paper", "advance", "--source", "synthetic", "--from", str(START), "--to", str(SPLIT)]
    runner = CliRunner()
    dry = runner.invoke(app, [*args, "--dry-run"])
    assert dry.exit_code == 0, (dry.output, dry.exception)
    assert "would record 8 new paper session(s)" in dry.output
    assert not journal.paper_journal_path(paths, "synthetic").exists()
    advance = runner.invoke(app, args)
    assert advance.exit_code == 0, (advance.output, advance.exception)
    status = runner.invoke(app, ["paper", "status", "--source", "synthetic"])
    assert status.exit_code == 0, (status.output, status.exception)
    assert "SYNTHETIC DATA" in status.output
    assert "short 2016-01-26" in status.output


def test_action_ingest_time_is_naive_utc_in_market_store(tmp_path: Path) -> None:
    with MarketStore(tmp_path / "market.duckdb", "real") as store:
        store.connection.execute(
            "INSERT INTO corporate_actions "
            "(ticker, ex_date, type, ratio_or_amount, source, run_id) "
            "VALUES ('ACB', '2016-01-15', 'cash', 400, 'yahoo', 'fixture')"
        )
        store.connection.execute(
            "INSERT INTO ingest_runs (run_id, source, started_at, finished_at) "
            "VALUES ('fixture', 'yahoo', '2016-01-18 02:30:00', '2016-01-18 03:00:00')"
        )
        observed = _action_publications(store, "yahoo")[("ACB", "2016-01-15", "cash")]
    assert observed == datetime(2016, 1, 18, 10, tzinfo=VN_TZ)


def test_resumed_dividend_uses_saved_price_basis_when_ticker_stops_trading(tmp_path: Path) -> None:
    from vnstratlab.config.loader import load_config

    first, split, through = date(2016, 1, 15), date(2016, 1, 22), date(2016, 1, 25)
    uninterrupted = get_paths(tmp_path / "uninterrupted")
    restarted = get_paths(tmp_path / "restarted")
    cfg = load_config(uninterrupted.home)
    # Made-up split-adjusted feed data. ACB halts before its reconstructed dividends arrive.
    bars, features = [], []
    for i, tick in enumerate(pd.bdate_range("2015-12-14", "2016-01-29")):
        day = tick.date()
        price = 20_000 + 10 * i
        for ticker in ("ACB", "BID"):
            if ticker == "ACB" and day > date(2016, 1, 21):
                continue
            bars.append(
                (
                    ticker,
                    day,
                    "yahoo",
                    price,
                    price + 200,
                    price - 200,
                    price,
                    100_000,
                    price,
                    25_000,
                    15_000,
                    "exec_reconstructed",
                    1.0,
                )
            )
            features.append((ticker, day, "synthetic-fixture-version"))
    with MarketStore(uninterrupted.market_db, "real") as store:
        db = store.connection
        db.executemany(
            "INSERT INTO prices_exec VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", bars
        )
        db.execute(
            "CREATE TABLE features_daily (ticker VARCHAR, date DATE, feature_version VARCHAR)"
        )
        db.executemany("INSERT INTO features_daily VALUES (?, ?, ?)", features)
        db.execute(
            "INSERT INTO ingest_runs (run_id, source, finished_at) "
            "VALUES ('fixture', 'yahoo', '2016-01-22 09:00:00')"
        )
        db.execute("INSERT INTO store_meta VALUES ('rebuilt_through_run:yahoo', 'fixture')")
        db.execute(
            "INSERT INTO corporate_actions "
            "(ticker, ex_date, type, ratio_or_amount, source, run_id) VALUES "
            "('ACB', '2016-01-20', 'cash', 400, 'yahoo', 'fixture'), "
            "('ACB', '2016-01-21', 'stock', 0.5, 'yahoo', 'fixture')"
        )
    with LabStore(uninterrupted.lab_db) as lab:
        lab.append_selection(
            "yahoo",
            "short",
            Selection(first),
            now=datetime.combine(first, time(16), tzinfo=VN_TZ),
        )
    restarted.data_dir.mkdir(parents=True)
    shutil.copyfile(uninterrupted.market_db, restarted.market_db)
    shutil.copyfile(uninterrupted.lab_db, restarted.lab_db)

    expected = advance_paper(cfg, uninterrupted, "yahoo", first=first, through=through)
    advance_paper(cfg, restarted, "yahoo", first=first, through=split)
    resumed = advance_paper(cfg, restarted, "yahoo", first=None, through=through)

    short = next(row for row in resumed.rows if row["book"] == "short")
    assert short["cash_pending"] == pytest.approx(137 * 600)
    assert resumed.rows == expected.rows
