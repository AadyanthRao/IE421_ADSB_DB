# live/ — running on a receiver's feed

| File | What it does |
|---|---|
| `pi_ingest.py` | Pulls the Beast feed from a receiver (a Raspberry Pi running dump1090, port 30005), writes it in periods, converts each period to Parquet and can load it into PostgreSQL. |
| `live_warnings.py` | Close-approach warnings as they appear live, using `risk/live_engine.py`. Reads a finished recording, or follows the folder `pi_ingest.py` writes with `--follow`. Writes one CSV row per warning. |
| `TRANSFER_OPTIONS.md` | Ways to get the data from the Pi to the computer, with their trade-offs. |
| `CAPTURE_INTAKE.md` | What to note down when a new recording arrives. |

```bash
python3 live/pi_ingest.py --host PI_ADDRESS --out ~/adsb_live --rotate-seconds 10
python3 live/live_warnings.py --follow ~/adsb_live --airports FAACIFP18 -o warnings.csv
```

The delay from radio to warning is about one period plus half a second, and
short periods lose positions; the measurements are in
[docs/studies/live-delay.md](../docs/studies/live-delay.md). The page that
shows the warnings on a map is in [monitor/](../monitor/README.md).

To try it without a receiver, `tools/fake_pi.py` serves a recorded file on the same port.
