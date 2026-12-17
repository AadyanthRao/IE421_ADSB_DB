"""Height above the ground and the low-altitude rule (risk/ground.py)."""
import os
import sys

import numpy as np
import pytest

sys.path[:0] = [os.path.join(os.path.dirname(__file__), "..", d) for d in ("risk", "verify")]
import ground  # noqa: E402

NS = 1_000_000_000
MIDWAY = "SUSAP KMDWK5AMDW     0     065YHN41470832W087450982W004000620         1800018000C    MNAR    CHICAGO MIDWAY INTL"


def settings(*rows):
    """(time s, selected altitude, hPa) of one aircraft"""
    r = np.array(rows, float)
    return (r[:, 0] * NS).astype(np.int64), r[:, 1:]


def test_airports_are_read(tmp_path):
    f = tmp_path / "cifp"
    blank = MIDWAY[:56] + "     " + MIDWAY[61:]
    f.write_text("HDR\n" + MIDWAY + "\n" + blank + "\n" + MIDWAY[:12] + "C" + MIDWAY[13:] + "\n")
    a = ground.read_airports(f)
    assert a.shape == (1, 3)
    assert a[0] == pytest.approx([41.78564, -87.75273, 620], abs=1e-4)


def test_pressure_correction_ignores_the_future_and_high_aircraft():
    t = {"A": settings((1000, 5000, 1023.25), (9000, 5000, 1003.25)), "B": settings((1000, 36000, 1013.25))}
    c = ground.pressure_correction(t, np.array([900, 1500, 9001, 9300]))
    assert c == pytest.approx([0, 275, 0, -275])  # nothing yet; 10 hPa high; too old; 10 hPa low


def test_height_on_a_high_pressure_day():
    h, nm = ground.above_ground(np.array([[41.7856, -87.7527, 620.0], [42.5, -88.5, 800.0]]), np.array([41.7856]),
                                np.array([-87.7527]), np.array([325.0]), np.array([300.0]))
    assert h[0] == pytest.approx(5) and nm[0] == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize(("one", "two", "out"), [
    ((800, 2), (500, 1), True),      # both landing or in the circuit
    ((1700, 5.5), (700, 6), False),  # a helicopter under an airliner, away from the airport
    ((1500, 4), (700, 4), False),    # only one of them is low
    ((700, 8), (600, 8), False),     # both low, no airport near
    ((50, 8), (600, 8), True),       # one on the ground
])
def test_which_pairs_are_left_out(one, two, out):
    h1, nm1, h2, nm2 = (np.array([v]) for v in (*one, *two))
    assert ground.left_out(h1, nm1, h2, nm2)[0] == out
    assert ground.left_out(h2, nm2, h1, nm1)[0] == out


def test_normal_spacing_is_no_danger_with_the_lower_limit():
    import kalman
    import kalman_compare as kc
    c = {"lat": 41.9, "lon": -87.9, "vn": 0.0, "ve": 400.0, "alt": 11000.0, "zz": 100.0, "pp": 0.01}
    a = [c.get(k, 0.0) for k in kalman.COLS]
    b = list(a)
    b[kalman.COLS.index("alt")] = 12000.0
    low = list(a)
    low[kalman.COLS.index("alt")] = 11500.0
    st, i, j = np.array([a, b, low]), np.array([0, 0]), np.array([1, 2])
    s = kalman.Settings(grow_fpm=1.0)
    at1000, at850 = (kc.pair_risk(st, np.zeros(3), i, j, s, vertical_ft=v) for v in (1000.0, 850.0))
    assert at1000[0] > 0.3 and at850[0] < 0.01   # 1,000 ft apart: normal
    assert at850[1] > 0.9                        # 500 ft apart: still a danger
