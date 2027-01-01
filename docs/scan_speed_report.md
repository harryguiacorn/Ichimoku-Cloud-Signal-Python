# Scan speed: before and after

Updated 1 January 2027, 08:10 UTC. Compares GitHub Actions scan times before and
after four changes merged that morning:

| PR | Change |
| --- | --- |
| [#78](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/pull/78) | The data cache keeps only downloaded bars and the last tables |
| [#79](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/pull/79) | Python and the packages come from one cache |
| [#80](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/pull/80) | Several Oanda and Kraken symbols are downloaded at once; faster Lab rebuild |
| [#81](https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/pull/81) | The rest of the Lab rebuild is faster too |

**The FX and crypto scan, which runs every hour, took 69 s instead of 154 s (55% less).**
That is one run so far. The other scans are still projections.

## Measured: FX and crypto hourly

| Step | Before (median of 38) | After (08:01 UTC run) | Saved | From |
| --- | ---: | ---: | ---: | --- |
| Restore and save the data cache | 72 s | 17 s | 55 s | #78 |
| Set up Python and the packages | 19 s | 6 s | 13 s | #79 |
| Scan | 41 s | 20 s | 21 s | #80 |
| **Whole job** | **154 s** | **69 s** | **85 s** | |

The steps are separate medians and leave out the smaller ones, so they do not add up
to the whole job. The fastest of the 38 earlier runs took 115 s.

- The data cache shrank from 1,862 MB to 551 MB.
- All 67 Oanda and 50 Kraken symbols were scanned, with no Kraken rate limiting.
- The first scan after the merge (07:01) took 165 s: it still restored the old cache,
  cleared it out and built the new Python cache. Each region has one such scan.

## Projected: the other scans

| Scan | Before (measured) | After (projected) | Saved |
| --- | ---: | ---: | ---: |
| HK hourly | 124 s | 38 s | 69% |
| UK hourly | 165 s | 84 s | 49% |
| US hourly | 274 s | 173 s | 37% |
| HK daily | 174 s | 80 s | 54% |
| UK daily | 490 s | 382 s | 22% |
| US daily | 762 s | 519 s | 32% |

These are for about two weeks after the merge, when bars of other regions have left
each cache. Until then expect up to about 20 s more per scan. They include #78, 13 s
for #79, and about 52 s of Lab rebuild in the US daily scan for #80 and #81. They
leave out the faster Oanda and Kraken downloads in the US daily scan, and the Lab
rebuild in the UK and HK daily scans, so those may do better.

## Time per weekday

| Scan | Runs | Before | After |
| --- | ---: | ---: | ---: |
| FX and crypto hourly | 24 | 61.6 min | 27.6 min (from one measured run) |
| US hourly | 6 | 27.4 min | 17.3 min (projected) |
| UK hourly | 8 | 22.0 min | 11.2 min (projected) |
| HK hourly | 6 | 12.4 min | 3.8 min (projected) |
| Daily scans | 3 | 23.8 min | 16.4 min (projected) |
| **Total** | **47** | **147 min** | **about 76 min (48% less)** |

All scans wait in one queue, so shorter scans also mean less waiting for the next one.

## How the numbers were made

**Before.** Successful runs from 30 December 2026 16:52 to 1 January 2027 06:01 UTC:
38 FX and crypto, 10 HK, 10 US and 8 UK hourly scans, but only 1 HK, 2 UK and 2 US
daily scans. Times varied a lot, e.g. 242–325 s for the US hourly scan.

**Projections.** The measured median, less the expected savings:

- *Cache:* restore and save time is assumed to shrink in line with size, plus 2 s.
  Sizes are estimated from the bars each region scans: 21 MB (HK), 145 MB (UK, with
  FX and crypto) and 335 MB (US). For the measured run this method gave 23 s at
  551 MB; it took 17 s.
- *Calculation:* about 17 ms less per symbol calculated and 14 ms less per symbol
  shared between markets, times the symbol counts in the scan logs.
- *Lab rebuild:* 72 s in the US daily scan of 31 December, and 3.6 times faster in a
  comparison on a desktop computer.

**Limits.** 1 January is a holiday, so stock scans that day have few or no new bars.
Measure those again from Monday 4 January.

**Same results.** The cache and Lab changes were each compared with the code before
them: #78 on 277 output files and 25 bar files, #81 on 741,431 Lab values. All were
identical, apart from "last updated" times.

## Still to measure

- HK daily from 08:26 UTC, UK hourly from 09:16 and US hourly from 16:31 on 1 January,
  then a normal trading day from 4 January.
- The settled times, from about 15 January.
