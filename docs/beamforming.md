# Beamforming the two antennas

The professor's Pluto+ records two antennas, rx1 and rx2, on one radio. Their samples
are taken at the same instants from one oscillator, so they are **phase-coherent**: a
signal that reaches both antennas can be added in phase before decoding. That gains up
to 3 dB of signal-to-noise and decodes weak messages neither antenna gets alone.

It decodes **23% to 26% more ADS-B messages than merging what each antenna decoded**
(`tools/merge_receivers.py`), on three different days. Decoding the same streams with
the coherence destroyed (rx2 delayed 1 s) gains only 2% to 3% over the merge, so the
gain comes from adding the signals in phase.

| ADS-B messages, no error correction | Merge | Beamformed | vs merge | Control vs merge | Who |
|---|---|---|---|---|---|
| Dec 9, three 33 s slices (98 s per antenna) | 27,233 | 34,402 | **+26.3%** | +2.3% | Aadyanth |
| Dec 8, 60 s from 5 min in | 8,716 | 10,874 | **+24.8%** | +2.9% | Sahil |
| Dec 14, Pluto+ pair, first 60 s | 7,971 | 9,830 | **+23.3%** | +2.2% | Sahil |
| Dec 14, Pluto+ pair, all 288 s through `convert` | 41,061 | 51,268 | **+24.9%** | | Sahil |

The gain over rx1 alone is larger but not stable: it depends on how weak rx1 is
(+60% on the Dec 9 slices, +107% on Dec 14, where rx1 is the weaker antenna). Quote
the gain over the merge. The Dec 9 counts are in `results/beamforming_dec09.txt`;
Sahil's runs are in his review of PR #40.

**Not in the fair test** (team, Dec 19): the plan uses rx1 and merged; this tool is
merged after the test, and any beamformed result is reported as an update.

## Use

```bash
python3 tools/beamform.py check   RX1 RX2                    # are the two channels aligned and coherent?
python3 tools/beamform.py decode  RX1 RX2 -o OUT.beast       # one pair -> one Beast file
python3 tools/beamform.py compare RX1 RX2 --control          # counts: rx1, rx2, merge, beams, control
python3 tools/beamform.py convert ~/uploads --out ~/bf_work  # every rx1/rx2 pair -> Parquet (receiver "bf")
python3 tools/join_recordings.py ~/bf_work/recordings_bf.csv --out ~/joined   # -> ~/joined/20261209_bf
```

`convert` finds pairs the way `tools/recordings.py scan` reads the uploads: same name
time, same name apart from the receiver token (rx1, rx_1, RX-2, ...), also inside zip
and tar archives (streamed, nothing extracted), and also when rx1 and rx2 sit in
different folders or archives. It makes the same length check as `recordings.py convert`
(`--ignore-length` to override) and lists every raw file it leaves out, with the reason.
It writes one Parquet folder per pair and `recordings_bf.csv`, which `join_recordings.py`
turns into one folder per day. It needs Group 09's `adsb-demod`, like `recordings.py`.
`--skip-existing` resumes a long run. Nothing is ranked or scored.

It runs 10 decoder passes, each on its own core when there are enough: about twice as fast
as real time on 2 cores, and about 9 times on 8 cores (Sahil: Dec 14's 288 s pair through
`convert` in 33 s). Dec 9 (3 h 15 min) takes roughly 20 minutes to 1.5 hours.

## How it decodes

1. **Scale.** rx2 is scaled to rx1's noise level: the median |sample| of the nonzero samples, from the first second in which most samples are nonzero.
   - If a channel starts silent, the stretch before a level is found is combined unscaled and reported.
   - Levels more than 4× apart are reported too: something is wrong with one channel. Both levels go in the CSV notes.
2. **Beams.** Eight fixed beams are formed: beam k = (rx1 + e^(2πjk/8) · rx2) / √2.
   - An aircraft's phase difference between the antennas depends on its direction, so it lands within 22.5° of one beam. That costs at most 0.17 dB of the 3 dB (cos² 11.25°).
   - A beam that points the wrong way only adds noise, but some other beam points the right way.
3. **Single antennas too.** rx1 and rx2 are also decoded on their own. An aircraft that one antenna barely hears would only get the other antenna's noise from a beam.
4. **Decode.** Each of the 10 streams goes through `adsb-demod`, streamed 1 s at a time, so a 1 GB piece is never all in memory.
   - The samples are scaled as `adsb-demod` scales its own input, so rx1's frames and signal levels match the rest of the pipeline. A test checks this frame for frame for cs16, cs8 and cu8.
   - Frames kept from rx2 or a beam carry that stream's level, which is not on rx1's scale.
   - By default there is no error correction, the same as `recordings.py`. `--fix` turns on 1-bit correction.
5. **ADS-B only from the beams.** From the beams only DF17/18 frames are kept; they carry a full 24-bit parity check. Every other type (surveillance replies, DF11) comes from rx1 and rx2 alone.
   - Ten decoders would be ten chances for a reply with weaker checks to pass by luck, and each such reply also lets that address's unchecked replies through the converter for a minute.
   - `--beam-all-frames` keeps every type from the beams.
6. **Unite.** A frame is dropped when a frame with the same bytes is already kept within 20 µs.
   - Streams are taken in the order rx1, rx2, then the beams, so a message rx1 heard keeps rx1's copy and time.
   - One aircraft cannot send the same frame twice within 20 µs, because a frame lasts 56 to 120 µs. On Dec 9 the copies of one message in different streams were at most 61 ticks (5 µs) apart.
   - All streams count rx1's samples, so the output is one Beast stream on rx1's clock.

These rules were settled after a first exploratory count on the same three Dec 9 slices.
That count looked at message numbers only, as `TEAM_STATUS.md` allows, but the rules are
not pre-registered.

## Evidence

Dec 9, three 33 s slices (08:20, 09:57, 11:29), both antennas, ADS-B messages:

| Three slices | No fix (pipeline) | 1-bit fix |
| --- | --- | --- |
| rx1 alone | 21,461 | 24,141 |
| Merge of decoded rx1 + rx2 (today) | 27,233 | 30,285 |
| **8 beams + rx1 + rx2 (`decode` default)** | **34,402 (+26.3% vs merge)** | **37,736 (+24.6%)** |
| 8 beams alone | 32,535 (+19.5%) | 35,768 (+18.1%) |
| Control: 8 beams with rx2 delayed 1 s | 20,825 (−23.5%) | 23,076 (−23.8%) |
| Control, like-for-like: rx1 + rx2 + those beams | 27,866 (+2.3%) | 30,816 (+1.8%) |

- **The channels really are coherent.** `check` finds lag 0, and inside a message the phase difference between the antennas wobbles by a median of 9.5° (unrelated noise would give about 90°). Different aircraft sit at different phases all round the circle, as different directions should.
- **The gain comes from coherence, not from decoding 10 times.** The control delays rx2 by 1 s, so the antennas no longer line up. Its beams alone decode fewer messages than rx1 alone. With rx1 and rx2 added, like the default, it gets 2% over the merge; the coherent default gets 26%. Sahil found the same on Dec 8 and Dec 14 (control 2% to 3%).
- **Counting the control fairly.** With rx2 delayed, a message both antennas heard reaches the beams twice, 1 s apart, and both copies pass the 20 µs rule. `compare` drops the copy that comes 1 s after a kept one. Without this the control looked like +27% on its own (24% of its messages were such copies). Earlier drafts reported that inflated figure.
- **The extra messages are real.** The default keeps 7,169 ADS-B messages the merge does not have (no fix). A second, independent decoder, more1090 v0.2.0, ran on each antenna alone; it outputs no times, so its decodes were matched by bytes only.
  - 84% of the extra messages are byte-identical to a more1090 decode.
  - Counting only messages whose bytes the merge never decoded at any time, so that a repeated message cannot match by chance: 75% of 4,461.
  - 95% of the extra messages come from aircraft the merge already knew.
  - With `--fix`, the figures are 77%, 63% and 94% of 7,451.
- **Aircraft.** Aircraft with at least 5 messages, summed over the three slices: default +33%, merge +16%, control like-for-like +16% (no fix).
- **Positions too** (Sahil, Dec 14, all 288 s): located positions rx1 8,305, merge 11,769, beamformed 14,725 (+25% over the merge); aircraft with a position 58, 70, 83; time in gaps over 10 s, for the 52 aircraft with 10+ positions in all three, 1,863 s, 1,799 s, 1,511 s (−16% against the merge). One clip, so long gaps are cut off by its length.
- **Frame checks** (Sahil, Dec 14): every merged ADS-B frame is in the beamformed output; no frame repeated within 1 ms; 91% of the extra messages come from aircraft the merge already had 5+ messages from. The `convert` tables pass the merge's structure checks (unique, increasing `msg_id`, no orphan or duplicate child ids, no repeated positions).
- **Short replies.** The beams give no DF11 replies of their own (step 5), so the beamformed aircraft table only gains addresses from ADS-B frames. On the slices, DF11 addresses never seen in any ADS-B frame went from 76 (merge) to 46 (default), because the beams found ADS-B frames for more of them.
- **The tool reproduces the first experiment** to within 3 messages in 9,300. That experiment used whole-slice noise levels; the tool uses the first second.

The more1090 match was made with a scratch script, not in the repo, because more1090 is
not a dependency of this repo. It decoded each 32.8 s slice of each antenna at 8 Msps.
The default and merge frames are the ones `compare` counts.

## Limits

- **Only for coherent pairs.** It needs two channels of one radio. `check` says whether a pair qualifies. All three December days have a Pluto+ rx1/rx2 pair, and it works on each. Separate receivers, such as Dec 14's RTL-SDR, are not coherent: use `merge_receivers.py` for those.
- **Short tests.** Dec 9: 98 s per antenna; Dec 8: 60 s; Dec 14: the whole 288 s. A full Dec 9 run has not been done.
- **More messages is not yet better warnings.** Only a scored test would show that.
- **Ten decoder passes per recording instead of one.**
- **Memory.** The samples are streamed, but the decoded frames of one piece are held in memory until they are united: about 0.7 GB for a 20-minute piece at a busy hour. Split very long recordings first.
- **No timeout.** If an `adsb-demod` stays alive but stops reading, the tool waits. A decoder that crashes stops it cleanly.
- **Not in the fair test.** The plan (#34) uses rx1, with merged rx1 + rx2 as the second result. The team decided on Dec 19 to merge this tool after the test.
