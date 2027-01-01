## Entry points

Every market is described by one `[[market]]` entry in
[`config/markets.toml`](config/markets.toml) and run by the generic pipeline in
[`cloud_signal/pipeline.py`](cloud_signal/pipeline.py). There are no per-market
runner modules.

| Command | What it does |
| --- | --- |
| `python -m cloud_signal.runners.run_market --market SPX500` | Scan one market (all its timeframes, then the merged tables and pages) |
| `python -m cloud_signal.runners.run_market --market SPX500 --timeframes 1h d` | Refresh only some timeframes; the merged tables are skipped so they never mix in stale files |
| `python -m cloud_signal.runners.run_market --market SPX500 --timeframes 1h --merge` | Refresh only 1H, then rebuild the merged tables and pages with the other timeframes' last tables |
| `python -m cloud_signal.runners.run_market --market Kraken --no-symbol-refresh` | Use the asset list as it is |
| `python -m cloud_signal.runners.main` | Scan every enabled market, then send the email digest |
| `python -m cloud_signal.runners.main --markets Russell1000 SPX500` | Scan the named markets (disabled ones too), without the digest |
| `python -m cloud_signal.runners.main --markets Russell1000 SPX500 --timeframes 1h --no-symbol-refresh` | The hourly run: 1H only for each market, merged with the last daily, weekly and monthly tables |
| `python -m cloud_signal.runners.runDJ30_source_russell` | Dow Jones 30 table filtered from the Russell 1000 results |
| `python -m cloud_signal.runners.validate_asset_lists` | Check the asset lists |

With Poetry the same commands are available as `cloud-signal`,
`cloud-signal-market --market <name>`, `cloud-signal-dj30-from-russell`,
and `cloud-signal-validate-assets`.

`main` runs markets in the order of `config/markets.toml`. The Russell 1000
runs first, then the Dow, S&P 500 and Nasdaq 100, which reuse the Russell 1000
bars instead of downloading the same symbols again. Bars are only reused when
they were downloaded during the same run (and, for hourly bars, within the
last 15 minutes). Bars from an earlier run are always refreshed from Yahoo, so
a market run on its own never uses another market's old data. A symbol whose
download failed is requested again by the next market.

A market that processes fewer than `min_coverage` of its symbols (default 80%)
still writes its outputs, then exits with an error so the gap is visible in CI.
With `main`, one failing market does not stop the markets after it.

## Hourly runs

The `hourly_scan_{us,uk,hk}.yml` workflows run after each hourly bar closes
in their market's session. They pass `timeframes: 1h` to `scan.yml`, which
runs `main --timeframes 1h --no-symbol-refresh`. `hourly_scan_fx.yml` scans
Oanda and Kraken, whose prices are real time, one minute after every hour,
every day, with `timeframes: 1h 4h`; it shares the UK scans' data cache, whose
daily, weekly and monthly tables have the same last closed bars as the US
cache's (both daily scans run before Oanda's 17:00 New York close and after
Kraken's midnight UTC one). Each hourly run:

- only 1H bars are requested from the providers, and only the bars after the
  latest cached one (plus a short overlap for corrections)
- Ichimoku and the signals are calculated from the full saved history, which is
  faster than keeping them in the cache; markets with the same symbol share them
- the merged tables and pages are rebuilt from the new 1H tables and the last
  1D, 1W and 1M tables

Every scanned timeframe's tables (`output/{cloud,tkx,chikou}/*-<TF>.csv`,
which are not committed) are also copied to `<cache>/tables/`, so they travel
with the GitHub Actions data cache from the daily runs to the hourly ones. If
a timeframe's tables are missing (an empty cache), that timeframe is scanned
in full first, so a page never lacks a column. Daily, weekly and monthly
columns therefore move only when a daily scan runs.

All scans share one concurrency group, so an hourly run waits for a running
daily scan instead of racing it to push. Any number up to 100 can wait
(`queue: max`); by default GitHub cancels a waiting run when a newer one comes.

GitHub often starts scheduled runs hours late or skips them. The Cloudflare
Worker in [`scan-clock/`](scan-clock/README.md) starts them on time instead,
on each market's own clock.
GitHub's own timers are commented out in the workflow files, so they can be
turned back on.

## Full refresh and full history

The scans only add new bars, but a split or dividend changes the older prices
too. Three things keep the saved bars right:

| What | When |
| --- | --- |
| **Split and dividend check:** if the re-downloaded overlap differs from the saved bars by one steady ratio, that symbol's full lookback is downloaded again | Every scan |
| **Full refresh** (`full_refresh.yml`): every symbol's full lookback is downloaded again, which also fills holes | Saturday 05:10 UTC, or by hand for one region |
| `CLOUD_SIGNAL_FULL_REFRESH=1` | The same, for a local run |

- **Saved bars are dropped only when their replacement has arrived.** Yahoo
  leaves symbols out of long downloads, so a refresh asks again for those. A
  symbol it still does not get keeps its saved bars.
- After a split or dividend, old and new prices are never mixed: if the full
  history does not arrive, the symbol keeps its old bars until the next scan.
- Bars that Yahoo no longer sends stay, unless a split or dividend replaced them.

**Full history** is separate. `python -m cloud_signal.history` downloads the
longest history there is (limits in the [README](README.md#how-far-back-the-data-goes))
to a folder. The manual `download_history.yml` workflow saves it to `history/`
in the `market-data` bucket, laid out like the shared bars. It uses the shared
bars' columns and does not touch the scans' cache.

Each download starts from the earlier files (`--previous`) and keeps the closed
bars that did not arrive this time, so hourly history also grows past Yahoo's
limit:

- A bar in both files is taken from the new download.
- Kept bars follow a split or dividend since. If a symbol's prices differ in any
  other way, its earlier bars are not kept, and the log says so.
- A symbol that sent nothing keeps all its bars. One removed from the market's
  list is dropped.
- If an earlier file can not be downloaded or read, the run stops and uploads
  nothing. Only a file that does not exist yet is fine.

### Patch bars

Yahoo leaves most hourly bars of 10-15 July 2026 out of its answers to GitHub's
servers, so no refresh there can fill them. It does send them to other
computers. `patches/1h.parquet` in the `market-data` bucket holds them, and the
scans and the history download merge them in. Without the file they run as usual.

To add another period, download the current file first, then run on your own
computer and upload the result to the same place:

```bash
python -m cloud_signal.patches --markets Russell1000 HSI --start 2026-07-08 --end 2026-07-18 --out patches/1h.parquet
```

Start and end on complete days. The bars both sides have show whether a split
changed the prices since, and the patch is rescaled to match.

## Recent signal tables

Every scan also writes and publishes
`output/cloud/<prefix>-cloud-<suffix>-recent.csv` for each timeframe it scans
(`1H`, `4H`, `D`, `W`, `M`): the last 8 bars of every symbol's signals
(`Datetime`, `Bar End`, `Closed`, `Symbol`, `Name`, `Close`, `Cloud Direction`,
`Cloud Count`, `TKx Direction`, `TKx Count`, `Chikou Direction`,
`Chikou Count`). Directions are 1 (above), -1 (below) or 0 (inside the cloud);
a count of 1 is the first bar of a state. The hourly runs refresh the 1H
tables only.

- **Closed bars only.** The providers also return the bar that is still
  forming; the scan sets it aside before reading any signal, so every row (and
  every latest-row table) is a closed bar. `Closed` stays in the table, true
  for a bar that had ended when the scan fetched its bars.
- **Bar ends.** `Bar End` (UTC) follows the shared bars' `Bar End`. An
  intraday bar closes an hour (or four) after it starts, or earlier at a
  session end set by `session_timezone` and `session_ends` in
  `config/markets.toml`: the 15:30 bar of a US stock closes at 16:00 New York
  time, the 11:30 bar of a Hong Kong stock at the 12:00 lunch break. A daily
  bar ends at the day's last session end, a weekly bar on Friday's and a
  monthly bar on the month's last weekday's; it counts as closed 10 minutes
  later, after the closing auction. Markets without sessions use whole UTC
  days, weeks and months (Oanda's start at 17:00 New York time). Kraken's
  longest bar covers 15 days, so its `M` files hold 15-day bars and their
  columns are labelled `15D`.
- **Downstream notification.** With the `DOWNSTREAM_DISPATCH_TOKEN` and
  `DOWNSTREAM_REPO` secrets set, `scan.yml` sends a `scan-published`
  `repository_dispatch` event to that repository after each push. Without
  them it does nothing. `DOWNSTREAM_REPO` can name several repositories,
  separated by spaces. `timeframes` in the payload is `all` after a full run,
  or the timeframes scanned (`1h` for the hourly runs).

## Shared bars

`scan.yml` also uploads the bars it scanned to the private Cloudflare R2 bucket
`market-data`, so the other repositories need not download them again. The
hourly runs refresh `1h/`, the daily runs every folder:

| Object | Holds |
| --- | --- |
| `<interval>/<file_prefix>.parquet` | One market's bars (`1h`, `4h`, `1d`, `1wk`, `1mo`), e.g. `1h/SPX500.parquet`, over the scan's lookback |
| `manifest/<scope>.json` | The files the last `us`, `uk` or `hk` run uploaded, with their SHA-256 and last closed bar. Written last |
| `manifest/<scope>_daily.json` | The 4-hour and longer files of the last full run. An hourly run does not touch it, so read both; for a file in several manifests, the newest `published_at` counts |

- **Columns:** `Symbol`, `Datetime`, `Open`, `High`, `Low`, `Close`,
  `Adj Close`, `Volume`, `Bar End`, `Closed`. Times are UTC. Yahoo's daily and
  longer bars carry their trading date at 00:00 UTC.
- **Prices** are adjusted for splits, not for dividends; `Adj Close` is the
  dividend-adjusted close. The scans calculate their adjusted prices from it.
- **`Closed`** is false for a bar that was still forming when it was
  downloaded.
- **Futures gaps:** Yahoo leaves out hours of its futures around US holidays.
  In the manifest, each hourly file with futures has `gaps`: a list of `from`
  (end of the last bar before), `to` (start of the first bar after),
  `missing_bars` and `symbols`. It counts the hours in which a symbol usually
  trades (over 80% of weeks), from three upwards, so real exchange holidays
  are listed too. A gap
  appears once bars resume. Ichimoku counts bars: a 1H cloud with the 9/26/52
  settings still reaches across a gap for 78 bars after it.
- **Every upload replaces the file.** A market below its `min_coverage` is not
  uploaded, so its last good file stays.
- **Not published:** Kraken's "monthly" bars, which cover 15 days.
- **Setup:** the secrets `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID` and
  `R2_SECRET_ACCESS_KEY`, from a token with Object Read & Write on that bucket
  only. Without them nothing is uploaded.

## The site branch

The files the scans generate (`output/`, `lab/data/`, `status/` and the folders
in `scans/`) change every hour, and git keeps every version. So they are not
kept on `master`: the `site` branch holds `master`'s code plus the latest
generated files, always as **one commit** that each publish replaces.

- The repository variable `SITE_BRANCH` (`site`) turns this on. Without it the
  scans commit to `master`.
- **Scans** start from the branch's files, and replace its commit when done.
  Changed asset lists are the scans' input, so they are committed to `master`.
- **Code changes** on `master` are published by `publish_site.yml`.
- Both use [`site_branch.sh`](.github/scripts/site_branch.sh). It starts again
  if another run published in the meantime, and never publishes without one of
  the Lab history files that the branch has.
- Never commit to `site` by hand: the next publish replaces it.
- To preview the site on your computer, get the files with
  `bash .github/scripts/site_branch.sh restore`.

### Switching to it

1. Merge the code, then run **Publish site** by hand. It creates the branch.
2. Make `site` the production branch in Cloudflare Pages and Vercel. In GitHub,
   allow `site` in the `github-pages` environment, then choose it under Pages.
3. Point other repositories that read these files at `site`.
4. While no scan is running, run **Publish site** again, then set `SITE_BRANCH`
   to `site`. Check the next scan's pages, and `lab-archive/` in R2.
5. Then remove the files from `master`: replace the `lab/data` and `output`
   lines of `.gitignore` with `output/`, `lab/data/`, `status/` and `scans/*/`,
   run `git rm -r --cached output lab/data status 'scans/*/*'` and commit.

To go back before step 5, delete the variable and choose `master` at the hosts;
first copy the branch's files to `master` with `site_branch.sh restore`.

## The Lab's data

The Lab's history grows by a row per session and cannot be downloaded again.
Some sessions cannot be rebuilt from the old tables either, so the stored files
are the ones to keep:

| Protection | What it does |
| --- | --- |
| **Check after every scan** (`lab check`) | A market whose history lost more than 3 sessions, or a measure, gets its earlier files back, and the run fails |
| **Check before every publish** | Nothing is published when a history file is missing |
| **`lab-archive/history/<week>.tar.gz`** in `market-data` | All the history files, one copy a week |
| **`lab-archive/sessions/<market>/`** in `market-data` | Each session's last Cloud and Chikou tables, which the history is calculated from |
| **`master`'s git history** | Every version up to the switch to the site branch. Do not rewrite it |

To repair a market, first try a weekly copy. To fill gaps from the tables, in a
full clone that has the generated files:

```bash
aws s3 sync s3://market-data/lab-archive lab-archive --endpoint-url https://<account>.r2.cloudflarestorage.com
python -m cloud_signal.lab backfill --archive lab-archive sp500
```

It keeps the stored values; `--replace` recalculates every session that has
tables. Nothing in `lab-archive/` is ever deleted; expect well under 0.2 GB a year.

## Feeds

`feeds.yml` runs after each scan (`scan.yml` starts it), and every 2 hours in
case a start was missed. It builds JSON files from the published tables and the
shared bars with `cloud_signal/feeds/` and uploads them to a private R2 bucket:

| Object | Module | Holds |
| --- | --- | --- |
| `alerts/events.json` | `detect_alerts` | 30 days of new Cloud, TK Cross and Chikou states. The only copy: each run downloads it, adds to it and uploads it |
| `alerts/index.json`, `alerts/days/` | `alert_pages` | The same events, one file per day |
| `dashboard/symbols.json` | `dashboard` | Every symbol's scores and last alert |
| `symbols/` | `symbol_pages` | Each symbol's recent bars and alerts |
| `charts/` | `chart_pages` | Price charts and track records |
| `cache/charts/` | `chart_pages` | Finished charts of each bars file, so a run works out only what changed. Safe to delete |

This is the only job that writes these files. Whatever else uses them only
reads them: a second writer could replace the event list with an older one.

- **Setup:** an environment named `feeds`, limited to the `master` branch, with
  the secrets `FEEDS_R2_ACCESS_KEY_ID` and `FEEDS_R2_SECRET_ACCESS_KEY` (a token
  with Object Read & Write on that bucket only) and `FEEDS_R2_BUCKET`, its name
  (a secret, so the public logs hide it). It also uses the shared bars' R2
  secrets. Without them the workflow does nothing.
- **First run:** upload an empty list, `{"version": 1, "events": []}`, as
  `alerts/events.json`. A run without a readable list fails instead of
  starting a new one, so a failed download never erases the history.
- **After an outage:** run **Feeds** by hand with `catch_up_hours` set, e.g. to
  30. It adds the alerts missed since then from the tables published in that
  time (`catch_up`). Without it, 1H and 4H alerts over 3 hours old are left out.
- **The files are not public.** Never commit them, attach them to a run or
  print them: this repository's logs, artifacts and summaries are public.

## Adding a market

Add a `[[market]]` entry to `config/markets.toml` (the fields are described at
the top of that file). The provider (`yahoo`, `oanda`, `kraken`)
decides the interval codes and lookbacks; override a lookback per timeframe
with `lookback = { d = "max" }`. To show it on the site, add it to
`scans/markets.json` too.

## How a scan works

For each timeframe:

1. fetch bars for all symbols (Yahoo in batches of 50 with retries; the other
   providers per symbol, so one failure never stops the rest: six Oanda and two
   Kraken symbols at once, and Kraken again after a pause when it is rate limiting)
2. calculate the Ichimoku columns once per symbol
3. derive the Cloud, TK Cross and Chikou signals in memory; a market reuses the
   result of an earlier market in the same run when the bars are the same
4. store each symbol's latest row in `data/<market>/<tf>/.latest_signals.sqlite3`
   and aggregate them into `output/{cloud,tkx,chikou}/<prefix>-<signal>-<TF>.csv`

Then the timeframes are merged into `output/sum/<prefix>-sum-cloud-tkx-merged.csv`
and `output/sum/<prefix>-chikou-merged.csv` with their HTML pages, and any
`extras` (such as the SPDR sector pages) run.

The data cache holds only downloaded bars and the last tables. After a
successful scan on GitHub, `python -m cloud_signal.cache` deletes the bars that
no scan has read for 14 days (symbols of another region, or dropped from every
list) and the calculated results that older versions kept.

On GitHub every job gets Python and the packages from one cache
(`.github/actions/setup-python-env`). Poetry runs there only after a change to
`poetry.lock` or `pyproject.toml`; the next job then takes longer.

## Debug files

Per-symbol files (raw bars, `*_ichimokuTapy.csv`, `*_cloudCount.csv`,
`*_tkxCount.csv`, `*_chikouCount.csv` and their `_latest.csv` rows) are not
needed by the scans and are no longer written. To write them for inspection:

```bash
CLOUD_SIGNAL_WRITE_DEBUG_FILES=1 python -m cloud_signal.runners.run_market --market DJ30
```

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `CLOUD_SIGNAL_CACHE_DIR` | `.cache/cloud_signal` | Data cache location |
| `CLOUD_SIGNAL_RAW_CACHE_TTL_SECONDS` | 0 | Treat cached Yahoo bars as fresh for this long, even from an earlier run. For development or offline runs only |
| `CLOUD_SIGNAL_RUN_STARTED_AT` | set by `main` | Start of the run: bars downloaded after it are shared between markets |
| `CLOUD_SIGNAL_YAHOO_BATCH_SIZE` | 50 | Symbols per Yahoo request |
| `CLOUD_SIGNAL_WRITE_DEBUG_FILES` | off | Write the per-symbol debug files |
| `CLOUD_SIGNAL_FULL_REFRESH` | off | Set to 1 to download the full lookback of every Yahoo symbol again (see Full refresh and full history) |
| `CLOUD_SIGNAL_PATCH_DIR` | off | Folder with `1h.parquet`, hourly bars to merge into the saved ones (see Patch bars) |
| `CLOUD_SIGNAL_SHARED_BARS_DIR` | off | Write the scanned bars to this folder as Parquet (see Shared bars) |
| `CLOUD_SIGNAL_MARKETS_CONFIG` | `config/markets.toml` | Use another market config |

## Logs

Logs are written to `output/logs/`, which Git ignores. Scans on GitHub attach
theirs to the workflow run as `scan-logs-<scope>-<attempt>`, kept for 30 days.
Each run logs a timing line per stage
(symbol refresh, each timeframe, the merges and extras), the processed symbol
count per timeframe, and a summary of cache hits, misses and bytes.
