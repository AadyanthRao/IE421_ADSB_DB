# converter/ — recordings to tables (C++)

`beast2parquet` reads a recorded Mode S "Beast" byte stream and writes one
Parquet table per kind of message (positions, velocities, identification, and
so on). It resolves each aircraft's position from the pairs of messages ADS-B
needs, and filters addresses that cannot be confirmed.

| Path | What it is |
|---|---|
| `src/beast2parquet.cpp` | The converter. |
| `src/parquet_table.hpp`, `src/util.hpp` | Table writing and small pure helpers. |
| `tests/make_encounter.cpp` | Writes a small scripted recording with a known answer; the Python tests run the converter on it. |
| `tests/test_util.cpp` | Unit tests of the helpers (`ctest`). |
| `CMakeLists.txt` | Build file. Needs Apache Arrow/Parquet and the decoder sources in `external/IE421-G19-ADSB`. |

```bash
cmake -S converter -B converter/build && cmake --build converter/build -j
converter/build/beast2parquet capture.dat -o out/
```

The message decoding itself (CRC, altitude, position maths) is IE 421 Group
09's code, compiled in from the submodule; see the credits in the root README.
Details and options: [docs/converter.md](../docs/converter.md). Every table
and column: [docs/data-dictionary.md](../docs/data-dictionary.md).
