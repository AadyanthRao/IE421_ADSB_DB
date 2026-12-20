# Close-Approach Monitor

**Warning before two aircraft come close, from a radio on a windowsill.**

IE 421, University of Illinois Urbana-Champaign, Fall 2026. Professor David Lariviere.
Group 24: Sahil Aggarwal, Aadyanth Rao, Aryan Patel, Rishi Attarde. December 20, 2026.

## In one minute

Every aircraft broadcasts its own position by radio, about twice a second, and anyone can receive it. We recorded that traffic over Chicago from a window of the university's lab and built a system that watches every pair of aircraft and warns when two of them are likely to come close.

It has the same shape as a trading system: a raw feed arrives, it is decoded, a decision is made every few seconds, and afterwards the decision has to be checked honestly against what really happened.

![The monitor replaying one morning](img/report/monitor.png)

*The monitor replaying the morning of December 9. A warning is on for a Cessna 172 and a Falcon 50 jet; the panel on the right shows the chance rising as they converge.*

| What | Result |
|---|---|
| Traffic in one morning (3 h 15 min) | 1,185 aircraft |
| Pairs that came close (within 1 NM and 850 ft) | 187 |
| Of those, warned beforehand | 171 (91%) |
| Typical warning time | 99 seconds (median) |
| Time to check every pair once | 14 milliseconds |
| False warnings, against the standard straight-line method | 25.5% against 39.1%, on a recording the model had never seen |

Three things about how to read these numbers:

- **Close does not mean unsafe.** Training aircraft circling one airport come close all day. Our data cannot show whether any rule was broken.
- **We say what we do not know.** For 480 of the 745 warned pairs, one aircraft landed or left reception, so the outcome cannot be known. Those are reported as unknown, not as hits.
- **It is a small sample.** The headline test is one morning. It shows the direction of the result, not its exact size.

**Where to look.** The product is described in the next section. Sections 1 to 3 explain the data and the method. Section 4 has the results and the test. Section 5 answers the questions Professor Lariviere raised during the term. Sections 6 and 7 cover the camera and the second antenna. Sections 8 to 10 say what did not work, what limits the results, and what is left.

## The product

The monitor is one command and one web page. The command replays a recording through the same engine that runs live, and writes a single file. The page plays that file back, with no internet connection.

- **Map.** Every aircraft heard at that moment. A dashed amber line joins a pair with an active warning. A red line means the pair has been seen within 1 NM and 850 ft.
- **Warnings now.** For each warned pair: the chance of coming close, the time to the closest point, the distance and the height gap.
- **One pair in detail.** How the chance, the distance and the height gap developed, and how it ended.
- **Scoreboard.** Counted from the run itself. A "so far" column follows the clock and never states an outcome before it can be known.
- **Summary page.** Charts counted in the browser from the same file.
- **Live mode.** The same page follows a running receiver and updates every few seconds.

![Summary page](img/report/monitor_summary.png)

*Part of the summary page for December 9: how far ahead the warnings came, what happened after each warning, and how often a stated chance came true.*

**What each outcome means.** After a warning, a pair is counted in one of four ways.

| Outcome | Meaning | Warned pairs, Dec 9 |
|---|---|---|
| Came close | Seen within the limits after the warning began | 143 |
| Already close | Already within the limits when the warning began, so it was not a forecast | 21 |
| Did not come close | Followed for five more minutes and stayed outside | 101 |
| Not known | An aircraft was no longer received, or the recording ended | 480 |

**How we know the page is right.**

- The 1,839 warnings it shows are byte-for-byte the ones the live tool writes for the same recording.
- The 187 close approaches are the same events, to the second, as in the fair test of section 4.
- At every 5-second step of the recording, what the page displays was compared with an independent recount of the data file: no differences.
- An independent review of the first version found real faults, for example that it could call a pair "close" from a projection and not from what was observed. Those were fixed before release, and the headline went from 176 to 171 warned as a result.
- No radio address or tail number is written to the file. A call sign is shown only for operators with at least two aircraft in the recording; everything else is shown by aircraft type.

Live mode was tested on 15 minutes of a recording played back at its real speed: it produced the same 44 warnings as the existing live tool, and the picture was about 3 seconds behind the newest data. It has not yet been run against the lab's receiver or for many hours.

How to run it: [monitor/README.md](../monitor/README.md).

## Summary of the findings

- **Where aircraft come close.** In five days of November recordings we measured 296 close approaches (within 1 NM and under 900 ft of height). In 277, both aircraft were private or training aircraft. The area around DuPage airport had the most.
- **Warning ahead works, with many false warnings.** Using the altitude and heading that aircraft broadcast from their autopilot cut false warnings from 70.7% to 62.4% on the November test days, at the same share of dangerous moments caught. Most warnings are still false, and they are mostly about small aircraft.
- **It held up on unseen data.** With the plan fixed and published before scoring, the same change cut false warnings from 39.1% to 25.5% on a new recording. Two other ideas, learned routes and an 850 ft limit, were not proven.
- **It runs live.** On a full day the warnings came before 89% of the close approaches, a median of 106 s ahead. Checking every pair takes about 10 to 14 ms; the delay in the chain as built is 2 to 10 s and comes from how the data is handed over.
- **A Kalman filter alone did not help.** ADS-B positions are already precise. What limits the forecast is what the pilot does next.
- **The radio matches the sky.** In a night video from the same window, all six moving lights matched a different aircraft on the radio, to within about a degree.
- **Two antennas are better than one.** Adding their raw signals in phase (beamforming) gave about 25% more messages than merging what each decoded alone, and an aircraft's position predicts which beam it falls in.

## 1. Question and data

We asked three things. Where and between whom do aircraft come close? Can we warn before it happens? Are the radio positions right?

| Recording | Length | Used for |
|---|---|---|
| Nov 19 to 24, 2026 | 123.4 hours, 171.8 million messages, 11,031 aircraft | Close approaches, warnings |
| Dec 8, 2026 | 19.5 minutes, two antennas | Value of a second antenna |
| Dec 14, 2026 | 288 seconds, three receivers and 4K night video | Check against video |

The November recording has 18.5 million airborne position messages, and 99.4% of them could be located.

Reception is uneven. Low aircraft north of O'Hare were hardly received, so close approaches there would be missed.

## 2. How the system works

```mermaid
flowchart LR
    A[Radio recording] --> B[Decoder, C++]
    B --> C[(Parquet tables)]
    C --> D[(PostgreSQL)]
    C --> E[Ranking of pairs]
    C --> F[Prediction experiments]
    C --> G[Check against video]
    C --> H[Live warning engine]
    H --> I[Monitor page]
```

**Decoder.** We did not write the message decoder. The Beast framing, the clock handling and the Mode S / ADS-B decoding are from IE 421 Group 09's public repository, which is named [IE421-G19-ADSB](https://github.com/ryan-air/IE421-G19-ADSB). We added position tracking per aircraft, filtering of unconfirmed addresses, the tables, the database and the analysis.

**Check of the decoder.** On 1.08 million frames, callsign, position, speed, track and climb rate agreed with pyModeS in every case. Airborne altitude agreed on 127,081 of 127,082.

**Ranking.** Every 5 seconds, the program moves each aircraft forward in a straight line for up to 5 minutes. It finds the closest point of each pair and estimates the chance of coming within 1 NM and 1,000 ft. The better prediction versions in section 3 are experiments. The ranking does not use them yet.

**Check of the ranking.** We rebuilt the tracks of the top 200 pairs with pyModeS. This exposed real errors in our first version. Its rank 2 was false: rebroadcast messages under one aircraft's address were in fact following the other aircraft of the pair. After the fixes, 139 of 200 pairs agree and none disagree. For 56 pairs the ranking relies on a position carried forward, not measured, and 5 cannot be checked.

## 3. The warnings and how they were tested

A warning is correct if the pair then comes inside the danger volume within 5 minutes. We compared six versions:

- **current:** straight line from the latest report.
- **retuned:** the same, with its error sizes tuned. This is a control.
- **kalman:** a Kalman filter, then a straight line.
- **kalman+:** also finishes turns and climbs gradually.
- **autopilot:** kalman+, and aircraft go to the altitude and heading selected on the autopilot.
- **roads:** autopilot, and aircraft tend to go where earlier ones went.

All settings were tuned on Nov 19 and 20. Scoring was on Nov 21 to 24. The main score was fixed before that: the share of false warnings when every version catches as many danger samples as the current one does at its 10% threshold.

**How far to trust this.** The test days are no longer fresh. They have been scored for all six versions, and again for later experiments. Nov 23 had also been used earlier to test the current model. We wrote a script for one fair test. It fixes the days, settings and code in advance, refuses days already used, and scores once. It was run once, on Dec 19; the result is in section 4.

**What is counted.** Predictions are repeated every 5 seconds, so one pair can produce many warnings. The false-warning share is a share of these repeated warnings, not of pairs.

## 4. Results

### Close approaches

This count uses its own limits: within 1 NM and less than 900 ft, both aircraft above 1,500 ft pressure altitude. That is the height an aircraft reports from air pressure. On these days it differed from the height above sea level by up to about 360 ft. It uses measured positions, not predictions.

**Table 1. Everything inside 1 NM and 1,000 ft, Nov 19 to 24**

| Kind | Events |
|---|---|
| Close approaches | 296 |
| Normal 1,000 ft height spacing (900 ft or more) | 250 |
| Together for over a minute (formation, same circuit) | 36 |
| Airliners side by side near O'Hare | 5 |
| Total | 587 |

- Of the 296, 29 were within 0.5 NM and 500 ft.
- In 277, both were private or training aircraft. In 15 there was one of each kind, and in 2 both were airline or company aircraft. Two could not be decided.
- One example: Plane A and Plane B came within 0.28 NM and 50 ft, fully received. Plane B had turned left by about 50 to 60 degrees just before. We do not know why, or whether the pilots saw each other.
- Another 153 possible meetings, in reception gaps or just outside the limits, are not counted.

Eight events were recomputed from raw reports. They agree within 0.04 NM and 45 ft.

![Map of close approaches](img/report/fig1_map.png)

### Warnings

**Table 2. Nov 21 to 24. Danger: within 1 NM and 1,000 ft, above 1,500 ft. 5.8 million predictions, 352 real entries**

| Version | False warnings | Difference from current, points (95% interval) | Entries warned | Median warning time |
|---|---|---|---|---|
| current | 70.7% | | 259 | 123 s |
| retuned | 74.7% | +4.0 (+0.2 to +6.8) | 286 | 118 s |
| kalman | 71.6% | +0.9 (-2.7 to +3.9) | 279 | 117 s |
| kalman+ | 68.1% | -2.5 (-5.4 to 0.0) | 272 | 118 s |
| **autopilot** | **62.4%** | **-8.2 (-11.5 to -4.8)** | 271 | 116 s |
| roads | 60.5% | -10.2 (-13.5 to -7.3) | 281 | 125 s |

**`autopilot` is the version we would use.** It was better than the current one on each of the four days, though on Nov 24 the gain was within the margin of error. On the nights between, which had not been scored before, the gain was only 1.9 points (interval -8.5 to +4.3). That proves nothing, as there were only 29 entries.

**`roads` looks better in the table but is not proven better than `autopilot`.** Compared directly, at a slightly different catch rate, it gives 63.4% false against 66.0%, a gain of 2.5 points (interval 0.5 to 5.1). Nearly all of that comes from one day, Nov 21. With a high bar, for few but confident warnings, it is clearly worse: 37% false against 27%.

**The percentages cannot be read as probabilities.** Where `autopilot` says 37% on average, 73% really entered. It ranks warnings better than it states their chance. With the 850 ft line and the low-altitude rule, a conversion chart fitted on Nov 19 alone predicted Nov 20 well: where the model said 14%, the chart said 34% and 32% really entered; at 36% it said 84% and 84% entered. Part of this gap is by definition: the score is the chance of being inside at one moment, the outcome is being inside at any moment in five minutes. The chart is for showing numbers. It does not change the order of the warnings. Refitted on all of Nov 19 and 20 (362 close approaches from 307 pairs), the model's numbers run about 2.3 times low between 0.05 and 0.5.

**Where the warning line sits matters more than we assumed.** We warn at a score of 0.10, a number that was never chosen from data and that really means about a 1 in 4 chance. On the two tuning days, a line at 0.20 removes 59% of the pairs that are warned and never come inside (531 to 218) and keeps 310 of the 327 warned close approaches, for about 30 s less lead (median 115 s to 84 s). Chosen on Nov 19 and applied to Nov 20, or the other way round, the answer is the same (0.20 and 0.19). Counting only warnings at least 30 s ahead, the line at 0.20 keeps 88%, not 95%. Requiring the score to stay above 0.10 for 5 to 10 s instead is worse: for the same cut in nuisance pairs it misses 16 to 28 more close approaches. These are tuning days, and the rule we used to pick 0.20 was written after seeing the table, so this is a reason to choose the line on purpose before the next fair test, not a result.

**A low figure is not an all-clear.** In a separate 12-hour test of the current model on all traffic, 47 of the 85 pairs that entered had at some point been given less than 0.1%.

![False warnings by version](img/report/false_alarms.png)

### The fair test on a new recording

The plan was frozen and posted to the team before anything was scored: commit `44aefa1`, fingerprint `40ba3acae5fe9825`, recordings of Dec 8 and Dec 9, the first antenna as the main result and the two antennas merged as a second one, three questions, the warning line at 0.10. One teammate scored it once. A second teammate reran it on another computer from the same tables and got the same output to the last digit, for both antennas.

| Question | False warnings, old | False warnings, new | Difference (95% interval) | Verdict |
|---|---|---|---|---|
| `autopilot` against `current` | 39.1% | 25.5% | −13.6 (−19.7 to −7.9) | better |
| `roads` against `autopilot` | 33.7% | 33.7% | −0.1 (−2.1 to +2.0) | not proven |
| 850 ft against 1,000 ft | 37.6% | 36.6% | −1.0 (−3.1 to +0.8) | not proven |

Each row compares the two versions at the same share of dangerous moments caught, which is why the "old" figure differs between rows. There were 187 close approaches, and `autopilot` warned before 171 of them. With the two antennas merged there were 190, and the three verdicts are the same (44.7% to 29.8%, −14.9, interval −21.5 to −8.7).

**How far to trust it.** Four things limit this result.

1. *It is one morning, not two days.* The Dec 8 recording is 19.5 minutes long and contains no close approach, so every one of the 187 comes from Dec 9 between 14:20 and 17:35 UTC. Split by hour, the difference is negative in all four hours (−27, −23, −9 and −12 points), and the interval excludes zero in three of them.
2. *The traffic is not like November's.* The 187 close approaches come from 152 pairs. In 115 of those, both aircraft are light aircraft, mostly Cessna 172s, and most are near two training airports (DuPage and Lewis University) at about 1,000 to 1,800 ft. That is circuit training. All 11 pairs of two large aircraft are at O'Hare's latitude, about 0.9 NM apart at nearly the same height, which is the pattern of landings on parallel runways. So the test mostly asks "does the model anticipate routine close traffic", not "does it catch rare conflicts".
3. *The intervals are too narrow, by about half.* They treat the 152 pairs as independent. They are not: 138 aircraft make up those pairs, and some appear in up to 9 of them. We measured this afterwards ([studies/interval-units.md](studies/interval-units.md)). Drawing aircraft instead of pairs gives −25.0 to −3.3 points, against −19.7 to −7.9. Drawing blocks of 10 to 30 minutes gives about −22.5 to −7. Leaving out any single aircraft keeps the difference between −15.1 and −12.0. So the verdict holds, and the honest statement of size is "between 3 and 25 points fewer false warnings on this morning".
4. *The false-warning percentages cannot be compared with November's.* Close approaches were far more frequent here (187 in 3.25 hours against 133 and 229 on the two November tuning days), so a warning is more likely to come true whatever the model does. 25.5% here and 62.4% there are different populations, not an improvement.

What the test does settle: the gain from the autopilot data was not an artefact of tuning on November. What it leaves open: learned routes and the choice between 850 ft and 1,000 ft, where the differences are about one point and inside the noise.

### Where to draw the danger line

We first used 1,000 ft. That was a poor choice. Airliners are normally spaced 1,000 ft apart, and altitude is sent in 25 ft steps, so a correct pair sometimes shows 975 ft. Two large aircraft were inside 1 NM and 1,000 ft 141 times, and 136 of those never went below 950 ft. An autopilot may wander about 65 ft, so normal spacing can shrink to about 845 ft as reported. We therefore moved the line to 850 ft.

**Table 3. `autopilot`, Nov 21 to 24. Danger is 850 ft in both columns, 1,500 ft cutoff kept, same share of dangers caught**

| | Warns at 1,000 ft | Warns at 850 ft |
|---|---|---|
| False warnings | 74.1% | 66.6% (difference -10.0 to -5.5 points) |
| Warned pairs of two large aircraft | 189 | 102 |
| Entries warned, of 284 | 228 | 232 |

Do not compare Table 3 with Table 2. A different danger line gives a different set of real dangers. These are the same used days, but nothing in this table was tuned on them.

## 5. Answers to the professor's questions

**Does a Kalman filter help?** Not by itself. ADS-B already sends precise position and velocity, so there is little noise to remove. Two minutes ahead, the median position error was 0.30 NM with and without it (tuning days). Modelling turns may help a little, but the interval touches zero. What limits us is what the pilot does next.

**Do the autopilot messages help?** Yes, this is our clearest gain. On Nov 20, 89% of aircraft sent a selected altitude, often with a heading. When a level aircraft had an altitude selected within the last 15 seconds, 91% had moved towards it two minutes later. After a new heading, predicting the turn was 5 degrees off a minute later, against 34 for keeping the old course (medians, airliners and others that do not report a navigation mode). Both figures are from the tuning days. Over `kalman+` the gain is 5.6 points (3.7 to 7.6), most of it from altitude. In about one in five real entries, neither aircraft sends these settings.

**Do FAA rules and "roads" help?** Published FAA routes did not. Where no earlier aircraft had passed, following them gave a median error five minutes ahead of 3.2 NM on arrivals, against 2.6 for `autopilot`, and 2.9 against 2.1 on approaches. Paths learned from earlier aircraft work well for airliners below 10,000 ft: the median error falls from 6.3 to 1.8 NM where at least three earlier aircraft are available, which is half of the moments. Private aircraft seldom repeat a path. Only 7% of their moments below 10,000 ft had three. They are also most of the close approaches, so this helps least where it is needed most. We did not test whether aircraft followed FAA rules.

**How far off are the false warnings?** Two airliners mostly miss the limit in height: they pass at about their normal 1,000 ft spacing. Two private aircraft mostly miss it sideways, passing somewhat outside 1 NM. The figure shows this for `autopilot` with the old 1,000 ft line. It counts repeated warnings, not pairs. This is why the danger line matters for airliners and much less for private aircraft. Counting each pair once, two airliners passed a median of 1.0 NM and 1,025 ft apart (191 pairs), and two private aircraft 1.6 NM and 575 ft (427 pairs).

![Distances in false warnings](img/report/false_distances.png)

**Are there hotspots near airports?** Yes. Within 5 NM of DuPage there were 67 of the 296 events and 12 of the 29 closest. Allowing for traffic, that is 113 events per 100 aircraft-hours (95% interval 88 to 144), against 21 (18 to 25) away from airports. DeKalb (73) and Lewis (63) also look high, but their intervals overlap DuPage's, so we cannot rank the three. Crowded air means more chance meetings, not unsafe flying. The intervals assume independent events, so the real uncertainty is larger.

**At what height is the risk?** Low. 273 of the 296 were below 3,000 ft. Above 5,000 ft there was one event in 3,831 aircraft-hours. As a height difference between two aircraft, we now treat less than 850 ft as close, for the reasons in section 4.

![Who and how high](img/report/fig4_who_height.png)

**Where should the low cutoff be?** A flat 1,500 ft cutoff is crude, and as a pressure altitude it also moves with the weather. It hides most airport-circuit flying, and some pairs came closer below it. We built a rule based on height above the nearest airport. A pair is left out only if both aircraft are within 5 NM of an airport and under 1,000 ft above it, or if one is on the ground. With it, the checked pairs that really got close go from 269 to 494, and the warned pairs from 949 to 1,396. So it sees more, and it also warns more. Its false-warning share cannot be compared with Tables 2 and 3. The rule is optional in the code and is not the default.

**Is it mostly large aircraft?** No, the opposite. Over the six November days, with the 850 ft line and the low-altitude rule, 94% of `autopilot`'s warnings and 97% of the close approaches involve no large aircraft (over 75,000 lb), although such pairs are only 52% of the predictions. For two large aircraft, 117 pairs were warned about and 113 never came inside (87% of those warnings false); all 4 real close approaches between two large aircraft were warned. For pairs without a large aircraft, 46% of warnings were false. So for airliners the system is today a nuisance alarm, and its useful signal is among light aircraft. This describes used days; it is not a test.

**What are the false warnings?** On Nov 19 we sorted `autopilot`'s false warnings into 139 separate episodes. 112 involved a general-aviation aircraft and 91 were between two of them. 49 came within 0.5 NM and 300 ft of the danger volume, so they were near misses of our own definition rather than wrong. Only 1 was a pair on parallel finals. We reran this from scratch and got the same counts.

**What about helicopters and aircraft types?** The old cutoff hid most close pairs with a helicopter. With the new rule, close pairs with a helicopter go from 10 to 61, and pairs of a large aircraft and a helicopter from 2 to 10. These are small numbers, and close is not unsafe here either. Helicopters are still predicted like airplanes. Among airline or company pairs inside 1 NM and 1,000 ft, 158 of 165 kept at least 900 ft of height. The other seven were five side by side near O'Hare, one apparent go-around at Midway, and one pair 850 ft apart.

**How fast is it, and does it run live?** The `autopilot` model now runs on a stream of reports (`risk/live_engine.py`, `live/live_warnings.py`), with the same maths as the evaluation: on two windows of two hours the live and the evaluated risks agreed to nine decimal places on 1.5 million predictions. Replaying all of Nov 19 (4.6 million reports, up to 112 aircraft and 1,180 pairs at once), one evaluation of all pairs took 10.5 ms in the median and 30 ms at worst, every 5 s; taking in one report took 0.003 ms. The whole day replayed in under two minutes. So computing is not the obstacle.

On that day the live warnings came before 119 of the 133 close approaches (89%), a median of 106 s before (middle half: 52 to 161 s); 70% of those had at least a minute. Two more were warned only at the moment they came inside, which we do not count. They also flicker: 29% of warnings last one evaluation (5 s). Joining a pair's warnings that are under 30 s apart leaves 1,275 episodes. For 840 of them the outcome is unknown, mostly because an aircraft was not received long enough afterwards. Of the 435 with a known outcome 59% were false: 85% of those lasting 5 s or less, 47% of those lasting 30 s or more. Nov 19 is a tuning day, so this is a description.

**The delay is set by how the data is handed over, not by the computing.** `live/pi_ingest.py` receives the feed, writes it in periods, converts each period when it ends, and only then do the warnings see it. We measured the whole chain on one computer: a small server sent 15 minutes of the Nov 19 recording over a network connection at the speed it was recorded, and we timed each warning from the moment its data left the server to the moment the warning was printed.

| Period | Delay, median | Delay, worst | Positions located | Pairs warned (of 25) |
|---|---|---|---|---|
| 2 s | 2.3 s | 3.1 s | 38% | 22 |
| 5 s | 5.6 s | 6.1 s | 65% | 22 |
| 10 s | 10.2 s | 11.1 s | 79% | 22 |
| 30 s | 20.3 s | 31.0 s | 91% | 23 |
| whole stream at once | not live | | 100% (48,489) | 25 |

So the delay is about one period plus half a second. Short periods have a cost: a position needs two messages of the same period to be located, and the pairing starts again in each period, so with 2 s periods only 38% of positions are located. In this one sample the warnings hardly suffered (22 of 25 pairs), but it is 15 minutes and 25 pairs. Against a median lead of 106 s, a delay of 2 to 10 s is affordable; the default period of one hour is not. The real fix is to keep the pairing across periods, or to hand over each message as it is decoded.

**Still not measured:** the radio and decoder on a real Raspberry Pi, and a real network. The server here stands in for the Pi's output port.

**Which altitude do we use?** Pressure altitude, for both aircraft of a pair, because the weather shifts both about equally. Almost all aircraft (99.7% of velocity reports) also send the difference to their GPS height, so we repeated the check with it. Of the 276 close approaches under 900 ft at the closest point, 269 still were by GPS height. The difference between the two methods was 50 ft (median). About 0.01% of position reports carry GPS height instead. The close-approach count leaves them out, but the warning scores in this report were made with them included. At most 20,161 of 13.9 million daytime predictions could be affected, one of them a real entry. We have not rescored.

## 6. Checking against video

![Radio against video](img/report/radio_vs_video.jpg)

*A frame of the night video. Yellow: a light found in the video. Purple: where the radio says that aircraft is.*

In one clip of 288 seconds, all six moving lights seen by the camera matched an aircraft on the radio, each a different one. Four were airliners and two were helicopters. The median direction error was between 0.13 and 1.40 degrees. The next best aircraft was at least 2.7 degrees away. Shifting the radio by 10 seconds raised the error of the five tracks that move enough to test to between 4 and 16 degrees.

**The first match was not automatic.** Code proposed 43 candidate tracks. An AI agent then looked at the pictures, chose six and marked their rough paths, and code measured them. This was done without seeing the radio data.

**It is automatic now, on this one clip.** A detector that uses only the video (`verify/detect_aircraft.py`) finds bright moving points, removes fixed lights, links points into tracks and rejects apparent motion of the whole picture. On the same clip it gave six tracks: the same six aircraft and no false track. Matched to the radio, each track again got a different aircraft, with median direction errors of 0.07 to 0.89 degrees. A third of its positions (2,468 of 7,365) are filled in between frames where the light was seen; using only the seen positions gives the same match (mean error 0.28 degrees either way). The video's time stamps needed a fixed shift of 0.65 s against the radio; taking frame times from the video file instead of the camera's log made no difference. **The detector was built on this clip, so this is not a test of it.** It works at night only.

Other weaknesses:

- It is one short clip with six aircraft.
- One match, a helicopter at 0.4 NM, only narrowly passed our 1.5 degree rule.
- One light hardly moved, so its match rests on direction alone.
- The person who fixed the pass rules had already seen one likely match.
- The 0.65 s time shift was found on this clip.
- One camera gives a direction, not a distance.

**Did the camera move?** The alignment is done once per clip, so a bumped camera would spoil it. We measured movement from the fixed lights of the skyline, comparing a frame every 30 s with the first one. In this clip the picture moved by at most 2 pixels (0.04 degrees), far below the matching errors. Re-aligning every 30 s from the aircraft themselves would be wrong as well as circular: when we tried it, the median error rose from 0.13 to 0.35 degrees, because nearby aircraft carry their own position errors. For a clip where the camera does move, the correction has to come from fixed lights.

The detector needs a second night video that it has never seen, with its settings fixed beforehand. That has not been done.

**Daytime is much harder.** A separate detector for daylight (`camera/daytime_detect.py`) looks for small dark shapes that move against the sky. On two short clips chosen because an aircraft was visible, it tracked the aircraft in every frame. Run unattended over the whole Dec 9 video (3 h 17 min, 353,522 frames), it returned 1,864 tracks. Looking at each one, 52 were aircraft, 63 were uncertain and 1,749 were clouds, contrails or noise. So about 3% of what it finds in daylight is an aircraft. The labels came from an AI-assisted look at three frames per track, how many aircraft it missed is not known, and none of the tracks has been matched to the radio yet, because the video's exact start time is not confirmed.

## 7. A second antenna

In one 19.5-minute recording, adding the second antenna to the better one gave 39% more airborne positions, but only 6% more aircraft (143 against 135). The main gain is less time without a position. Time spent in gaps of over 10 seconds fell by 36% (95% range 29 to 44%), for the 94 aircraft that both antennas were tracking. The likely reason is that the antennas see different directions. This matters because reception gaps also limit our warnings.

The team's conversion tool, with another decoder, found 8 to 9% more messages on the same file and the same aircraft (137 against our 135 on the first antenna, 132 in both). Its merge of the two antennas dropped 205,989 duplicates; an independent count gave the same number.

**Adding the two signals before decoding gives more again.** The two antennas are two channels of one radio, so their raw samples are taken at the same instants and can be added in phase (beamforming) before decoding, instead of merging the decoded messages. A teammate built this (`tools/beamform.py`, 8 fixed beams plus each antenna alone). We reproduced it on 60 s of two days it was not designed on, counting ADS-B messages only:

| 60 s of | Merge of decoded messages | Beamformed | Gain over merge | Control (coherence destroyed) |
|---|---|---|---|---|
| Dec 8 | 8,716 | 10,874 | +25% | +3% |
| Dec 14 | 7,971 | 9,830 | +23% | +2% |

The control decodes the same ten streams with the second antenna delayed by 1 s, so the gain comes from the in-phase sum and not from decoding ten times. On Dec 14 every merged message was kept, none appeared twice, and 91% of the extra messages came from aircraft that already had five or more. The gain is best stated against the merge: against one antenna alone it is 57% on Dec 8 and 107% on Dec 14, which mostly shows how weak that antenna was. On the whole Dec 14 clip (288 s) the gain over the merge was again 25% (41,061 to 51,268 messages), the converted tables passed the same structural checks as the merge, and the extra messages did become positions: 25% more located positions than the merge (11,769 to 14,725), 83 aircraft with a position against 70, and 16% less time in gaps of over 10 s for the 52 aircraft tracked in all three. Whether that gives better warnings is not known.

**Position predicts the beam.** Professor Lariviere asked for a view from the lab with the angle that beamforming predicts. A radio wave reaches one antenna a moment before the other, and that delay, the phase, depends on direction. We measured the phase of every message in the Dec 14 clip from the raw samples and compared it with the direction of the aircraft from its ADS-B position ([studies/beam-direction.md](studies/beam-direction.md)).

| Check | Measured | By chance |
|---|---|---|
| Two different aircraft in the same direction: phase gap (median) | 7.4° | 90° |
| Aircraft not used in the fit: in the predicted beam | 52% | 12.5% |
| Aircraft not used in the fit: in the predicted beam or the next one | 91% | 37.5% |

![View from the lab: predicted and measured beams](img/report/sky_view.png)

*Looking west from the lab. Stripes: the beam the fitted geometry predicts for each part of the sky. Dots: aircraft at their ADS-B position, coloured and numbered by the beam measured. A dot that matches its stripe was predicted correctly.*

The fit puts the antennas about 3.9 m apart, which is 14 wavelengths, so the phase turns quickly with direction and the 8 beams repeat many times across the sky. That spacing is fitted, not measured with a tape. Two antennas give one angle, not a full direction; a third antenna would give the second. This is one clip of 288 seconds, with almost all traffic to the west and low on the horizon.

This is one evening at one site for the gap figures, and three short slices for beamforming. Antenna types and placement are unknown, so it says nothing about other antennas. We did not rerun the ranking with both.

## 8. What did not work

- **Kalman filter alone:** no fewer false warnings (Table 2).
- **Tuning the error sizes of the simple model:** worse, by 4.0 points.
- **Published FAA routes:** worse than `autopilot` where no earlier aircraft had passed. Dropped.
- **A movement model for helicopters:** better when circling (median error 0.78 to 0.30 NM), worse when flying straight (0.15 to 0.21 NM). Warnings did not improve: 36.5% false against 35.9%, interval -7.9 to +6.7 points, 78 entries. Dropped. These percentages come from a smaller set of dangers and do not compare with the tables.
- **Learned paths for confident warnings:** worse than `autopilot` (section 4).
- **The 1,000 ft line:** it warned about many airliners that were correctly spaced.

## 9. Limits

- **One fresh test, on one morning.** The November scores come from days that were scored several times. The one test on unseen data (section 4) is 3 h 15 min of daytime training traffic.
- **Most warning outcomes are unknown.** On Dec 9, 480 of 745 warned pairs could not be followed long enough to know. They are left out of every rate, which may bias the rates in either direction.
- **Few days.** One week in November, at one receiver. We cannot speak about seasons or weekly patterns. Saturday had 111 low events and Sunday 9.
- **Gaps.** About a third of predictions have no usable outcome. They are left out, which may bias the scores.
- **Only aircraft that transmit** their position are seen.
- **Our definitions decide the counts.** We used 1,000, 900 and 850 ft in different parts of the work, and two low-altitude rules. Numbers from different definitions must not be compared.
- **No ground truth about safety.** We have no controller or pilot information. Formation flight, visual contact and parallel landings can all look close.
- **Comparison of versions.** The Kalman versions judge a pair at its most dangerous moment, the current one at its closest horizontal moment. Part of the difference may come from that.
- **Clock times** assume that the file name is in Chicago time.

## 10. What is left

1. Repeat the fair test on more days. It has been run once, on one morning (section 4). A full day and a night, from the same receiver, would show whether the gain holds outside daytime training traffic and would give honest intervals.
2. Repeat the video check on a second night clip with the detector's settings fixed, and match the 52 daytime aircraft tracks of Dec 9 against the radio once the video's start time is confirmed.
3. Put `autopilot` into the ranking: the fair test confirms it. The 850 ft line stays a choice, since the test could not separate it from 1,000 ft.
4. Keep position pairing across periods in the converter (or hand over each message as it is decoded), so that short periods do not lose positions, and repeat the delay measurement on the real Pi feed.
5. Rerun the ranking with both antennas, merged and beamformed.
6. Choose the warning line on purpose (0.10 against about 0.20) before the next fair test.
7. For a video where the camera moves, correct the alignment from fixed lights every 30 s.
8. Run the monitor's live mode against the lab's receiver for weeks, not minutes.
9. Measure the real antenna spacing, steer one beam at a known aircraft, and add a third antenna for a full direction.

## How we worked

The methods matter as much as the numbers, so here they are in one place.

- **The test plan was fixed before the data was seen.** Days, settings and code were frozen and given a fingerprint. The script refuses days that were already used, and scores once.
- **Results were reproduced.** A second teammate reran the fair test on another computer and got the same output to the last digit.
- **Independent checks.** Decoding was compared with pyModeS on 1.08 million frames. The live engine agrees with the evaluation to nine decimal places. The monitor's page was recounted at every step.
- **Negative results are reported.** Section 8 lists what did not work, and two of the three questions in the fair test are reported as not proven.
- **Limits come with every number.** Where a figure comes from days that were already used, the text says so.
- **Privacy.** Tail numbers and radio addresses are kept out of the product's output, and the receiver's exact position is not published.
- **Tests.** 291 automated tests run on every change.

## Credits

- **IE 421 Group 09:** Beast framing, clock handling and the Mode S / ADS-B decoder, from [github.com/ryan-air/IE421-G19-ADSB](https://github.com/ryan-air/IE421-G19-ADSB). The repository's name and license notice still say Group 19, after an earlier team.
- **pyModeS:** used to check our decoding. **dump1090-fa** (FlightAware): reference only.
- **Prof. Lariviere:** the November and December 14 recordings, and the ideas of using autopilot messages and "roads".
