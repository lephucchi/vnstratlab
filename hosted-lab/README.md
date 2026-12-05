# Private Lab pilot

The Worker renders the latest synthetic snapshot for one owner authenticated by Cloudflare Access.
The public GitHub Pages intro can link to the protected Worker URL once it has been verified.

- Set up the Worker's Access policy to allow only the owner's email using One-time PIN. Configure
  `OWNER_EMAIL` as a Worker secret. Keep the R2 bucket private and use the in-process `LAB` binding.
- Set up the `private-lab` Actions environment with bucket-scoped `R2_ACCESS_KEY_ID` and
  `R2_SECRET_ACCESS_KEY` secrets, plus `R2_ENDPOINT` containing only the account endpoint
  (no `/vnstratlab` suffix). Restrict deployments to the default branch. The production workflow
  on that branch checks out a pinned engine revision. Dispatch the production
  workflow to verify the upload and byte-for-byte readback. Confirm the protected
  Worker displays that snapshot, then set the repository variable `LAB_PILOT_ENABLED` to `true`
  to activate the 16:00 Vietnam schedule.
- The runner uses a fresh temporary synthetic store every time and replaces only
  `private-lab/latest.json` after a successful run. The three historical paper books replay a
  declared S17 benchmark policy. The separately displayed lab selection is calculated at the
  snapshot cutoff. The runner only publishes synthetic results.
- Create a separate private Standard R2 bucket named `vnstratlab-portfolios`, bound as
  `PORTFOLIO`. The GitHub Actions token only accesses the synthetic snapshot bucket.
  The owner can record remaining cash and separate purchase lots with trade date and total
  cost. Current price and quantity enable valuation and unrealized P&L. Optional price levels
  drive follow-up labels and optional volumes enable a liquidity estimate. Existing portfolio
  quantities and marks load without inventing missing purchase dates or costs.
- Manual holdings accept HOSE, HNX and UPCoM symbols, including non-bank equities. Inputs are
  supplied by the owner. Automatic market coverage needs a licensed source with historical
  listings, prices, volumes and actions plus execution rules for each supported exchange.

## Real-price signal pilot

`/signals` reads a separate summary for CII and REE from the private portfolio bucket.
The experimental rule watches the previous 20 closing prices and requires more than 1.5×
their average volume to confirm either direction. It is independent of the synthetic engine.
Only the derived summary is kept in R2, and old sessions stop showing an actionable label.

The adapter uses VNDIRECT's Dchart history endpoint, following the general refresh pattern in
[vnindex](https://github.com/tuanpham2004/vnindex/blob/main/app/services/market_updates.py).
A response from that endpoint alone does not establish rights to run an unattended feed.
After confirming those rights and testing the endpoint from Cloudflare, attach a weekday
Cron Trigger after market close (UTC) and set the Worker variable `DCHART_DAILY_ENABLED=true`.
A missing or mismatched session fails the update and leaves the prior report intact.

To generate a local snapshot, install the Python project and run
`python tools/build_private_lab.py --output lab.json`. To test the Worker handler without a
Cloudflare account, run `node --test hosted-lab/worker.test.mjs` from the repository root.
