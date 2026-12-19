# Beamforming the two antennas

The professor's Pluto+ records two antennas, rx1 and rx2, on one radio. Their samples
are taken at the same instants from one oscillator, so they are **phase-coherent**: a
signal that reaches both antennas can be added in phase before decoding. That gains up
to 3 dB of signal-to-noise and decodes weak messages neither antenna gets alone.

On three 33 s slices of Dec 9 (98 s per antenna, no error correction, as the pipeline
runs), this decodes **60% more ADS-B messages than rx1 alone**, against 27% for merging
what each antenna decoded (`tools/merge_receivers.py`). The counts are in
`results/beamforming_dec09.txt`.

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

It runs about twice as fast as real time on a 2-core machine: 10 decoder passes, each on
its own core when there are enough. Dec 9 (3 h 15 min) takes roughly 1.5 to 3 hours.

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

## Evidence (Dec 9, three 33 s slices, both antennas)

| ADS-B messages, three slices | No fix (pipeline) | 1-bit fix |
| --- | --- | --- |
| rx1 alone | 21,461 | 24,141 |
| Merge of decoded rx1 + rx2 (today) | +26.9% | +25.5% |
| 8 beams | +51.6% | +48.2% |
| **8 beams + rx1 + rx2 (`decode` default)** | **+60.3%** | **+56.3%** |
| Control: 8 beams with rx2 delayed 1 s | −3.0% | −4.4% |
| Control, like-for-like: rx1 + rx2 + those beams | +29.8% | +27.7% |

- **The channels really are coherent.** `check` finds lag 0, and inside a message the phase difference between the antennas wobbles by a median of 9.5° (unrelated noise would give about 90°). Different aircraft sit at different phases all round the circle, as different directions should.
- **The gain comes from coherence, not from decoding 10 times.** The control delays rx2 by 1 s, so the antennas no longer line up. Its beams alone decode fewer messages than rx1 alone. With rx1 and rx2 added, like the default, it gets +30%, three points over the merge. The coherent default gets +60%. Beamforming adds about 30 points.
- **Counting the control fairly.** With rx2 delayed, a message both antennas heard reaches the beams twice, 1 s apart, and both copies pass the 20 µs rule. `compare` drops the copy that comes 1 s after a kept one. Without this the control looked like +27% on its own (24% of its messages were such copies). Earlier drafts reported that inflated figure.
- **The extra messages are real.** The default keeps 7,169 ADS-B messages the merge does not have (no fix). A second, independent decoder, more1090 v0.2.0, ran on each antenna alone; it outputs no times, so its decodes were matched by bytes only.
  - 84% of the extra messages are byte-identical to a more1090 decode.
  - Counting only messages whose bytes the merge never decoded at any time, so that a repeated message cannot match by chance: 75% of 4,461.
  - 95% of the extra messages come from aircraft the merge already knew.
  - With `--fix`, the figures are 77%, 63% and 94% of 7,451.
- **Aircraft.** Aircraft with at least 5 messages, summed over the three slices: default +33%, merge +16%, control like-for-like +16% (no fix).
- **Short replies.** The beams give no DF11 replies of their own (step 5), so the beamformed aircraft table only gains addresses from ADS-B frames. On the slices, DF11 addresses never seen in any ADS-B frame went from 76 (merge) to 46 (default), because the beams found ADS-B frames for more of them.
- **The tool reproduces the first experiment** to within 3 messages in 9,300. That experiment used whole-slice noise levels; the tool uses the first second.

The more1090 match was made with a scratch script, not in the repo, because more1090 is
not a dependency of this repo. It decoded each 32.8 s slice of each antenna at 8 Msps.
The default and merge frames are the ones `compare` counts.

## Limits

- **Only for coherent pairs.** It needs two channels of one radio. `check` says whether a pair qualifies. Separate receivers, such as the RTL-SDR on Dec 14, are not coherent: use `merge_receivers.py` for those.
- **Small test.** It was tested on 98 s per antenna, at three times of day on one day.
- **Ten decoder passes per recording instead of one.**
- **Memory.** The samples are streamed, but the decoded frames of one piece are held in memory until they are united: about 0.7 GB for a 20-minute piece at a busy hour. Split very long recordings first.
- **No timeout.** If an `adsb-demod` stays alive but stops reading, the tool waits. A decoder that crashes stops it cleanly.
- **Not in the fair test as frozen.** The draft plan (#34) uses rx1, with merged rx1 + rx2 as a second result. A beamformed result would be a third, frozen before anything is scored. That is the team's decision, and the team has agreed no new features before the fair test, so this waits for that decision.
