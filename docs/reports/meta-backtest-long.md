# Meta-backtest: long horizon

**SYNTHETIC DATA: results say nothing about the real market.**

Period: 2016-01-29 close to 2020-12-31 close.

| Selector | Annual return | Max drawdown | Sharpe | Avg. traded turnover | Decisions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gated selector | 3.00% | -7.95% | 0.63 | 10.12% | 59 |
| Equal weight of strategies | 3.68% | -7.76% | 0.66 | 28.14% | 59 |
| Last-window winner | 2.83% | -8.02% | 0.55 | 19.78% | 59 |
| S17 equal-weight stocks | 11.42% | -25.74% | 0.71 | 5.64% | 59 |

The gated selector used trial weights on 0 decisions and the S17 fallback on 59. Unavailable registered trials: 0.

## ADR-004 switching evidence

- One-sided paired block-bootstrap p-value (last-window winner minus gated): 0.5422 (criterion: p < 0.10; not met).
- Max drawdown difference (last-window winner minus gated): -0.07 pp (criterion: at least -1.00 pp; pass).
- Matched periods: 59 (minimum 4; pass).

The switching decision belongs to release gate G3. Historical replay is in-sample by design for trial parameters registered later.

## Method

The current registered trial set is held fixed for this research replay. At each close the selector sees only returns ending by that close. Targets take effect from the next open. The last-window baseline ranks trials by trailing Sharpe using the configured ranking window. If no trial has finite Sharpe, it uses S17 targets.

Each selector starts with the same configured capital and is replayed through the same executable simulator with fees, tax, slippage, lots, and settlement. The three strategy-based books apply the same risk layer; the standalone S17 comparator uses the no-risk-layer benchmark. Drawdown uses daily equity and turnover includes fills caused by selector changes.

**Long-horizon independent decisions:** 59 monthly decisions cover 4 complete non-overlapping 12-month outcomes. This is a calendar coverage count, not a test of statistical independence. The replay rebalances monthly; the proposed 12-tranche execution is not modeled.
