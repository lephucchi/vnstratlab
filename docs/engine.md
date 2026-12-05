# Engine specification

> **Status: design.** Nothing in this page runs yet. It specifies what cards P1-T10 (features),
> P1-T11 (simulator), P1-T12 (risk), P1-T13 (strategy registry), P1-T20–T23 (lab) must build.
> Engine refinements are in [ADR-003](adr/ADR-003-engine-architecture.md) (accepted in part).
> Strategy rules are in [strategies.md](strategies.md).
>
> **Config keys and table columns not yet in `defaults.yaml`, `hose.yaml` or plan §5.5** (e.g.
> `engine.*`, `cash_proceeds_offset`, `rights_policy`, `cash_dividend_pay_lag_days`,
> `risk.stop_cooldown_sessions`, `corporate_actions.pay_date` and `listing_date`) come from
> ADR-003, **accepted in part on 2026-11-18**. They become real when the owning card adds them
> (P1-T11 for the engine keys); proposals 2 (fast path) and 5 (effective trials) are deferred.

The engine turns **target weights** produced by strategies into **simulated orders, fills,
positions and returns** under HOSE rules. The same engine serves backtests, the lab, paper
books, meta-backtests and stress tests (plan D11). Only the `Executor` and a few mode flags
differ.

**Diagrams.** All figures for this page (layers, data to orders, two clocks, session loop,
order lifecycle, one portfolio, lab selection, modes, build order) are in one HTML page:
[engine-architecture.html](diagrams/engine-architecture.html).

<iframe src="../diagrams/engine-architecture.html" title="Engine architecture diagrams" loading="lazy" style="width:100%;height:880px;border:1px solid #d9d9d9;border-radius:12px;"></iframe>

---

## 1. Layers

```
┌────────────── interfaces ──────────────┐  cli.py · app/ (FastAPI) · web/
│                                         │
├────────────── application ─────────────┤  lab/ (walk-forward, gates, selection, meta-backtest,
│                                         │  stress) · daily orchestration · journal writers
├────────────── domain core (pure) ──────┤  engine/ (rules, costs, ledger, event loop)
│  no I/O, no network, no DuckDB          │  strategies/ · risk/ · features/ (computation only)
├────────────── infrastructure ──────────┤  data/ (sources, storage) · journal/ (SQLite)
│                                         │  notify/ · news/
└─────────────────────────────────────────┘
```

**Dependency rule:** the domain core imports nothing from infrastructure or interfaces. It
receives plain arrays / DataFrames and returns plain results. This keeps the engine fast,
deterministic and testable without databases. The data boundary is enforced today by
`tests/test_data_boundary.py` (P1-T36); a full import-linter contract in CI is proposed in
ADR-003 §1.

## 2. Inputs

| Input | Source table | Used for | Price basis |
|---|---|---|---|
| Raw OHLCV, `ref_price`, ceiling, floor | `prices_daily` | **Execution**: fills, limits, ticks, lots, valuation | Raw |
| Adjusted OHLCV | `prices_adjusted` | **Signals and features** only | Adjusted |
| Corporate actions | `corporate_actions` | Applied to **holdings** (shares, cash) | — |
| Features | `features_daily` (point-in-time) | Strategy input | Adjusted |
| Universe membership | `universe_membership` | Tradable set per date | — |
| Market rules, costs | `config/markets/*.yaml`, `defaults.yaml` | Rules | — |

**Why two price bases.** Ceiling/floor, tick size and lot value are defined on the raw traded
price. Simulating fills on adjusted prices breaks the limit check (an adjusted open can sit
below a raw ceiling that was actually hit), the tick grid and the cash needed per lot.
Signals use adjusted prices so that a dividend does not look like a crash.

Corporate actions are applied to the simulated portfolio on the ex-date:

| Action | Effect on holdings | Status |
|---|---|---|
| Cash dividend | Cash receivable booked at ex-date; becomes available on the payment date (`corporate_actions.pay_date`, fallback config `cash_dividend_pay_lag_days`) | [VERIFY] lag |
| Stock dividend / bonus shares | `shares += floor(shares × ratio)`; new shares sellable from the listing date (fallback config lag) | [VERIFY] lag |
| Rights issue | Not exercised by default (`rights_policy: ignore`); the position's value drop is real and recorded | Policy |

### Phase 1 data constraints (ADR-007)

The interim Yahoo source has **no raw series** (GAP-01) and **no exchange limits** (GAP-02).
Until a raw source closes those gaps, the engine runs on Yahoo rows as follows:

Let `F(t) = Π (1 + ratio_e)` over the stored stock events `e` of the ticker with `ex_date > t`
(ratio = bonus fraction, P1-T37 convention). P1-T06 builds the execution series from it; P1-T11
only consumes it (`price_basis = exec_reconstructed`) and refuses `split_adjusted` input.

| Topic | Yahoo rows (`price_basis = split_adjusted`) | Phase 1 handling |
|---|---|---|
| Execution prices | Split-adjusted; prices before a stock dividend / bonus issue are divided by `1 + ratio` | **P1-T06 reconstructs** `exec(t) = adjusted(t) × F(t)` for open/high/low/close, rounded to the **nearest** tick and clipped to [floor, ceiling] (as the synthetic generator does); volume is divided by `F(t)` (if Yahoo scales volume, open question in the Yahoo review). Lot cost and cash per lot are then close to raw |
| `ref_price`, `ceiling`, `floor` | Derived at ingest from the previous split-adjusted close (`derived_limits = true`) | P1-T06 recomputes them in day t's share basis: `ref(t) = round_down_to_tick(adj_close(t−1) × F(t))`, which equals the previous raw close on normal days and the theoretical ex-price `prev / (1 + ratio)` on a stock ex-date (same convention as the synthetic `ex_price`). On a **cash** ex-date Yahoo's close is not cash-adjusted, so `ref` stays at the previous close instead of `prev − dividend`; this residual stays under GAP-02. Ceiling/floor follow from the HOSE rules. Logging `derived_limits` in `order_events` is a follow-up proposal, not part of P1-T11 |
| Stock dividend / bonus shares | Yahoo rescales all earlier history; P1-T37 refetches the ticker's full history when it sees a new event (GAP-08), so the store stays in one scale | Applied to **holdings as for raw rows** (`shares += floor(shares × ratio)`). The loop applies every not-yet-applied action with `ex_date ≤ t` (idempotent, tracked per book), so an event that Yahoo publishes a few days after its ex-date is still applied once to a paper book |
| Cash dividend | Not in `Close` (P1-T37 reads Yahoo with `auto_adjust=False`) | Booked to cash as for raw rows, with the amount `amount × F(ex_date)`: Yahoo's dividend amounts are split-adjusted (verified, data-source-yahoo.md §5; `DIVIDENDS_SPLIT_ADJUSTED = True`, `split_adjusted` sources only) |
| `prices_adjusted` (P1-T06, built) | — | For signals: split factors are **never re-applied** to `split_adjusted` rows (already split-continuous); cash-dividend adjustment still applies (ADR-007 §5) |
| Preconditions | Reconstruction is only as good as the stored stock events (GAP-06); P1-T37 drops reverse splits (factor ≤ 1) | P1-T06 adds a scale-discontinuity check: on each stock ex-date the stored open is compared with the previous good close in the same basis (`close[p] × F[j]`; the stored ratio cancels), with the tolerance stated by P1-T06. A ticker that fails is flagged and excluded from execution until fixed, and every exclusion is counted in run outputs (survivorship). Reverse splits that P1-T37 drops cannot be detected this way (GAP-06). P1-T06b classifies a failing event first: up to 2 out-of-scale sessions followed by a return are omitted as `scale_outlier_row` (ticker kept); a persistent step by the stored ratio marks the event suspect (`scale_step_before`: rows through the ex-date excluded, the event is never applied to holdings); only the rest excludes the ticker. Rows up to and including the last out-of-band session that is followed by 60 in-band sessions are excluded as `non_hose_history` (GAP-04), provided that session belongs to a cluster (at least 10 out-of-band sessions in the trailing 250; P1-T06d, owner-approved 2026-11-21; an up-and-back spike counts once, and only a clustered session interrupts the in-band run); isolated out-of-band sessions never cut history. Rows that repeat the previous session's open, high, low, close and volume (volume > 0) are omitted as `duplicate_session` (GAP-07). A persistent step also covers an ex-date open between the old and the stepped level (not past it by more than the tolerance; P1-T06e). P1-T06 stores them in `prices_exec` (key ticker, date, source), exclusions in `exec_exclusions`. The check is a single-scale / discontinuity check (`scale_discontinuity`): the stored ratios cancel, so it reduces to `|open / previous close − 1| ≤ price limit + 1 %` (8 %) at the first good session after each stock ex-date; it detects a store not in one scale, not a wrong ratio the source applied consistently. **Use of the two series:** `prices_adjusted` is for scale-invariant signals only (returns, ratios, normalised indicators); level and liquidity features use `prices_exec` (point-in-time, raw-like); features are recomputed when `adj_version` changes and never mixed across versions |
| Synthetic rows (`price_basis = synthetic`) | Raw-like, on the tick grid, with exact limits | Engine rule tests (§14) run on synthetic data, where every rule is exact |

Hand-computed engine tests therefore always use the synthetic market; real-data runs are for
research and are never evidence for the rule tests.


## 3. Two clocks

The engine runs on **every trading session** (daily clock). Strategies are called only on
**decision days** of their horizon (decision clock).

| Clock | Runs | Does |
|---|---|---|
| Daily | Every session | Corporate actions, settlement, pending orders, fills, stops, mark-to-market, circuit breaker, equity |
| Decision | Short: last session of the week · Medium: last session of the month (one of 3 tranches) · Long: last session of the month (one of 12 tranches, proposed in ADR-005) | Strategy weights → selection → risk layer → new target → orders |

## 4. Session loop

For each session `t` (all orders are generated at a close and filled at the **next open**):

```
1. PRE-OPEN (t)
   a. apply every not-yet-applied corporate action with ex_date <= t (idempotent per book)
   b. release settled shares  (bought at t - offset → sellable at t)
   c. release cash            (dividends paid, sale proceeds after cash_proceeds_offset)

2. OPEN (t) — fill orders created at close of t-1
   for each pending order, sells first, then buys:
     - universe check   (ticker tradable on t)
     - limit check      buy blocked if open >= ceiling; sell blocked if open <= floor
     - settlement check sell only shares sellable at t
     - cash check       buy only up to available cash after costs
     - quantity         round lots; remainder as odd lot if allowed (odd-lot slippage)
     - price            fill = open × (1 ± slippage)
     - costs            fee on both sides; sales tax on sells (even at a loss)
     - unfilled part    → order lifecycle policy (§6)

3. CLOSE (t)
   a. mark to market on raw close
   b. daily risk: ATR stop hit on close → sell order for t+1 (§7)
   c. circuit breaker: equity <= peak × (1 - dd) → block new buys, alert
   d. record equity, positions, cash, costs

4. DECISION (only if t is a decision day of the book's horizon)
   a. features with date <= t
   b. per strategy: target_weights(features, t)
   c. combine strategies with the lab's current weights (§9)
   d. risk layer: sizing, max positions, max weight, vol scaling, cooldowns
   e. target quantities from target weights × equity (raw close, lot-aware)
   f. orders = target - current, skipping changes below rebalance_threshold_pct
   g. orders become pending for t+1
```

Sells are filled before buys within a session; whether a buy may use **same-session** sale
proceeds is the config key `cash_proceeds_offset` (§8).

## 5. Fill rules (hand-computed tests required)

| Rule | Config key | Example test |
|---|---|---|
| Earliest sell after buy | `earliest_sell_session_offset` (default 3, [VERIFY]) | Buy fills Monday open; sell signal Tuesday close → sell fills Thursday open at the earliest |
| Ceiling open blocks buy | `price_limit_pct` | `ref=50,000`, open at ceiling `53,500` → no buy fill |
| Floor open blocks sell | `price_limit_pct` | open at floor → no sell fill; stop stays pending |
| Round lot | `round_lot` | 11,000,000 VND, price 52,700 → max 2 round lots (10,540,000 + costs), not 3 |
| Odd lot | `odd_lot` | Target 150 shares → 100 round + 50 odd lot with odd-lot slippage |
| Tick grid | `tick_sizes` | Limit price 49,973 → 49,950 (buy, round down); 52,730 → 52,800 (sell, round up) |
| Fees | `brokerage_fee_pct` | Both sides |
| Sales tax | `sales_tax_pct` | Sell at a loss still pays 0.1% |
| Slippage | `slippage_pct.round_lot / odd_lot` | Buy fill = open × 1.001 |

The simulator fills at the open (ATO-like). Tick rounding applies to **recommended limit
prices** shown to the user (entry zone, stop), not to simulated open fills.

## 6. Order lifecycle

When an order cannot be (fully) filled at `t`:

| Situation | Config key | Default | Rationale |
|---|---|---|---|
| Buy blocked (ceiling, cash) | `engine.unfilled_buy` | `cancel` | A missed entry is not chased; the next decision re-evaluates |
| Sell blocked (floor) | `engine.unfilled_sell` | `carry` | Exits must eventually happen |
| Sell before shares are sellable | `engine.unsettled_sell` | `queue_until_sellable` | Settlement is a hard rule |
| Carry limit | `engine.max_carry_sessions` | 5 | Then cancel and log `stale_order` |

Every blocked or carried order is written to an `order_events` log with its reason; lab
reports show how often each rule bound.

## 7. Stops and the decision clock

- ATR stop: `stop = entry_price - atr_stop_multiple × ATR14(at entry)`, checked on each close.
- **Stop before shares are sellable:** the sell order is queued until the first sellable
  session (§6), logged as `stop_pending_settlement`. The loss is real; the test asserts it.
- **Stop and rebalance on the same day:** the stop wins. The stopped ticker enters a cooldown
  (`risk.stop_cooldown_sessions`, default = one decision period) during which the risk layer
  will not re-buy it.
- **Implementation (P1-T12).** The entry is kept per fill (lot): price = fill price (slippage
  included), ATR = ATR14 at the close before the fill (Wilder, `vnstratlab.risk.atr`). The
  position entry is the share-weighted average over lots; a sale shrinks all lots pro rata
  (average price and ATR stay), so a later add averages against the shares really held. A
  position without a defined ATR (fewer than 14 sessions of history) has no stop. A stop turns
  the pending (or a new) sell for that ticker into a full exit that survives later decisions
  until filled, and cancels that ticker's pending buys ("stop triggered"); if the exit is
  cancelled by the unfilled-sell policy the stop fires again at the next close.
- **Stock / bonus ex-dates.** On the ex-date lots bought before it are rescaled to the
  post-event basis (shares x (1 + ratio), price and ATR / (1 + ratio)); a late-applied action
  leaves lots bought on or after the ex-date untouched. In the ATR series the previous close and
  the accumulated ATR are divided by (1 + ratio) on the ex-date row (`atr()` stays pure and takes
  the factors as `ex_factor`), so the mechanical drop is not counted as volatility. Actions added
  later through `add_actions` update the factors and recompute that ticker's ATR series; the
  latest ATR read and the ATR of lots bought on or after the ex-date are rebased when the action
  is applied (a read from before the ex-date, including the one a fill at the ex-date open uses,
  is divided by 1 + ratio; later reads are re-taken from the recomputed series), so from the apply session on the ATR state equals a run that knew the action up
  front. Reads and stops of earlier sessions are not rewritten (no lookahead): a run that learns
  an action after its ex-date still carries what happened in between.
- **Lots and the ledger.** A sale shrinks lots to the ledger's remaining shares, so lot totals
  never drift after floored bonuses or late credits. Shares added without a lot (a late bonus on
  shares sold since the ex-date) get a lot with entry price = the
  ticker's last close before the apply session (execution basis) and ATR = the current ATR (the
  lot remembers that session as its ATR read, so later late actions re-read the same session).
- **Cooldown** (owner-confirmed 2026-11-19, "follow best practice"). `stop_cooldown_sessions`
  is `null` in `defaults.yaml`, meaning "one decision period of the book's horizon"; the caller resolves it to sessions (`run_simulation(...,
  cooldown_sessions=n)`, `n >= 1`) and the run fails if neither is given. The cooldown starts
  at the session the stop exit completes (its last fill, which can be later than the trigger
  because of settlement or floor blocks): decisions at that session and the following `n - 1`
  are blocked. While the exit is pending the ticker is also blocked. Buy orders of a ticker in
  cooldown are refused at resolution ("stop cooldown"). The layer keeps an existing holding at
  its current weight, never increases it.
- **Circuit breaker** (owner decision 2026-11-26, replaces the stateless rule; `ENGINE_VERSION`
  `engine-v2`). The old rule never turned off once the book was in cash (equity is flat), which
  is why the re-arm runs on a shadow book. `dd` = `circuit_breaker_drawdown_pct`.
  1. **Trigger.** At a close, if the breaker is off and `equity <= peak x (1 - dd)` (`peak` =
     running maximum of closing equity, starting at the initial capital) the breaker turns **on**
     and `trigger_peak = peak`.
  2. **Shadow equity while on.** From the trigger close, `shadow` is a frictionless, fractional
     paper book. It starts at the actual equity at the trigger close, holding the shares the
     book holds then. On every decision day it moves, at that close and without costs, lots or
     settlement, to the **pre-breaker target weights**: what the risk layer returns for the same
     inputs with the breaker ignored (cooldown, sizing, caps and vol scaling still apply; a
     stop-triggered exit does not take the shadow out). It is marked at each close with the
     engine's own marks (execution-basis closes, last close for a suspended ticker). Stock
     actions scale its shares and cash dividends credit its cash at the ex-date, as the
     engine's equity counts a receivable. It measures whether the strategy recovered, not the
     book.
  3. **Re-arm** (owner decision 2026-11-26: re-arm at full shadow recovery and >= one decision
     period; hysteresis). At a close, if on, `shadow >= trigger_peak` (full recovery to the peak
     at the trigger, not `trigger_peak x (1 - dd)`) **and** at least one decision period has
     passed since the trigger close (sessions elapsed >= the resolved stop cooldown, i.e.
     `risk.stop_cooldown_sessions` if set, else the caller's `cooldown_sessions`: 5 short, 21
     medium and long in the demo and walk-forward), the breaker turns **off** and `peak` is
     **reset to the current actual equity** (otherwise the cash book, still below the old
     threshold, would re-trigger at once). The `circuit_breaker_off` event detail carries
     shadow, trigger peak, equity and the new peak.
  4. **While on**, no weight may exceed its held weight (sells and exits pass) and pending buys
     are cancelled.
- Time exits (short horizon): positions are re-decided every decision day; no extra rule.

## 8. Cash ledger

| Bucket | Meaning |
|---|---|
| `cash_available` | Can be used for buys now |
| `cash_pending` | Sale proceeds or dividends not yet usable |
| `cash_reserved` | Earmarked by pending buy orders (incl. costs) |
| Buying power | `cash_available - cash_reserved` |

`cash_proceeds_offset` (sessions after the sell fill until proceeds are usable) is a
**[VERIFY]** key (proposed for `hose.yaml`, ADR-003 §9). Ideal mode uses 0 (no friction);
executable mode uses the conservative value the owner sets in `hose.yaml`. Brokers may offer advances on
sale proceeds; the engine never assumes them.

## 9. From strategies to one portfolio

```
strategies S_i  ──target weights w_i(ticker)──►  combine: W(ticker) = Σ_i  α_i · w_i(ticker)
                                                  α_i = lab selection weights (MCS + shrunk Hedge)
                                                  W empty or lab says hold_benchmark → 1/N
                                                        │
                                                        ▼
                                                  risk layer → quantities → orders
```

- Combination happens on **weights**, then once through the risk layer, so the book trades
  one netted portfolio (no strategy buys what another sells).
- `consensus(ticker)` = number of selected strategies holding it; shown on the recommendation.

## 10. Modes: ideal and executable

One engine, three switches:

| Switch | Ideal | Executable |
|---|---|---|
| `lots` | off (fractional shares) | on |
| `capital_vnd` | very large | book capital (default 11,000,000) |
| `costs` | on | on |
| `limits_and_settlement` | on | on |
| proceeds offset | 0 | `cash_proceeds_offset` (3, [VERIFY]) |

Property test (must hold for random synthetic data): with `lots=off`, capital = `ideal_capital_vnd`
and weights low enough that cash never binds, executable returns equal ideal returns to 1e-10
(the proceeds offset differs, so equality is undefined when cash binds).

**Speed.** The lab's heavy loop (all trials × all periods × bootstrap) needs ideal returns
only. Paper books, meta-backtests and stress tests run executable mode. A vectorised fast path
for ideal mode is **deferred** (ADR-003 §2): it may be added only after benchmarks show a need
and the owner accepts it, behind a CI property test proving it equals the event loop.

## 11. Outputs per run

| Output | Grain | Used by |
|---|---|---|
| `returns` (ideal, executable) | per session and per period | Lab, reports |
| `positions` | per session × ticker | Dashboard, journal |
| `trades` | per fill: qty, price, fee, tax, slippage, lot type | Cost analysis |
| `order_events` | per blocked/carried/cancelled order + reason | Realism analysis |
| `equity` | per session: cash buckets, positions value | Books, circuit breaker |
| `risk_events` (only with a risk layer) | per `stop_triggered` (ticker) and `circuit_breaker_on` / `circuit_breaker_off` | Realism analysis, alerts (P1-T29) |
| `run_manifest` | per run | Reproducibility (§13) |

## 12. Walk-forward and the lab

| Horizon | Period | Typical rebalance | Min OOS periods (gate 1) |
|---|---|---|---|
| Short | 1 week | Weekly | 52 |
| Medium | 1 month (3 tranches) | Monthly, one tranche | 24 |
| Long | 1 month (12 tranches, ADR-005) | Monthly, one tranche | 24 (proposed, ADR-005) |

1. **Register** every (strategy, params) as a trial before running (`trial_registry`).
2. **Walk forward:** at each period end `p`, strategies see data `< p` only; fitted components
   (S07/S16 only) use purge and embargo equal to the label length.
3. **OOS returns** per trial per period → `oos_returns` (ideal and executable).
4. **Selection cycle** on a decision day (plan Appendix B): gate 1 (DSR ≥ 0.95, PBO ≤ 0.5,
   min periods) → gate 2 (SPA vs. equal weight, α = 0.10) → MCS (α = 0.10) → Hedge weights
   shrunk toward equal weight, capped. Nothing passes → `hold_benchmark`.
5. **Meta-backtest** runs steps 1–4 historically as if live, against equal weight of
   strategies, last winner and S17.

### Trial identity

`trial_id = hash(strategy_id, params, strategy_code_hash, feature_version, engine_version)`.
A code change with unchanged params is a **new trial** (ADR-003 §3); otherwise edits would
silently reuse an old trial and escape the DSR count.

Implementation (P1-T13): `vnstratlab.strategies.registry.compute_trial_id` and `vnstratlab.lab.trials.TrialRegistry`. `strategy_code_hash` is the SHA-256 of the strategy's source module (line endings normalised); `params` is canonical JSON (sorted keys, no whitespace); `engine_version` is `vnstratlab.engine.ENGINE_VERSION` (bump on any change that alters fills, costs or ledger results). The **horizon is part of the identity** (a horizon is a different rebalance period and return series, so a strategy on two horizons is two trials for the DSR count). The id is the first 16 hex characters of the SHA-256 over these parts. `TrialRegistry` is append-only and `ensure_trial` raises `UnregisteredTrialError` for a trial that was not registered first (`vnstratlab lab register`, `vnstratlab lab trials`).

### In-sample by design

Parameters registered in 2026 were chosen with 2015–2026 history in view, so that history is
not truly out-of-sample for them. Lab reports always split performance at
`trial_registry.registered_at`:

| Window | Label | Weight in decisions |
|---|---|---|
| Before `registered_at` | *historical walk-forward (in-sample by design)* | Gates and selection |
| After `registered_at` | *forward (true OOS)* | Reported separately; G3 compares the two |

### As implemented (P1-T20)

`vnstratlab.lab.walkforward` and `vnstratlab backtest` (also the `backtest_all` pipeline).

- **Registered first:** `run_trial` calls `ensure_trial` before any strategy code; `run_backtest`
  checks every selected trial before running any, and registers the missing ones only with
  `register=True` (`backtest --register`).
- **Decision slices:** the same helper as `demo` (`demo.decision_targets`): feature rows dated
  `<= d`, last `lookback_sessions` sessions, through `BaseStrategy.target_weights` (`asof_guard`).
  Features are past-looking by construction, so no "tomorrow's return" signal can be built from the
  runner's inputs. The first decision day follows `WARMUP_SESSIONS` (250, the longest feature
  window) feature sessions unless `start` is given.
- **Periods:** decision days of the horizon; the return stored for `period_end = d'` is the
  compounded session return from the close of the previous decision day `d` to the close of `d'`
  (orders decided at the close of `d`, filled at the next open). The stretch before the first
  decision day and after the last one is dropped. Per-period turnover is the sum of session
  turnover over the period.
- **Modes:** `ideal` (fractional shares, `engine.ideal_capital_vnd`, costs on, no risk layer, as in
  section 10) and `executable` (the horizon book's capital, lots and odd lots on, `RiskLayer`,
  cooldown of one decision period in sessions, as in `demo`). Ideal equals the frictionless
  equal-weight book only while cash does not bind (a fill at a higher open than the sizing close
  is cash-limited when the weights sum to 1).
- **Storage:** `lab.duckdb` table `oos_returns(trial_id, horizon, mode, period_end, ret, turnover,
  source, feature_version, engine_version, run_id, computed_at, in_sample_by_design)`, primary key
  `(trial_id, mode, period_end, source)`; a re-run replaces the trial's rows for that mode and
  source. `in_sample_by_design = period_end <= the Vietnam date of registered_at` (a period ending
  on the registration day counts as historical).
- **Summary:** per trial, mode and segment (historical / forward): periods, CAGR, volatility,
  Sharpe, max drawdown, mean turnover of traded periods; `lab.metrics` formulas with 52 periods a
  year for short and 12 for medium and long. CAGR counts one period per stored decision period:
  a decision day skipped because it is not a session still counts as one period, so a series
  with gaps is annualised as if it had none.
- **Trials:** `backtest --all` / `--strategy` run the registry records of the current
  `feature_version` and `ENGINE_VERSION` (not the config), rebuilt from id, params and horizon
  with the code hash checked; a record that cannot be rebuilt is reported as not runnable, never
  skipped silently. The summary shows only trials of the current versions.
- **Fitted components:** none yet. `fit_cutoff(sessions, d, label_sessions, embargo)` is the hook
  for S07 / S16 (P1-T31): the last session whose label is known on `d`, minus the embargo.
- **Source label:** `synthetic` results are labelled `SYNTHETIC DATA`; others carry the Yahoo /
  GAP-13 survivorship note.

### As implemented (P1-T21)

`vnstratlab.lab.stats`, `vnstratlab lab stats [--horizon H] [--source S] [--mode M]`, the
`lab_stats` task of `backtest_all` (after `backtest`, preferring executable if both modes run) and
`GET /api/lab/stats?horizon=&source=&mode=`.

- **Sharpe** is per period (not annualised): mean / sample std (ddof 1), NaN when std is 0 or
  there are fewer than 2 periods. Skewness (gamma3) and **non-excess** kurtosis (gamma4, a normal
  is 3; scipy's default is excess) use the population moment estimators.
- **DSR** is plan Appendix C (Bailey & Lopez de Prado, 2014): `SR0 = sqrt(V)((1-g)Phi^-1(1-1/N) +
  g Phi^-1(1-1/(N e)))`, `DSR = Phi((SR-SR0) sqrt(T-1) / sqrt(1 - g3 SR + (g4-1)/4 SR^2))`.
  N = 1 or V = 0 gives SR0 = 0 (the PSR); a non-positive radicand gives NaN with a reason.
  The tests reproduce the paper's worked example (SR0 = 0.1132, DSR = 0.9004) from memory, since
  the paper was not reachable offline.
- **N and V:** N counts **every** registered trial of the horizon at the current feature and
  engine version, including trials with no or too few periods; V is the sample variance (ddof 1)
  of the finite historical Sharpe ratios of those trials.
- **PBO** is CSCV (Bailey, Borwein, Lopez de Prado & Zhu, 2015) with `s = 16` contiguous blocks
  and all C(16, 8) = 12,870 splits (a seeded sample above 20,000 splits, `lab.seed`). The best
  in-sample Sharpe is picked; omega = rank / (N + 1) out-of-sample; PBO = share of logit <= 0. The
  matrix holds the trials with at least `min_periods` historical periods, aligned on the
  `period_end` they all share; fewer than 2 such trials or fewer common rows than blocks gives NaN.
  With an odd number of trials, the median rank maps to omega = 0.5 and lambda = 0. Average
  ranks from ties can also map to the median. These splits count toward PBO under the
  `lambda <= 0` convention. The effect can push PBO above 0.5 for small pools even under noise.
  `pbo_zero_fraction` (CLI `PBO L=0`) reports the fraction of evaluated splits at the median.
  Both fields are repeated on each historical row and are missing when CSCV has no valid splits.
- **Segments:** DSR, PBO and the gate-1 verdicts use the historical (in-sample by design) segment;
  the forward segment row reports periods, Sharpe, skew and kurtosis only.
- **Storage:** `lab.duckdb` table `trial_stats(trial_id, horizon, mode, source, segment, periods,
  sr, skew, kurt, dsr, n_trials, var_sr, pbo, computed_at, feature_version, engine_version,
  pbo_zero_fraction)`,
  replaced per (source, horizon, mode). The CLI and the endpoint add `periods_ok`, `dsr_ok`,
  `pbo_ok` (periods >= `min_periods`, DSR >= `dsr_min`, PBO <= `pbo_max`; `lab.gate1`, read only).
  Older stored results give a missing `pbo_zero_fraction` until the statistics for that mode
  are recomputed. The diagnostic does not change the PBO threshold used by P1-T22.

## 13. Reproducibility

Every run writes a `run_manifest`: run id, command, package version, git commit,
`engine_version`, resolved config hash (and the resolved config itself), data snapshot
(`max(ingested_at)` per table), seeds, trial ids. Same manifest inputs → same outputs; a test
replays a fixture run and compares hashes.

## 14. Test plan (minimum)

| Area | Cases |
|---|---|
| Settlement | buy Mon → earliest sell Thu; stop before sellable queued; sell proceeds offset |
| Limits | ceiling-open buy blocked; floor-open sell carried; carry expiry |
| Lots | 52,700 VND × 3 lots unaffordable; odd-lot remainder; odd lots off |
| Ticks | each tick band boundary, both rounding directions |
| Costs | fee both sides; tax on loss; odd-lot slippage |
| Corporate actions | 10% stock dividend (shares, no artificial gap in signals); cash dividend receivable → available; (P1-T06 test, not engine) on `split_adjusted` rows the reconstructed execution price equals the raw price (synthetic round trip: raw → Yahoo-style scaling → reconstruction); (engine) a book holding across a 10% stock dividend keeps its equity within one tick (1,000 sh × 50,000 = 50,000,000 before; 1,100 sh × 45,450 = 49,995,000 after, the ex-price rounded down to the tick) with no −ratio step in signals; an action published after its ex-date is applied once |
| Modes | executable == ideal with lots off and infinite capital (property test) |
| Lookahead | strategy that peeks at `t+1` is impossible (features truncated) and detected |
| Determinism | same manifest → identical outputs |
| Combination | two strategies with opposite targets net out; consensus counts |
