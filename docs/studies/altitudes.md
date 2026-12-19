# Two kinds of altitude: does it change the close approaches?

Prof. Lariviere asked us to check that there are two altitudes in the data, and
how they relate to height above sea level. Checked on the five November days.

## What an aircraft sends

| Height | Where it comes from | In our data |
|---|---|---|
| Pressure altitude | The altimeter, set to the standard 1013.25 hPa | Almost every position report |
| GNSS height | Satellite position, above the ellipsoid | 2,503 of 18,523,747 position reports (40 aircraft) |
| GNSS minus pressure | Sent with the velocity report | 99.7% of velocity reports |

1,363 position reports carry no altitude at all.

Neither is height above sea level. Pressure altitude differs from it by about
27.5 ft for each hPa the day's pressure is away from standard: up to about
360 ft on our days. The difference GNSS minus pressure had a median of 225 ft
(5% to 95%: -125 to 925 ft).

## What the warnings compare

Two aircraft close together are in the same air, so the same pressure error
applies to both and cancels in their difference. The pair comparison therefore
uses pressure altitude for both. The low-altitude rule (`risk/ground.py`) needs
real height above an airport, so it corrects for the day's pressure.

## What we found and fixed

- **The few GNSS-height position reports were compared with pressure altitudes.**
  `risk/collision_risk.py` now leaves them out (PR 24). They could have touched at
  most 20,161 of about 13.9 million daytime predictions and one recorded entry,
  so the published scores were not rerun.
- **The 1,500 ft floor was described as above sea level.** It is a pressure
  altitude; the documents now say so.

## Does the choice of altitude change which pairs are close?

For each close approach we recomputed the height difference at the closest point
from GNSS height (pressure altitude plus each aircraft's own reported difference).

| | Count |
|---|---|
| Close approaches under 900 ft by pressure altitude | 276 |
| Still under 900 ft by GNSS height | 269 |
| Moved out | 7 |
| Moved in (were outside by pressure altitude) | 3 |
| Height-spacing events (249) that fall under 900 ft by GNSS height | 8 |

The shift in the height difference had a median of 50 ft; 90% were within
100 ft; the largest was 225 ft.

**Reading.** The choice moves a few borderline pairs across the line and leaves
the rest where they were. It matters most for pairs separated by a nominal
1,000 ft, where a 100 ft shift is the whole margin.

## Limits

- Altitudes are sent in 25 ft steps (some older aircraft: 100 ft).
- The GNSS difference is sent with the velocity report, not at the same instant
  as the position; we used the nearest one.
- Five days, one receiver site.
