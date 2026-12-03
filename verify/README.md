# verify/ — independent check of the collision-risk ranking

These scripts re-check `risk/collision_risk.py`'s output using a different
decoder (pyModeS) reading the same raw recording, and label each ranked pair
so normal traffic can be separated from pairs worth a human look.

Nothing here changes the pipeline. Data stays outside the repository.

## How to run

```bash
# 1. the aircraft that appear in a ranking
python3 -c "import csv;s=set();[s.update((r['hex1'].upper(),r['hex2'].upper())) for r in csv.DictReader(open('results/risk_top200_first26h.csv'))];print('\n'.join(sorted(s)))" > ../IE421_data/top200_icao.txt

# 2. their tracks, straight from the archive (nothing is unpacked; about 3 minutes)
unzip -p adsb.zip 'adsb/*.tar.bz2' | tar -xzOf - | \
  python3 verify/extract_tracks.py --icao-file ../IE421_data/top200_icao.txt \
      --compact --local-ref-s 600 --until-hours 26.6 -o ../IE421_data/top200_tracks.jsonl

# 3. check and label every pair (about 5 seconds)
python3 verify/audit_pairs.py results/risk_top200_first26h.csv \
    ../IE421_data/top200_tracks.jsonl -o ../IE421_data/audit_top200.csv

# closest approach for a few aircraft, second by second
python3 verify/pair_cpa.py tracks.jsonl --from 2026-11-20T16:52:30Z --until 2026-11-20T16:55:30Z

# tests (28; no recording needed)
for t in verify/test_*.py; do python3 "$t"; done
```

Needs `pyModeS` (3.7), `numpy`, `pandas`.

One test (`test_positions_keep_their_own_time`) reads `verify/testdata_A3EED2.txt`,
29 seconds of one aircraft's raw messages cut from the recording. It is kept
out of git like all other data and the test is skipped without it. To
recreate it, extract `A3EED2` without `--compact` and write the `elapsed_s`
and `raw` of each position message between 17:31:45 and 17:32:14 UTC on
Nov 20, one pair per line.

## Results: top 200 pairs, first 26.5 hours

### Does an independent decoder reproduce the ranking?

Compared at the moment the ranking calls the closest (`t_min_range`):

| Outcome | Pairs | Meaning |
|---|---|---|
| agrees | 123 | Range within 0.1 NM and vertical gap within 150 ft |
| ranking dead-reckoned | 58 | No position report within 10 s of that moment. The ranking carried a report up to 20 s old forward in a straight line, so its "closest the pair actually came" figure is an extrapolation there, not a measurement |
| cannot check | 15 | Too little track data |
| no position in tracks | 3 | The ranking has a position where pyModeS resolves none (ranks 105, 121, 198) |
| disagrees: vertical | 1 | Rank 69, see below |

Where both decoders have fresh positions they agree in every case but one.

### What the 200 pairs are

| Label | Pairs | Of which ranked "encounter" |
|---|---|---|
| never close (never inside 1 NM and 1,000 ft in the tracks) | 104 | 20 |
| vertical 500 ft (never under ~500 ft apart while within 1 NM) | 30 | 29 |
| airfield traffic (both low, within 5 NM of the same small airfield) | 23 | 20 |
| no data | 15 | 5 |
| vertical 1,000 ft | 12 | 12 |
| unexplained | 10 | 10 |
| parallel approach (O'Hare) | 4 | 4 |
| close pass (inside 0.25 NM and 500 ft at the same second) | 2 | 2 |

- 117 of the 200 pairs are two private aircraft; 47 are two airline-style
  callsigns. No airline pair is a close pass.
- The 2 close passes are one event: N61US crossing 250 ft beneath a
  two-aircraft formation (N314PB, N968DK) near DeKalb at 16:54:04 UTC on
  Nov 20, about 130 ft and 190 ft horizontally. Confirmed by both decoders.
- 20 pairs the ranking calls encounters were never inside the alert volume in
  the independently decoded tracks. Most of these rest on dead-reckoned
  positions.

## Things found along the way

1. **The course's example pyModeS script loses positions.** pyModeS's
   `PipeDecoder` withholds an aircraft's first positions until three agree,
   then fills latitude/longitude into result objects it already returned. The
   example script writes each result immediately, so it never sees them.
   Reproduced with two real messages in `test_extract_tracks.py`. This is very
   likely the "positions pyModeS leaves blank" noted in the top-level README.
2. **Keeping pyModeS's result objects instead is worse.** When it solves an
   even/odd pair it writes the one position (valid for the later message)
   into both, overwriting the earlier message's own position: 64% of
   positions came out as exact repeats of their neighbour. `extract_tracks.py`
   copies each result at once and accepts a late position only for the later
   message of a pair.
3. **`min_range_nm` is not purely "actual".** The top-level README describes it
   as the closest the pair actually came, with no prediction. It is computed
   from positions dead-reckoned up to 20 s (`--max-age`), which is where 58 of
   200 figures come from.
4. **Rank 69, altitude.** For N35213 (A3EED2) at 17:32:10 UTC on Nov 20 the
   ranking has 1,358 ft; pyModeS has 1,200 ft, from reports arriving twice a
   second and consistent with the aircraft's own descent rate. This aircraft
   sends altitude in the older 100 ft Gillham code (Q bit 0) in all 3,227 of
   its position messages. Worth comparing the converter's rows for this
   aircraft over 17:31:45 to 17:32:14.
5. **Two bugs in these scripts, found by review and fixed:** frames following
   one that ended in an escaped `0x1A` were dropped (0.37% of messages), and
   the "do not interpolate across gaps" guard was disabled by a time-unit
   mismatch.

## Limits

- First 26.5 hours and the published top 200 only. The 5-day ranking has not
  been audited.
- Recording start time is taken from the file name read as US Central. If it
  is UTC, every clock time shifts by 6 hours; separations do not change.
- Airport positions are a small built-in table of approximate coordinates,
  used only with radii of 5 NM or more.
- Airborne positions only. pyModeS leaves 41,563 of about 930,000 position
  messages for these aircraft unresolved (mostly single messages with no
  recent reference), which is why some pairs cannot be checked.
- Labels are rules of thumb with thresholds on the command line. "Unexplained"
  means no rule fired, not that anything unsafe happened.
