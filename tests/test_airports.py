"""tools/airports.py on a tiny hand-made extract in the FAA NASR CSV layout."""

import csv
import io
import os
import subprocess
import sys
import zipfile

import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import airports  # noqa: E402

BASE_COLS = ["SITE_NO", "SITE_TYPE_CODE", "STATE_CODE", "ARPT_ID", "CITY", "ARPT_NAME", "FACILITY_USE_CODE",
             "LAT_DECIMAL", "LONG_DECIMAL", "ELEV", "MAG_VARN", "MAG_HEMIS", "TWR_TYPE_CODE", "ARPT_STATUS", "ICAO_ID"]
BASE = [
    # inside, with FAA alignments
    ["1.", "A", "IL", "MDW", "CHICAGO", "CHICAGO MIDWAY INTL", "PU", "41.78564313", "-87.75272861", "619.8", "4", "W",
     "ATCT", "O", "KMDW"],
    # inside, private field: no variation on file, runway ends without alignment
    ["2.", "A", "IL", "9XX", "SOMEWHERE", "PRIVATE STRIP", "PR", "41.70", "-87.90", "650", "", "", "NON-ATCT", "O", ""],
    # inside, heliport
    ["3.", "H", "IL", "8HH", "CHICAGO", "A & B <HOSPITAL>", "PR", "41.89", "-87.62", "600", "4", "W", "NON-ATCT", "O", ""],
    # inside but closed
    ["4.", "A", "IL", "7CL", "CHICAGO", "CLOSED FIELD", "PR", "41.80", "-87.70", "600", "4", "W", "NON-ATCT", "CI", ""],
    # outside 60 NM (Rockford, about 66 NM)
    ["5.", "A", "IL", "RFD", "ROCKFORD", "CHICAGO/ROCKFORD INTL", "PU", "42.1953611", "-89.0972222", "742", "2", "W",
     "ATCT", "O", "KRFD"],
]
RWY_COLS = ["SITE_NO", "ARPT_ID", "RWY_ID", "RWY_LEN", "RWY_WIDTH", "SURFACE_TYPE_CODE"]
RWY = [["1.", "MDW", "13C/31C", "6522", "150", "CONC"], ["2.", "9XX", "18/36", "2600", "60", "TURF"],
       ["2.", "9XX", "09/27", "2000", "60", "TURF"], ["3.", "8HH", "H1", "50", "50", "CONC"],
       ["4.", "7CL", "04/22", "3000", "75", "ASPH"], ["5.", "RFD", "07/25", "10000", "150", "CONC"]]
END_COLS = ["SITE_NO", "ARPT_ID", "RWY_ID", "RWY_END_ID", "TRUE_ALIGNMENT", "LAT_DECIMAL", "LONG_DECIMAL", "RWY_END_ELEV"]
END = [
    ["1.", "MDW", "13C/31C", "13C", "134", "41.7930", "-87.7633", "620"],
    ["1.", "MDW", "13C/31C", "31C", "314", "41.7801", "-87.7448", "615"],
    # 9XX 18/36: no alignment, but both ends surveyed, exactly north-south
    ["2.", "9XX", "18/36", "18", "", "41.7050", "-87.9000", "650"],
    ["2.", "9XX", "18/36", "36", "", "41.6950", "-87.9000", "649"],
    # 9XX 09/27: no alignment, no positions: from the runway number
    ["2.", "9XX", "09/27", "09", "", "", "", ""],
    ["2.", "9XX", "09/27", "27", "", "", "", ""],
    ["3.", "8HH", "H1", "H1", "", "41.89", "-87.62", "600"],
]


def _csv(cols, rows):
    s = io.StringIO()
    w = csv.writer(s, quoting=csv.QUOTE_ALL)
    w.writerow(cols)
    w.writerows(rows)
    return s.getvalue()


@pytest.fixture()
def nasr(tmp_path):
    z = tmp_path / "26_Nov_2026_APT_CSV.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("APT_BASE.csv", _csv(BASE_COLS, BASE))
        f.writestr("APT_RWY.csv", _csv(RWY_COLS, RWY))
        f.writestr("APT_RWY_END.csv", _csv(END_COLS, END))
    return z


def test_selection_and_columns(nasr):
    ap, rw = airports.build(str(nasr))
    assert list(ap.faa_id) == ["8HH", "MDW", "9XX"]  # by distance; closed and far ones left out
    mdw = ap.set_index("faa_id").loc["MDW"]
    assert mdw.icao_id == "KMDW" and mdw.site_type == "airport" and mdw.use == "public" and mdw.elev_ft == 619.8
    assert mdw.mag_var_deg == -4 and mdw.runway_headings == "13C/31C 134/314"
    assert 7.5 < mdw.distance_nm < 8.0 and mdw.bearing_deg == 225
    assert ap.set_index("faa_id").loc["8HH"].site_type == "heliport"
    ap2, _ = airports.build(str(nasr), include_closed=True)
    assert "7CL" in set(ap2.faa_id)
    ap3, _ = airports.build(str(nasr), radius_nm=70)
    assert "RFD" in set(ap3.faa_id)
    ap4, _ = airports.build(str(nasr), types="A")
    assert "8HH" not in set(ap4.faa_id)


def test_heading_fallbacks(nasr):
    ap, rw = airports.build(str(nasr))
    r = rw.set_index(["faa_id", "end"])
    assert r.loc[("MDW", "13C")].heading_source == "faa" and r.loc[("MDW", "13C")].true_heading_deg == 134
    # surveyed ends exactly north-south: 18 looks south (180), 36 looks north (360, not 0)
    assert r.loc[("9XX", "18")].heading_source == "ends" and r.loc[("9XX", "18")].true_heading_deg == 180
    assert r.loc[("9XX", "36")].true_heading_deg == 360
    # no variation on file for 9XX: the nearest airport's (-4) is used with the runway number
    nine = ap.set_index("faa_id").loc["9XX"]
    assert nine.mag_var_source == "nearest" and nine.mag_var_deg == -4
    assert r.loc[("9XX", "09")].heading_source == "number" and r.loc[("9XX", "09")].true_heading_deg == 86
    assert r.loc[("9XX", "27")].true_heading_deg == 266
    assert r.loc[("8HH", "H1")].heading_source in ("", None) or pd.isna(r.loc[("8HH", "H1")].true_heading_deg)
    assert "H1 -" in ap.set_index("faa_id").loc["8HH"].runway_headings


def test_runway_number_heading():
    assert airports.runway_number_heading("04L") == 40
    assert airports.runway_number_heading("36") == 0
    assert airports.runway_number_heading("H1") is None
    assert airports.runway_number_heading("NE") is None
    assert airports.runway_number_heading("37") is None


def test_cli_writes_quoted_csv(nasr, tmp_path):
    out, rwys = tmp_path / "airports.csv", tmp_path / "runways.csv"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "airports.py"), "build", "--nasr", str(nasr),
                        "-o", str(out), "--runways", str(rwys)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "3 facilities within 60 NM" in r.stdout
    back = pd.read_csv(out)
    assert back.set_index("faa_id").loc["8HH"]["name"] == "A & B <HOSPITAL>"  # punctuation survives
    assert len(pd.read_csv(rwys)) == 7
