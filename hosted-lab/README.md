# Private Lab pilot

The Worker renders the latest synthetic snapshot for one owner authenticated by Cloudflare Access.
The public GitHub Pages intro can link to the protected Worker URL once it has been verified.

- Set up the Worker's Access policy to allow only the owner's email using One-time PIN. Configure
  `OWNER_EMAIL` as a Worker secret. Keep the R2 bucket private and use the in-process `LAB` binding.
- Set up the `private-lab` Actions environment with bucket-scoped `R2_ACCESS_KEY_ID` and
  `R2_SECRET_ACCESS_KEY` secrets, plus `R2_ENDPOINT` containing only the account endpoint
  (no `/vnstratlab` suffix). Set the repository variable `LAB_PILOT_ENABLED` to `true` after
  verifying Access and the R2 connection. The workflow needs to be on the default branch for its
  16:00 Vietnam schedule to run. Start with `workflow_dispatch` to verify the end-to-end path.
- The runner uses a fresh temporary synthetic store every time and replaces only
  `private-lab/latest.json` after a successful run. The three historical paper books replay a
  declared S17 benchmark policy. The separately displayed lab selection is calculated at the
  snapshot cutoff. This pilot publishes no real market data or personal holdings.

To generate a local snapshot, install the Python project and run
`python tools/build_private_lab.py --output lab.json`. To test the Worker handler without a
Cloudflare account, run `node --test hosted-lab/worker.test.mjs` from the repository root.
