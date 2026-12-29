# scan-clock

A small Cloudflare Worker that starts the scan workflows on time. GitHub's own
schedule starts them hours late or skips them; a run requested through its API
starts within seconds.

At minute 05, 10, 16, 26, 31, 46 and 51 of every hour, and at 05:00 UTC on
Saturday, it looks up which scans are due (`DAILY`, `HOURLY`, `EVERY_HOUR` and
`SATURDAY` in [`worker.mjs`](worker.mjs)) and asks GitHub to start them. It does not
download prices or scan anything itself. The stock scans are due only on weekdays.

The FX and crypto scan (`hourly_scan_fx.yml`, Oanda and Kraken) starts at minute 05
of every hour, every day. Their prices are real time, so a bar is final when it
closes on the hour. Kraken trades all week and Oanda from Sunday to Friday evening;
a run with no new bar commits nothing.

Yahoo's prices are late: 15 minutes for Hong Kong and UK stocks, 10 for
futures (US stock quotes are real time). Its help page says 20 for the UK, but its data
says 15, and so did a measurement in December 2026. A scan counts a bar as closed by the clock, so one
that starts too early saves a bar without its last minutes as final, until the next
scan corrects it. The start times allow for that:

| Scan | Starts after the bar's close |
|---|---|
| HK hourly | 16 minutes |
| UK hourly | 16 minutes |
| US hourly | 1 minute |
| HK daily | 26 minutes |
| UK daily | 21 minutes |
| US daily | 10 minutes |

Every daily and hourly scan starts on its market's own clock, so none needs a change
for summer time. Your own clock may show another hour when only one side has changed.

| Market | Hourly scans | Daily scan |
|---|---|---|
| HK (Hong Kong time) | 10:46, 11:46, 12:16, 13:46, 14:46, 15:46 | 16:26 |
| UK (London time) | 09:16, then every hour to 16:16 | 16:51 |
| US (New York time) | 10:31, then every hour to 15:31 | 16:10 |

There is no hourly scan after a day's last bar: the daily scan refreshes the hourly
bars too, and starts soon after it.

The daily scans wait longer because a daily bar has its final price only after the
closing auction. A scan takes it as closed 10 minutes after the close, so one that
starts earlier leaves the day's bar out.

The Worker replaces three daily cron-job.org jobs. Keep those paused while the Worker is live, or every daily scan runs
an extra time.

The weekly full refresh of every market starts on Saturday at 05:00 UTC.

GitHub's own timers in `hourly_scan_*.yml`, `daily_scan_*.yml` and `full_refresh.yml`
are off: they ran hours late and repeated finished scans. `hourly_scan_fx.yml` has none
either. The workflows are still in the
Actions tab, where they can also be started by hand. Do not use its "Disable workflow"
button on them, as that stops the Worker from starting them too.

To turn a timer back on, uncomment the `schedule:` lines in its workflow file. A test
checks that those times still cover every bar.

Cloudflare fires the trigger some seconds after its time. A firing up to 3 minutes
late still starts its scans; triggers must stay at least 4 minutes apart, so that
no scan starts twice.

An admin sees every call, how long its run took and when the pages were live in the
scan log on the [status page](../status.html). It compares the calls with the times in
`worker.mjs`, so set `TIMETABLE_SINCE` there whenever you change one.

## Dry run

The Worker starts scans only when `DRY_RUN` in [`wrangler.jsonc`](wrangler.jsonc)
is exactly `"false"`, as it is now. With any other value it only logs the scans it
would start, and needs no token. To stop it, set the value to `"true"` and deploy.

## Deploy

```bash
cd scan-clock
npx wrangler deploy
npx wrangler tail     # watch its log
```

It needs a fine-grained GitHub token for this repository only, with **Actions:
Read and write** and nothing else. To store or replace it:

```bash
npx wrangler secret put GITHUB_TOKEN
```

Never put the token in a file. When it expires the Worker's runs fail in
Cloudflare, and no scan starts until it is replaced or GitHub's
timers are turned back on.

## Test

```bash
node --test tests/js/scan_clock.test.mjs     # from the repository's root
```
