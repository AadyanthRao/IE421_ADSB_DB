# What does a second antenna add? (Dec 8 recording)

The Dec 8 recording has two channels of one radio (rx1, rx2), 19.5 minutes each,
2.4 million samples per second. This note only counts messages, positions and
gaps. Nothing here ranks or scores close approaches (TEAM_STATUS.md, rule 1).

## Answer

Compared with rx1 alone (the better channel), adding rx2 gives:

| | rx1 | rx2 | Both heard | Together | Gain over rx1 |
|---|---|---|---|---|---|
| All transmissions | 424,462 | 307,346 | 181,392 | 550,416 | +30% |
| ADS-B (DF17) | 108,108 | 79,952 | 44,903 | 143,157 | +32% |
| Airborne positions | 32,712 | 27,934 | 15,230 | 45,416 | +39% |
| Airborne aircraft with a position | 135 | 116 | 108 | 143 | +6% |

So the second antenna adds few new aircraft, and many more reports of aircraft
already seen.

## Gaps

Gaps over 10 s between positions, for the 94 aircraft while both antennas were
tracking them:

| | rx1 | rx2 | Together |
|---|---|---|---|
| Number of gaps | 374 | 372 | 296 |
| Seconds inside gaps | 14,150 | 16,236 | 9,046 |

That is 36% less blind time than rx1 alone (95% range 29% to 44%). rx2 fully
closed 39% of rx1's gaps. Over whole tracks (140 aircraft) blind time falls 21%
but the number of gaps rises from 757 to 802, because long gaps get split.

## Why it helps: direction

The antennas favour different sides. Within 40 NM, rx2 adds little to the
north-west (+2%, 43 aircraft in a 45-degree sector) and brings the total to about
three times rx1's to the south-east (8 aircraft; a rough figure).

## Two decoders agree

The table above is from our own demodulator, with no error correction. The team's
conversion tool (`tools/recordings.py`, Group 09's `adsb-demod`) on the same file:

| | rx1 | rx2 |
|---|---|---|
| Messages | 462,802 (9% more) | 333,212 (8% more) |
| Aircraft with a position: tool / ours / in both | 137 / 135 / 132 | 115 / 116 / 113 |

`tools/merge_receivers.py` on the tool's output drops 205,989 duplicates and keeps
590,025 messages (+27% over rx1). An independent count of rx2 messages with an rx1
message of the same aircraft and format within 20 microseconds gives the same
205,989, and no position is left twice in the merged folder.

## Method and checks

- Messages were paired by identical bits within 0.3 ms; 99.98% of pairs agree
  within 2 microseconds. Pairing by chance is about 0.5% (982 pairs when rx2 is
  shifted by 1 s).
- A second count from the message lists with a new pairing gave the same numbers.
- All 43,437 positions compared with pyModeS agree.

## Limits

- One evening, 19.5 minutes, one site, one pair of antennas of unknown type and
  placement. This measures this pair, not any second antenna.
- Both channels share one clock, so nothing here tests two separate radios.
- Replies other than DF11/17/18 have no independent address check; roughly 180 in
  rx1 may be false.
- The channels are sample-synchronous (lag under 0.1 sample, steady phase), so
  direction finding looks possible if the antenna spacing is known. Not tried.
