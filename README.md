# Cloud Signal Python #

A web app for Ichimoku market scans: Cloud, TK Cross and Chikou scores across timeframes for major indices, sectors and ETFs.

[View demo here](https://harryguiacorn.github.io/Ichimoku-Cloud-Signal-Python/ "S&P500 Cloud Scan")

<a target="_blank" href="https://colab.research.google.com/github/harryguiacorn/Cloud-Signal-Python">
  <img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open Live In Colab"/>
</a>


## Status Update [2026.12.17] ##
A redesign of the whole web app, and a new **Combined Scan** that lets you choose which scans make up the total score. See it live at [ichimoku-cloud-signal-python.pages.dev](https://ichimoku-cloud-signal-python.pages.dev/).

### Combined Scan: build your own total score
Previously the total score was a fixed mix of scans. Now you choose the mix:

- Tick any two or more of **Cloud**, **TK Cross** and **Chikou** on the [Screener page](https://ichimoku-cloud-signal-python.pages.dev/screener), then open a market's Combined Scan. Your choice is remembered next time.
- On the Combined Scan page you can change the mix at any time. The **Combined Score Sum** is recalculated straight away and the table re-sorts by it.
- Each scan shows its Score Sum. Press **+** in a scan's header to show its 1H, 1D, 1W and 1M scores, or use **Show all timeframes** / **Hide all timeframes**.
- Every column can be sorted and filtered, e.g. `>100`, `0+` or `50-200` (see **Filter guide**).
- Sorting and filters are kept in the address, on this page and on every scan page. **Copy link** shares the view and **Download CSV** saves the rows it shows.

![Combined Scan with Cloud, TK Cross and Chikou](docs/screenshots/combined-scan.png)

![Combined Scan with the Cloud timeframes expanded](docs/screenshots/combined-scan-timeframes.png)

### Find setups on the Screener page
- Search every market by symbol or name, or start from a preset: fresh breakouts, fresh breakdowns, all timeframes bullish or bearish, or a pullback in an uptrend.
- **Find setups** and **Scan directory** are two tabs, so each is always one click away. Results come 15 at a time.
- Each result links to that symbol in its market's Cloud Scan.

### A cleaner, more consistent look
- **Home page:** a short intro with a live S&P 500 summary: how many stocks are above their daily cloud, and the latest fresh breakouts.
- **Screener page:** compact tables of Markets, Sectors and Major ETFs with a link to every scan, and a short explanation of each scan.
- **Scan pages:** the same header as the home page, with the symbol count and last update time under the title. Scores are tinted blue (bullish) or red (bearish), like the charts, and the page is centred.
- **Phones:** tables scroll sideways inside their box. The star and symbol stay in view on every scan page, with the Score Sum right next to them.

![Home page](docs/screenshots/home.png)

![S&P 500 Cloud Scan](docs/screenshots/cloud-scan.png)


## Status Update [2026.08.29] ## 
Overall facelift and added scans, which includes Cloud, Tenkan-sen and Kijun-sen, and Chikou span counts.
<img width="1217" height="693" alt="image" src="https://github.com/user-attachments/assets/7c8311d3-f36e-41d6-82c2-1d803260b543" />
<img width="1206" height="601" alt="image" src="https://github.com/user-attachments/assets/2291b6e1-4cd6-4966-8809-14d8864886b4" />
<img width="1844" height="582" alt="image" src="https://github.com/user-attachments/assets/50b65452-5fb3-4120-8af8-b3c8ab428094" />
<img width="1632" height="728" alt="image" src="https://github.com/user-attachments/assets/92f25b3c-d967-41c7-b6f4-7cb3dab4ff49" />



## Status Update [2024.02.06] ## 

Uncover market movers with ease! This application analyses data silently and generates web pages displaying strength scores for every stock in major indices. Dive deeper into each stock's cloud and TKx strength, calculated using powerful multi-timeframe Ichimoku analysis. Finally, see the ultimate verdict: a clear total score for each stock. Dominate the market by sorting through this scorecard, instantly identifying the champions and laggards primed for your trading moves.

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/f6b655be-a4a3-489a-94e3-71f8ce627f5b)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/861cfde8-851b-4beb-80ec-c6e6625bbfc2)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/cb903cdf-f2f0-414e-85f0-f6576f826deb)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/ba8a2fde-33c2-40c2-ad7f-0a1e612e65fa)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/312d3ea9-c5ea-451b-8b97-31c49ffa8c87)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/ac38ff46-8025-4031-a94b-9daf60c69ad9)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/46f66f48-7f16-4434-adda-24493831d434)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/70c626d8-3d2f-44e6-9d84-4375035c7495)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/254b69e2-3caa-4030-bb09-d3de1abbef8c)

![image](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/assets/1398153/c471fa6d-cd46-407c-9b0b-0f561e12dca9)


## Status Update [2023.11.14] ## 
- This project is work in progress, the intention is to produce Ichimoku Cloud signals like in the author's [Cloud Service](https://github.com/harryguiacorn/cloudservice) which is written in PHP. The back end of the coding is taking shape, see below screenshots from one of output files:
### Ichimoku Kijun-sen Signal ###
<img width="498" alt="Screenshot 2022-11-15 at 18 07 50" src="https://user-images.githubusercontent.com/1398153/201997990-165cd688-8f86-47c1-bb34-2b334a26a77a.png">

### Candlestick Kicker Signal ###
<img width="498" alt="Screenshot 2022-11-15 at 18 08 09" src="https://user-images.githubusercontent.com/1398153/201998002-d8365f05-8a34-42cb-8501-5fcd05a59ce9.png">





## Getting started

The project requires Python 3.14.8 or newer.

```bash
python -m pip install --upgrade pip
python -m pip install poetry
poetry install
```

Run commands in the Poetry-managed environment with `poetry run`, for example
`poetry run python -m cloud_signal.runners.run_market --market SPX500`.

To run one market, use the registry-driven runner. For example:

```bash
poetry run python -m cloud_signal.runners.run_market --market SPX500
poetry run python -m cloud_signal.runners.run_market --market MajorETFs --timeframes 1h d
```

Market names, asset lists, output locations, and timeframes are configured in
[`config/markets.toml`](config/markets.toml). See
[`RUNNERS.md`](RUNNERS.md) for all runner options and output details. Running
`poetry run python -m cloud_signal.runners.main` starts every enabled market
scan and the email digest; use it only when that full workflow is intended.

The Yahoo Finance runners need no API credentials. For OANDA, copy
`.env.example` to `.env` and set `OANDA_ACCESS_TOKEN`; set `OANDA_ACCOUNT_ID`
when using the account instruments endpoint. The live API
(`https://api-fxtrade.oanda.com/v3`) is used. The legacy FXCM integration requires `FXCM_ACCESS_TOKEN` and the optional
`fxcmpy` package. Never commit `.env` or put credentials in source code.

GitHub Actions workflows that run OANDA require a repository Actions secret
named `OANDA_ACCESS_TOKEN` (Settings → Secrets and variables → Actions).

Run the tests, linter and type checker with:

```bash
poetry run python -m pytest -q
poetry run ruff check cloud_signal tests
poetry run mypy
```

Scans that fetch large markets such as the S&P 500 can take a while because
they download and process historical data for many symbols.

## How far back the data goes

| Provider | Bars | The scans keep (default) | Longest available | About |
| --- | --- | --- | --- | --- |
| Yahoo | 1H | 1 year | 730 trading days | almost 3 years |
| Yahoo | 1D | 10 years | all | since the listing, or since Yahoo's records start |
| Yahoo | 1W, 1M | all | all | as 1D |
| Oanda | any | 300 bars | 5,000 bars per request | 1H: 10 months, 1D: 19 years |
| Kraken | any | 720 bars | 720 bars | 1H: 30 days, 1D: 2 years |

**Yahoo's 1H limit moves forward every day.** Hourly bars older than that can
not be downloaded again, so keep any older ones you have. (Checked on
2026-12-25: Yahoo's 1H bars for KO started on 2024-01-30.)

A symbol listed more recently than that gets up to 2 years of 1H bars.

To download the longest history without changing the scans:

```bash
python -m cloud_signal.history --markets SPX500 HSI --timeframes 1h d --out history_download
```

or run the "Download full history" workflow, which saves it to `history/` in the
private R2 bucket and keeps the older bars already there (locally:
`--previous <folder with the earlier files>`). See [RUNNERS.md](RUNNERS.md#full-refresh-and-full-history).

## Shared cache and scheduled scans

Yahoo OHLC data is cached in `.cache/cloud_signal`, independently of market
directories. Cache entries are keyed by provider, normalized ticker, interval,
adjustment basis, and lookback, so a market can run on its own and still reuse
data from a prior scan. Every run still asks Yahoo for newer bars, requesting
only a short overlap window after the cached data. Within one run of
`cloud_signal.runners.main`, bars another market already downloaded are reused
(hourly bars only within 15 minutes), so the S&P 500 uses the Russell 1000's
fresh download. Set `CLOUD_SIGNAL_RAW_CACHE_TTL_SECONDS` to skip refreshes
during development, and `CLOUD_SIGNAL_CACHE_DIR` to use a different local cache
directory.

OANDA and Kraken responses use the same shared cache location, keyed
by provider, instrument, interval, and lookback. OANDA entries are fresh for
15 minutes; Kraken entries are fresh for 5 minutes. On expiration,
the clients request candles from the last cached bar when the cached range can
cover the gap, merge overlapping candles by timestamp, and fall back to a
full-lookback request for larger gaps. API requests remain sequential and
provider rate limits are not bypassed.

Ichimoku results are keyed by their source-data fingerprint and calculation
version. When source bars change, the runner recalculates from a 104-bar
warm-up before the earliest changed row; the retained prefix is unaffected by
the update. Regression tests compare this incremental result with full-history
recalculation for corrected and appended bars.

Cloud, TKx, and Chikou signals are also fingerprint-cached, so unchanged inputs
reuse the derived columns across markets and timeframes. Cache entries are
stored as Parquet (older CSV entries are still read). Each symbol's latest
signal row is kept in a hidden `.latest_signals.sqlite3` file per data
directory, which the aggregators read in bulk. Per-symbol CSVs are only written
with `CLOUD_SIGNAL_WRITE_DEBUG_FILES=1`.

The scheduled workflows `daily_scan_hk.yml`, `daily_scan_uk.yml`, and
`daily_scan_us.yml` each call the reusable [`scan.yml`](.github/workflows/scan.yml),
which runs the region's markets in one job and one process, so markets that
share symbols reuse each other's downloads. Each region restores and saves its
own cache (falling back to the most recent cache of any region), and installs
the exact dependency versions from `poetry.lock`. Scans queue behind each other
instead of racing to push. If a market processes too few symbols, the job
still caches and commits what completed, then fails so the problem is visible.
Run `scan.yml` by hand to scan a single market.

`hourly_scan_us.yml`, `hourly_scan_uk.yml` and `hourly_scan_hk.yml` run after
each hourly bar closes during their market's session. They refresh only the
1H timeframe (only the new bars are downloaded) and rebuild the pages with the
last daily, weekly and monthly tables, which the data cache carries over from
the daily scans. See [RUNNERS.md](RUNNERS.md#hourly-runs).

GitHub Actions caches are immutable, size-limited, and subject to eviction and
retention limits. They provide best-effort reuse between workflow runs, not a
durable shared database; if an entry is unavailable, the scan downloads and
calculates it again. Each scan deletes its region's older entries once the
new one is saved, so the regions do not push each other out of the 10 GB limit.

The scan workflows run only in this repository
(`if: github.repository == 'harryguiacorn/Ichimoku-Cloud-Signal-Python'` on
`scan.yml` and the six schedules). In a fork they are skipped, including
manual runs; to scan in a fork, change the repository name in that condition.

## License

Copyright (C) 2026 Harry Gui.

This project is licensed under the [GNU Affero General Public License v3.0](LICENSE)
(AGPL-3.0-only). You may use, change and share it. If you run a changed version
as a service that others use over a network, you must offer them its source
code under the same licence. For other licensing terms, contact the author.
