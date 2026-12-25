# scan-clock

A small Cloudflare Worker that starts the scan workflows on time. GitHub's own
schedule starts them hours late or skips them; a run requested through its API
starts within seconds.

At minute 07 and 37, from 02:07 to 21:37 UTC, Monday to Friday, it looks up which
scans are due (`SCHEDULE` in [`worker.mjs`](worker.mjs)) and asks GitHub to start
them. It does not download prices or scan anything itself.

The hourly times are the ones in the `hourly_scan_*.yml` workflows. A test fails
when the two differ, so change them together. The daily scans start at the first
07 or 37 after the time in their workflow.

## Dry run

`DRY_RUN` in [`wrangler.jsonc`](wrangler.jsonc) is `"true"`: the Worker only logs
the scans it would start, and needs no token. It starts them only when the value
is exactly `"false"`.

## Deploy

```bash
cd scan-clock
npx wrangler deploy
npx wrangler tail     # watch its log
```

Before setting `DRY_RUN` to `"false"`, create a fine-grained GitHub token for this
repository only, with **Actions: Read and write** and nothing else, and store it:

```bash
npx wrangler secret put GITHUB_TOKEN
```

Never put the token in a file. When it expires the Worker's runs fail in
Cloudflare, and only GitHub's own schedule is left.

## Test

```bash
node --test tests/js/scan_clock.test.mjs     # from the repository's root
```
