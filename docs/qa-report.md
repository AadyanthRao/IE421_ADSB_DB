# Capture quality report

`tools/qa_report.py` answers two questions about a beast2parquet output
directory: *is this capture healthy?* and *what does the receiver see?*

```sh
python3 tools/qa_report.py PARQUET_DIR [-o qa_report.html] [--json qa_report.json] [--receiver LAT,LON]
```

It writes one self-contained HTML page (inline SVG and JavaScript, no
network resources, follows the system light/dark setting) and, with
`--json`, every number on that page as JSON. On the first 26.5 h of the
real capture (41.0 M messages) it takes about 8 s and peaks at about 480 MB
of memory (resident set size).

## What is in the report

**Summary.** Time span, messages, distinct aircraft, messages per downlink
format (DF) and per ADS-B type code (DF 17/18), airborne and surface positions
by resolution method, and the share of Address/Parity formats (DF 0, 4, 5, 16,
20, 21). In those formats the address is XORed into the parity, so the CRC
cannot check it; the converter keeps them only for aircraft that another
message has already confirmed.

| Position method | Meaning |
|---|---|
| global | decoded from an even/odd CPR pair received within 10 s |
| local | one frame decoded near the aircraft's last position (within 10 min) |
| none | no reference position yet |
| rejected | implied an impossible speed from the previous fix (converter speed check) |

**Reception timeline.** Messages and distinct aircraft per minute. An
**outage** is a run of minutes with no messages, or with fewer than 10 % of
the median of the surrounding 61 minutes. Empty minutes are left out of that
median, so a long outage does not pull its own baseline down. The first and
last minutes are partial, so they are never flagged. The daily pattern is
the mean per minute for each UTC hour of day, with outage minutes left out.

**Coverage.** The receiver position comes from `--receiver`, or else it is
the median latitude and longitude of all global CPR fixes. Range is the
great-circle distance in NM and bearing is true bearing. The coverage
section shows:

- maximum and 95th-percentile range for each 10-degree bearing sector, as a
  polar chart with a table view;
- range against altitude, with the radio line of sight `1.23·sqrt(alt_ft)` NM
  for an antenna at ground level drawn over it (a raised antenna adds
  `1.23·sqrt(antenna_ft)`);
- signal strength against range, where dBFS = `20·log10(signal/255)`.

A located position farther than `1.23·sqrt(alt_ft) + 60` NM can't have been
received directly. The 60 NM margin is the horizon of a 2,400 ft antenna,
more than any real installation. Such a position is a bad decode, usually an
aircraft's first global fix, which has no earlier fix for the speed check to
compare with. These positions are listed under data quality and left out of
the coverage statistics. Without this filter, a handful of them put the
"maximum range" at 10,000 NM.

**Data-quality flags.**

- positions rejected by the speed check, with the top aircraft;
- positions beyond the radio horizon, with the top aircraft;
- aircraft with altitudes below -1,500 ft or above 60,000 ft, from ADS-B
  positions and from Mode S altitude replies (DF 0/4/16/20);
- callsign changes per aircraft. Airlines that renumber a flight between legs
  show up here legitimately.
- DF18 (non-transponder) message count and the number of non-ICAO addresses.

## How it stays within memory

Nothing is loaded whole:

- `messages.parquet` is read in batches of 1 M rows, and only the columns
  needed (`msg_id, t, icao, df, tc, signal, corrected`).
- Every statistic is a running counter or a fixed-size histogram. The
  per-sector 95th percentile comes from a 0.5 NM histogram, and the receiver
  median comes from a 0.001-degree histogram.
- `airborne_position`, `altitude_reply` and `identification` are streamed
  alongside the messages as a merge join. `msg_id` increases through every
  table, so the rows that belong to a batch of messages are the next rows up
  to that batch's last `msg_id`.
- Distinct aircraft per minute are kept as unique `(minute, icao)` keys,
  which number a few hundred thousand per day.

Files are opened with `pre_buffer=False`. With pyarrow's default
pre-buffering, `iter_batches` keeps every row group's column chunks cached
until the file is closed. Memory then grows with the capture (measured: about
+5 MB per million messages, 725 MB peak on the 26.5 h capture instead of
480 MB). Without pre-buffering, the resident set stays flat from the first
batch to the last.

## Example: first 26.5 h of the real capture

All numbers below come from
`python3 tools/qa_report.py PQ --json real.json`, where `PQ` is the
beast2parquet output for the first 26.5 h:

- 2026-11-19 15:36:00 to 2026-11-20 18:09:43 UTC (26.6 h), 41,029,812
  messages, 5,148 aircraft. 43.4 % of the messages are Address/Parity
  formats.
- Airborne positions: 4,150,256 global, 204,800 local, 26,663 unresolved,
  253 rejected by the speed check (97 aircraft).
- **No outages.** The quietest minute (2,060 messages, at night) is still 47 %
  of its hour's median. Traffic bottoms out around 07:00 UTC (about 3,200
  messages per minute) and peaks around 14:00 UTC (about 40,700).
- Receiver estimate: 41.549 N, 87.951 W (median of global fixes). The
  converter's estimate from its first 500 fixes was 41.552 N, 88.063 W. The
  true position isn't recorded, and the median is pulled toward the busiest
  traffic.
- Coverage is strongly one-sided. Toward the S and SW (140-280 degrees), the
  95th-percentile range is 88-188 NM (above 140 NM in most sectors) and the
  maximum is 210-258 NM, which is at the radio horizon for high-altitude
  traffic. Toward the N and E (300-100
  degrees), the 95th-percentile range is only 23-44 NM and the maximum is
  44-134 NM. This looks like an antenna that is blocked to the north and east,
  for example one in a window facing south-west. The overall maximum is
  257.7 NM and 95 % of positions are within 134.5 NM. The range-against-altitude
  chart follows the line-of-sight curve closely.
- 127 positions (33 aircraft) are beyond the radio horizon and are excluded
  from coverage. One aircraft (AAD836) accounts for 61 of them and for 108 of
  the speed-check rejections.
- 567 aircraft have an implausible altitude. All but one of the 638 such
  reports come from Mode S altitude replies, not from ADS-B, so they are most
  likely corrupted replies that the Address/Parity check cannot catch.
- 1,554 aircraft changed callsign (2,753 changes), mostly regional carriers
  renumbering between legs. There are 339,084 DF18 messages and 44 non-ICAO
  addresses.

## Tests

`tests/test_qa_report.py` runs the tool on the scripted capture (the
`encounter` fixture). The tests check:

- 25,240 messages, 8 aircraft, 10 minutes, no outages;
- coverage computed around the `--receiver` position, and the estimated
  receiver within 0.2 degrees of CMI (40.04, -88.28);
- the HTML is self-contained;
- smaller batch sizes give identical results, which tests the merge join;
- an outage is found when 15:39-15:41 is cut from a copy of the messages
  (exactly one 2-minute outage);
- a minute at 5 % of the baseline is flagged and a minute at 20 % is not.
