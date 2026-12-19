# Getting the new recordings ready

The professor's December recordings (several receivers, skyline video) are the
**unseen test**: nothing is tuned or scored on them until
[`verify/fresh_test.py`](../verify/fresh_test.py)'s plan says so. This page
covers getting them ready without breaking that rule. It also covers the
airport list the ranking's ground-height check uses.

## 1. Inventory: `recordings.csv`

```bash
python3 tools/recordings.py scan /path/to/uploads           # what is there, in seconds
python3 tools/recordings.py convert /path/to/uploads --out ~/recordings_work
```

`scan` reads only the first 64 kB of each file. For zip archives it reads
inside without extracting anything. It sorts files by their content:

| Kind | Meaning |
|---|---|
| `adsb-beast` | Mode S Beast bytes, as dump1090/readsb write them. `beast2parquet` converts these. |
| `radio-samples` | Raw receiver samples (IQ), e.g. the professor's `rx2_20261130_192146.sc16`. Demodulated with Group 09's `adsb-demod`, then converted (see [Raw samples](#raw-samples-iq)). Listed, with their length, if `adsb-demod` isn't built. |
| `video` | MP4/MOV (length and creation time read from the file's own header), MKV, AVI. |
| `incomplete` | Still downloading (`*.crdownload`, `*.part`, …, or changed in the last 5 minutes). Skipped. |
| `other` | Anything else. |

`convert` converts every radio recording (`adsb-beast`, and `radio-samples` when
`adsb-demod` is available) that starts on or after
**Nov 25, 2026** (`--after`). Each one gets its own Parquet folder in the
work folder. Then it writes `recordings.csv` there, with one row per recording:

| Column | Meaning |
|---|---|
| `source` | Path relative to the upload folder; `archive.zip!member` for a file inside a zip. |
| `kind`, `container`, `receiver` | What it is, whether it sits in a zip/tar, the receiver label from the name (`rx1`, `rx2`, …). |
| `iq_format` | For raw samples: the `adsb-demod` format (`cs16` for `.sc16`). |
| `size_bytes` | Size of the recording (of the member, for a zip). |
| `name_start_utc` | Start time read from the name, as UTC. |
| `start_utc`, `end_utc`, `duration_s` | Radio: first and last decoded message (unconverted IQ: name time plus samples ÷ 2.4 MS/s). Video: name time plus the file's length. |
| `n_gaps`, `gaps_over_limit` | Silences longer than 60 s with no message at all (`--gap-s`). |
| `n_messages`, `n_aircraft`, `n_positions` | From the conversion. |
| `errors` | Bad CRC, truncated frames, skipped bytes, receiver-counter resets, out-of-order frames: `none` if clean. |
| `status` | `converted`, `skipped: …`, `failed (…)` (with the log file), `not converted: …`. |
| `out_dir`, `notes` | Where the Parquet went; anything worth knowing (e.g. a video header time that disagrees with the name). |

**Rules it keeps:**

- **The uploads are only read.** Files are opened read-only. Zip members are
  streamed into the converter through a named pipe, and tar archives are
  streamed by `run_pipeline.sh`. `--out` must be outside the upload folder.
- **No ranking or scoring.** It calls `tools/run_pipeline.sh --no-rank`, and
  loads PostgreSQL only with `--db`. Check what it will do first with
  `--dry-run`.
- **No coordinates.** Receivers are named, not located. The Parquet output
  and the stats files do contain positions (aircraft, and the receiver
  position estimated from traffic), so keep them out of git, like all data.

### Times

A recording's name carries its local start time, in any of these forms:

- `20261119093600_beast_binary.tar.bz2`
- `20261214T192114.916818175_3rx_4kvideo_helicopters.zip` (the fraction is kept to the nanosecond)
- `rx2_20261130_192146.sc16` (the professor's SDR: receiver, then date and time)
- `20261209T082030.8…_20261209T102859.1…_20261209T103043.3…_rx1.dat` (the December pieces: whole
  recording's start, this piece's start, this piece's end). The last two times are used.
  These `.dat` pieces have no format in their name; it follows from size ÷ span (1 GB in
  104.17 s is 4 bytes per sample at 2.4 MS/s: `cs16`). A size that matches nothing is listed
  as unknown and not converted.

All are read as **US Central** (UTC−6 in winter; `--utc-offset`). The Dec 14
video check ([`verify/VIDEO_MATCH.md`](../verify/VIDEO_MATCH.md)) supports
this: with Central time, radio and video agree to within a second.
`beast2parquet` and `run_pipeline.sh` now read the `T` form too. Before this,
such a file was converted with times counted from 1970.

That name time is the recording's **first sample**. Beast written by
`adsb-demod` (and by readsb from a file) counts its 12 MHz clock from that
sample, so the first message is the name time plus that count ÷ 12 MHz, as
Group 09 describe for their replay into our database. A receiver's own Beast
output, whose clock has been running since power-on, gets the name time for its
first message. `recordings.py` decides by the first counter value (under
60 s means "from the first sample") and passes the result to
`run_pipeline.sh` as `START`.

Two uploads can share a file name (two December 9 archives do). Each gets its
own folder: the second one's name ends in a short hash of its path.

### Raw samples (IQ)

The professor's receiver (a Pluto+) records signed 16-bit I/Q at 2.4 MS/s
(`.sc16`, SC16Q11). Group 09's demodulator reads that as `cs16`. Build it once
from the submodule (needs cmake and a C++20 compiler):

```bash
git submodule update --init external/IE421-G19-ADSB
cmake -S external/IE421-G19-ADSB/core -B external/IE421-G19-ADSB/core/build/release \
      -DCMAKE_BUILD_TYPE=Release -DADSB_BUILD_TESTS=OFF
cmake --build external/IE421-G19-ADSB/core/build/release --target adsb-demod -j2
```

`recordings.py convert` then finds it by itself (or pass `--demod PATH`). Each
IQ recording is demodulated to a `.beast` file kept beside its Parquet folder
(IQ inside a zip is streamed, not extracted), then converted like any other.
Other rates: `--iq-rate`. Archives are read in place, also when nested: Box's
zip of the Dec 8 folder holds a `.tar.gz`, and each file inside it gets its own
row and its own Parquet folder (a `.tar.gz` is a stream, so reaching the second
file means decompressing past the first).

**Which format?** File names like `20261214T192114.916818175_rx1.dat` don't say.
The tool reads the first 64 kB of samples:

| Looks like | Means | Example |
|---|---|---|
| 16-bit words whose high byte barely moves | `cs16` (the Pluto+ is 12-bit: −2048…2047) | Dec 9 pieces, Dec 14 `rx1`/`rx2` |
| 8-bit values bunched round 127 | `cu8` (unsigned, RTL-SDR style) | Dec 14 `RX_RTLSDR1` |
| 8-bit values bunched round 0 | `cs8` | |
| small finite floats | `cf32` | |

If the samples don't say clearly, the extension decides, then size ÷ length.

**Which rate?** `--iq-rate` (2.4 MS/s by default), checked against an independent
length when there is one: the name's end time (Dec 9 pieces, to 0.5%), a video
with the same start time to the nanosecond (Dec 14, to 3%), or the time the tar
archive stored for the file (Dec 8, to 3%). On Dec 14 the three radio files
agree with the 287.85 s video to 0.14–0.25%. A file that disagrees is listed
with the rate its length implies and not converted: set `--iq-rate`, or
`--ignore-length` if the radio really ran longer than the video.
The repository is named `IE421-G19-ADSB`, but the tools are **Group 09's**.

### Before converting a new upload

1. **Wait for the download to finish.** Unfinished files are skipped anyway.
2. **Run `scan`.** If the receivers show up as `radio-samples`, build
   `adsb-demod` (above) before converting; otherwise `convert` lists them
   without converting.
3. **Run `convert --dry-run`, then `convert`.** Large recordings take about
   one minute per GB (the converter does ~25 MB/s on two CPU cores).
4. **Share `recordings.csv`.** It has no coordinates.

## 2. `run_pipeline.sh --no-rank`

`tools/run_pipeline.sh` used to always finish with the collision-risk ranking.
For held-out recordings, use:

```bash
tools/run_pipeline.sh RECORDING [OUT_DIR] --no-rank [--no-db]
```

Flags can go in any order, an unknown flag is an error, and the conversion
summary is saved as `OUT_DIR/conversion_stats.json`. `UTC_OFFSET` (hours)
sets the time zone of the file-name time. `START` (an ISO time with a zone,
e.g. `2026-12-09T18:00:00.006503Z`) gives the first message's time outright,
and the name is not read.

## 3. Airports near Chicago: `airports.csv`

```bash
python3 tools/airports.py download --dir ~/faa          # current 28-day FAA cycle, ~9 MB
python3 tools/airports.py build --nasr ~/faa/*_APT_CSV.zip -o airports.csv --runways runways.csv \
    [--cifp FAACIFP18]                                   # optional cross-check
```

From the FAA's airport database (NASR: `APT_BASE`, `APT_RWY`,
`APT_RWY_END`). By default it covers every operational facility within
**60 NM of the Chicago city centre** (41.8781 N, 87.6298 W): airports,
heliports, seaplane bases, gliderports and ultralight fields.

- **`airports.csv`**, one row per facility:
  - FAA and ICAO codes, name, city, state, type, public or private use, status
  - latitude, longitude, elevation in feet
  - distance and bearing from the centre
  - magnetic variation, tower
  - each runway's **true** direction, e.g. `04L/22R 039/219; 09C/27C 090/270`
- **`runways.csv`**, one row per runway end: true and magnetic heading,
  length, width, surface, end position and elevation, and where the heading
  came from.

**Where runway headings come from.** About two thirds of runway ends (mostly
small private fields) have no FAA alignment. They are filled, in this order:

1. **From the two ends' surveyed positions.**
2. **From the runway number** (×10, magnetic) plus the airport's magnetic
   variation. Measured against the FAA's own alignments near Chicago, this
   gives a median error of 2° (95% within 7°).

Helipads have no direction (`H1 -`).

**Cycle 2026-11-26 results:**

| | Count |
|---|---|
| Facilities | 258: 148 airports, 101 heliports, 5 seaplane bases, 3 ultralight, 1 gliderport |
| Public use | 48 |
| Runway ends | 524 |
| Heading from FAA alignment | 172 |
| Heading from end positions | 50 |
| Heading from runway number | 136 |
| No direction (helipads and similar) | 166 |

Against the FAA coded-procedures file (CIFP, what `risk/ground.py` reads),
the 157 airports in both agree on position (0 m) and on elevation (max 0.5 ft).

The files for this cycle are in [`results/`](../results/README.md)
(`airports.csv`, `runways.csv`, about 35 and 31 kB). Rebuild them with the
commands above when the FAA publishes a new cycle (every 28 days; runway
changes near Chicago are rare).

`recordings.csv` can be committed to `results/` the same way once it exists.
It has no coordinates. The Parquet folders and the recordings stay out of
git: they are far too large, and they contain positions.

## Joining pieces into one folder per day

The Dec 9 recording is 113 pieces per receiver, so `convert` makes 113 Parquet
folders each. `verify/fresh_test.py` and `risk/collision_risk.py` want one folder
per day:

```bash
python3 tools/join_recordings.py ~/dec_work/dec09/recordings.csv --out ~/dec_work/joined --dry-run
python3 tools/join_recordings.py ~/dec_work/dec09/recordings.csv --out ~/dec_work/joined
```

This writes `~/dec_work/joined/20261209_rx1/` and `20261209_rx2/`. In them:

- `msg_id` is renumbered so it still increases with time across the pieces.
- `aircraft.parquet` is merged the way the database loader merges captures.
- `join.json` lists the pieces and the silence at each seam.
- Every table of the pieces is there, also one that is empty in every piece
  (for example `target_state.parquet` on a short capture): it is written empty,
  with the pieces' columns, so the folder has the same files as one whole
  conversion. `risk/` and `verify/` open some of them unconditionally.

Checks, all made before anything is written:

- **Existing output.** If any output folder already exists the tool lists them
  and stops (`--dry-run` reports this too). Delete them first, choose another
  `--out`, or pass `--skip-existing` to join only the groups that are missing.
  A `.partial` folder left by an interrupted run is removed and rewritten.
- **Pieces that overlap in time** (the same piece listed twice) are refused.
- **Gaps.** A silence over 60 s at a seam usually means a missing or failed
  piece. The tool stops and names the two pieces and the gap; rerun with
  `--allow-gaps` if the hole is real and you want to join anyway.
- **Pieces not converted.** Radio rows of `recordings.csv` whose status is not
  `converted` are left out; the tool prints how many per day and receiver,
  with their status, so a failed piece is not dropped silently.

Positions are decoded within each piece, so right after a seam an aircraft
needs a fresh even/odd pair before it has a position again (usually seconds).
`--receiver` and `--date` (Central date, daylight saving handled) pick one
group. Nothing is scored.


## Merging the two antennas

The professor's recordings have two receivers (rx1, rx2) on the same sky. Each
hears messages the other misses, so one merged folder per day has fewer gaps
per aircraft. Messages both heard must appear once, not twice.

When rx1 and rx2 are two channels of one radio (the Pluto+), beamforming the raw
samples before decoding gets more: about +60% ADS-B messages over rx1 on three 33 s
Dec 9 slices, against +27% for this merge. See [beamforming.md](beamforming.md).

```bash
python3 tools/merge_receivers.py ~/dec_work/joined/20261209_rx1 ~/dec_work/joined/20261209_rx2 --check-only
python3 tools/merge_receivers.py ~/dec_work/joined/20261209_rx1 ~/dec_work/joined/20261209_rx2 \
    --out ~/dec_work/merged/20261209
```

`--check-only` prints the clock offset between the receivers at the start and
end, how well they line up, the duplicate window and how many messages are
duplicates; it writes nothing. It
reports no positions and scores nothing, so it is fine on December before the
fair-test freeze.

How it decides (fixed before any December data was merged; the full rules are
at the top of the tool):

- **Same message.** Our conversions don't keep the raw bytes (`--raw` is off),
  so two messages are the same when their address, DF, type code and every
  decoded field in the other tables match. Latitude, longitude and
  `pos_method` are left out: they depend on which earlier messages each
  receiver heard. Both folders must have the same tables and columns.
- **Clock offset.** Measured every 60 s from messages each receiver heard
  exactly once, and joined by straight lines, so drift between the two clocks
  and a jump at a seam of joined pieces are followed. rx2 is put on rx1's clock.
  Over 1 s (`--max-offset-s`) the tool stops unless `--shift`; if the clocks
  can't be lined up to within 5 ms for 90% of the matched messages, it stops.
- **Duplicate.** rx1 is kept whole. An rx2 message is dropped when rx1 has a
  message with the same content within the window that no other rx2 message
  has claimed; each rx1 message pairs with at most one, the nearest. The
  window is set from how well the matched messages line up (at least 20
  microseconds). It is tight because an aircraft can answer the radar twice
  with identical replies a few hundred microseconds apart, and those are two
  real messages. `--check-only` prints the closest such pair it finds and warns
  if it is inside the window.
- Messages are renumbered by time (ties: rx1 first); every table follows;
  `aircraft.parquet` counts and times come from the merged tables.
  `merge.json` records the offset, window and counts.
- **Not changed.** Positions are not decoded again: a position message only
  rx2 heard, which rx2 could not decode, stays undecoded. `ticks` and `signal`
  keep each receiver's own values.

Join the pieces first (section above), then merge. Keep the unmerged folders:
a receiver-by-receiver result is still useful for checking one antenna.
