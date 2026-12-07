# Receiver capture intake

Ask for one raw capture per receiver. For a first comparison, request 10–15 minutes at the same time on each receiver. Keep the original files outside Git and use a separate output directory for each capture.

## Record the source

Keep a note alongside each input with the receiver ID, radio model and serial if known, frequency, decoder and version, capture start time with its UTC offset, and any known restarts or gaps. Record the receiver coordinates and whether they are measured or estimated. If the start time is uncertain, record the assumption before comparing with camera footage.

On the workstation, record the size and SHA-256 of the received file. If the sender supplied a checksum, compare it with the received copy.

```bash
wc -c < "$capture"
sha256sum -- "$capture"
```

## Convert and inspect

From the repository root, activate the project's Ubuntu virtual environment and use the built converter. Set `capture` to the Beast file, `start_utc` to the timestamp of its first frame, and `out` to a new directory outside Git.

```bash
mkdir -p "$out"
converter/build/beast2parquet "$capture" --start "$start_utc" --raw --ticks \
  -o "$out/parquet" > "$out/converter.log" 2>&1
```

For a tar archive, inspect its members with `tar -tf "$capture"`. Stream the chosen Beast member through `tar -xOf "$capture" "$member"` and pass `-` as the converter input. Use `set -o pipefail` before running the pipeline so an extraction error is visible.

Check the converter exit status and save the full log. Record raw frame count, written messages, and the converter's rejection counters. Use the capture-quality report when available. The report currently lives on `origin/tools/qa-report` in the project checkout used for the historical baseline.

```bash
git show origin/tools/qa-report:tools/qa_report.py > "$out/qa_report.py" &&
PYTHONPATH="$PWD/risk" python "$out/qa_report.py" "$out/parquet" \
  -o "$out/qa-report.html" --json "$out/qa-report.json"
```

Compare the report's message and aircraft counts with the converter log. Check the time span, reception gaps, resolved positions, and any quality flags. Use `--receiver LAT,LON` when you have a known receiver location. Compare receivers over the same recording interval and note differences in antenna location or configuration.

The historical 15-minute sample provides a reference for the workflow. It had 386,359 raw frames, 386,248 decoded rows, 311 aircraft, and no outages flagged by the QA report. Its traffic volume depends on when and where it was recorded.

## Review live conversion failures

Live ingest records outstanding failures under `failed_conversions` in `OUT/state.json`, keyed by the filename in `OUT/raw/`. Each entry records the UTC start, error, and exit code when the converter ran. A successful conversion of the same filename clears the entry.

Keep the raw files for inspection. For manual recovery, convert a failed file to a separate output directory using its recorded start time. Before loading recovered data into an existing database, choose a non-overlapping message ID range. Automatic replay and PostgreSQL load failures are outside this tracker.
