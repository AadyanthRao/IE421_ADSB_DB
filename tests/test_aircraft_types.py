import gzip
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import aircraft_types as at  # noqa: E402


def test_lookup_size_and_no_owner(tmp_path):
    path = tmp_path / "list.csv.gz"
    with gzip.open(path, "wt") as f:
        for n in range(4):
            f.write(f"A0000{n};N{n};B738;00;BOEING 737-800;2016;OWNER NAME;\n")
        f.write('A00010;N10;S92;00;SIKORSKY S-92;2010;OWNER NAME;\n')
        f.write('A00011;N11;C172;00;CESSNA "172";1979;OWNER NAME;\n')
    sent = {"a00000": "A3", "a00001": "A3", "a00002": "A3", "a00003": "A1",   # one 737 set up wrongly
            "a00010": "A2", "a00011": "A1", "a00020": "A7", "a00021": None, "a00022": "C2"}
    t = at.classify(pd.DataFrame({"icao_hex": list(sent), "category": list(sent.values())}), at.read_list(path)).set_index("icao_hex")
    assert list(t["size"][["A00000", "A00003"]]) == ["large", "large"]
    assert t["size"]["A00010"] == "helicopter"          # by its type, though it sends A2
    assert t["size"]["A00011"] == "light" and t.model["A00011"] == 'CESSNA "172"'
    assert list(t["size"][["A00020", "A00021", "A00022"]]) == ["helicopter", "unknown", "other"]
    assert len(t) == len(sent) and "OWNER NAME" not in t.to_csv()


def test_several_captures_one_row_each(tmp_path):
    path = tmp_path / "list.csv.gz"
    with gzip.open(path, "wt") as f:
        f.write("A00000;N0;B738;00;BOEING 737-800;2016;OWNER NAME;\n")
    for day, rows in (("d1", {"a00000": "A3", "a00001": "A1"}), ("d2", {"a00000": "A3", "a00002": "A7"})):
        (tmp_path / day).mkdir()
        pd.DataFrame({"icao_hex": list(rows), "category": list(rows.values()), "non_icao": False}) \
            .to_parquet(tmp_path / day / "aircraft.parquet")
    out = tmp_path / "types.csv"
    import subprocess
    subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..", "tools", "aircraft_types.py"),
                    str(tmp_path / "d1" / "aircraft.parquet"), str(tmp_path / "d2" / "aircraft.parquet"), str(path),
                    "-o", str(out)], check=True, capture_output=True)
    t = pd.read_csv(out)
    assert sorted(t.icao_hex) == ["A00000", "A00001", "A00002"]
