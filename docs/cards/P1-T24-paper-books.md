---
id: P1-T24
title: PaperExecutor and persistent paper books
milestone: M1.6
release: v0.3.0
status: done
branch: feat/P1-T24-paper-books
depends_on: P1-T12, P1-T22
---

# P1-T24 — PaperExecutor and books

[Task issue #105](https://github.com/lephucchi/vnstratlab/issues/105)

Three independent books use the configured capital, 11,000,000 VND each by default. At scheduled
decision closes, each book uses the latest eligible selection for its source and horizon. Its
strategy allocation becomes a single portfolio target with the S17 benchmark sleeve. A book
remains in cash before its first eligible selection. Targets use features through that close.
A same-day selection recorded during evening processing can guide the next open. A selection
with a later Vietnam creation date cannot change a historical decision.

`PaperExecutor` keeps the `Executor.submit` and `Executor.fills` boundary through `SimExecutor`.
Its journal-driven decisions, action arrivals and fills share `Simulator.step` with the standard
executable path. Orders are simulated locally. The risk layer, ATR stops, lots, fees and
settlement all use the existing engine.

The first `paper advance` pins the execution configuration and engine version. Under a single
SQLite write transaction the command saves each session's bars, observed corporate-action
arrivals and decisions, adds its fills and positions, and writes three daily `book_equity` rows.
On restart it reconstructs the ledger, pending orders and risk state from those saved inputs.
The next advance only adds sessions, so market revisions cannot reprice a saved session. The
synthetic journal uses a separate file. The restart test matches 20 sessions of equity, fills
and holdings in interrupted and uninterrupted runs, including a revision to previously saved
bars. Another test compares simulator and paper executor fills through the shared protocol.

Known limits follow the interim market source. Corporate actions become observable when their
local ingest completes and are eligible for the first pre-open at or after the ex-date when they
are known. Late events preserve the existing entitlement logic. Earlier signal data may be
reconstructed by the source, and the configured calendar governs settlement through data gaps.
Advances are manual via CLI. The recommendation journal, nightly scheduler and Console books
view belong to later cards.
