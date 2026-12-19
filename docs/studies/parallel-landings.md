# Can normal side-by-side landings be left out of the warnings?

**Answer: no, not with our recordings.** The rule removes no proven false
warning, and it hides 3 events that we count as close approaches.

Nov 19 and 20 only (the tuning days), after the low-altitude rule. A warning is a
risk of 10% or more. Danger line: 1 NM and 850 ft.

| | Both days | On different parallel O'Hare finals |
|---|---|---|
| Warnings with a known outcome | 8,613 (831 pairs) | 7 (2 pairs) |
| Of these, false | 4,286 | 0 |
| Close approaches | 364 | 3 (2 were warned) |
| Close approaches with a large aircraft | 16 | 3 |
| Warnings with an unknown outcome | 12,245 (2,025 pairs) | 83 (40 pairs) |
| Pairs already inside the danger line | 381 | 10 |

The unknown-outcome rows were scored with the ranking's own risk; the autopilot
risk does not exist for them.

## The rule tested

Leave a pair out if both aircraft are, at that moment, on final to different
parallel runways of one airport at least 3,600 ft apart: within 1.5 degrees of
the centreline, heading within 5 degrees of it, not climbing, not well above the
glide path, at most 15 NM out (10 NM gives the same result). No value was fitted.
The 3,600 ft is the FAA minimum we found for independent approaches to two
runways (Order JO 7110.65, 5-9-7; read through a summary, not checked against
the current edition).

## Why so few pairs

We see about 1,700 O'Hare landings, but mostly only the last 3 NM, and there the
low-altitude rule already removes them. With better reception of the finals the
share could be much larger. This result holds for our recordings only.

## The three hidden events

All on runways 27R and 27C, which are 5,294 ft (0.87 NM) apart. Each aircraft
stayed within 141 ft of its own centreline whenever it was seen, and the closest
distance was 0.87 to 0.95 NM. They look like normal parallel approaches. But each
aircraft went unseen for 62 to 104 s on the way down, so "normal" is not proven.

## If an aircraft drifts off course

Calculated, not observed (there is no real case in the data). A turn of 6 degrees
or more towards the other aircraft shows at once. A slower drift stays hidden for
49 s to 4 minutes, with at least 0.53 NM left sideways when it shows.

## Effect on the false-warning share

At equal catch: 49.8% without the rule, 49.9% with it. No improvement.

## Weak points

- Three events, two days, landings towards the west only.
- The 40 pairs with unknown outcome are probably normal landings too, but our
  data cannot confirm it.
- DuPage and Midway also have parallel runways, about 1,000 ft apart: too close
  to call two aircraft there independent, so the rule leaves those in.

## What to do instead

Keep the warnings and add the label "parallel approach" (`tools/pair_classes.py`
has a `final` label). Look again if reception of the O'Hare finals improves.
The Step 0 breakdown ([step0.md](../step0.md)) reached the same conclusion from
the other side: pairs on finals are 1 of 139 false-alarm clusters on Nov 19.
