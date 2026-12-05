# Meta-backtest: short horizon

**SYNTHETIC DATA: results say nothing about the real market.**

Period: 2015-12-25 close to 2020-12-25 close.

| Selector | Annual return | Max drawdown | Sharpe | Avg. traded turnover | Decisions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Gated selector | 2.96% | -8.48% | 0.54 | 6.94% | 261 |
| Equal weight of strategies | -4.17% | -20.03% | -0.93 | 48.36% | 261 |
| Last-window winner | -1.24% | -11.47% | -0.19 | 24.68% | 261 |
| S17 equal-weight stocks | 9.00% | -26.15% | 0.55 | 2.59% | 261 |

The gated selector used trial weights on 0 decisions and the S17 fallback on 261. Unavailable registered trials: 0.

## ADR-004 switching evidence

- One-sided paired block-bootstrap p-value (last-window winner minus gated): 0.9825 (criterion: p < 0.10; not met).
- Max drawdown difference (last-window winner minus gated): -2.99 pp (criterion: at least -1.00 pp; not met).
- Matched periods: 261 (minimum 52; pass).

The switching decision belongs to release gate G3. Historical replay is in-sample by design for trial parameters registered later.

## Method

The current registered trial set is held fixed for this research replay. At each close the selector sees only returns ending by that close. Targets take effect from the next open. The last-window baseline ranks trials by trailing Sharpe using the configured ranking window. If no trial has finite Sharpe, it uses S17 targets.

Each selector starts with the same configured capital and is replayed through the same executable simulator with fees, tax, slippage, lots, and settlement. The three strategy-based books apply the same risk layer; the standalone S17 comparator uses the no-risk-layer benchmark. Drawdown uses daily equity and turnover includes fills caused by selector changes.
