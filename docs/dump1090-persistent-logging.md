# Persistent full logging for dump1090-fa

Answer to the professor's question: "Research dump1090-fa to figure out the
most trivial way to also enable persistent full logging. Right now it uses a
continuously recycled JSON scratch file."

Checked against the dump1090-fa source at the commit pinned in
`external/dump1090-fa` (465e063, October 2026).

## Short answer

dump1090-fa has no option that writes a message log to disk. The simplest
persistent log is a small systemd service on the Pi that saves the raw Beast
stream dump1090-fa already serves on TCP port 30005 into hourly files.
dump1090-fa itself is not changed or rebuilt.

## What dump1090-fa does today

- The "recycled JSON scratch file" comes from `--write-json <dir>`. The stock
  service runs it as `--write-json /run/dump1090-fa`
  (`debian/dump1090-fa.service`).
- It rewrites `aircraft.json` every second (`--write-json-every`, default 1)
  and `stats.json` every 60 s.
- It also keeps `history_0.json` ... `history_119.json`, a fixed ring of 120
  snapshots (`HISTORY_SIZE` in `dump1090.h`) that overwrites itself.
- `/run` is a memory-backed file system, so all of it is lost on reboot, and
  it is a per-second summary of current aircraft, not every message.
- The only file-writing options in `dump1090.c` are the JSON ones above.

What it does provide is every message over the network:

| Port | Option | Content |
|---|---|---|
| 30005 | `--net-bo-port` | Beast binary: each message's bytes, a 12 MHz timestamp counter, signal level |
| 30002 | `--net-ro-port` | Raw messages as hex text |
| 30003 | `--net-sbs-port` | Decoded "BaseStation" CSV text with wall-clock times |

## Recommended setup

`/etc/systemd/system/adsb-log.service`:

```ini
[Unit]
Description=Persistent raw ADS-B (Beast) log
After=dump1090-fa.service
Requires=dump1090-fa.service

[Service]
StateDirectory=adsb-log
ExecStart=/bin/sh -c 'while true; do timeout 3600 nc -d localhost 30005 > /var/lib/adsb-log/$(date -u +%%Y%%m%%dT%%H%%M%%SZ)_beast.bin; sleep 1; done'
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now adsb-log
```

**Status: not yet run on a Pi.** Treat it as a draft to test there. Things to
confirm on the device: that `nc` is the OpenBSD variant (for `-d`, "do not
read standard input"), and that files grow at the expected rate.

## Why this option

- **Nothing is lost.** Beast is the undecoded message, so anything can be
  re-decoded later, and both `converter/beast2parquet` and
  `verify/extract_tracks.py` read it directly.
- **It is small.** About 0.7 GB per day at this receiver
  (`live/TRANSFER_OPTIONS.md`), so a 64 GB card holds roughly two months.
- **It survives reboots and crashes.** systemd restarts it, and each restart
  opens a new file.

## Things to know

- **The file name carries the clock time.** A Beast timestamp is a 12 MHz tick
  counter, not a time of day. The UTC start time in each file name is what
  ties a file to real time, so the Pi's clock must be NTP-synced (chrony).
- **One frame per hour may be cut in half** where a file rotates. Readers
  skip it. At about 430 messages per second this is negligible.
- **File names are UTC on purpose.** The 5-day capture's name
  (`20261119093600`) does not say which time zone it is in, and every
  analysis has had to assume one.
- **Disk-full behaviour is not handled.** Add a cron job or
  `systemd-tmpfiles` rule to delete or offload old files.

## Alternatives considered

| Option | Verdict |
|---|---|
| Log port 30003 (CSV text) | Human-readable with real clock times, but drops the raw bits and signal level. Fine as an extra, not as the master log. |
| Copy `aircraft.json` every second | Simple, but a once-a-second summary, not full logging. |
| Patch dump1090-fa to write a file | Works, but means maintaining a fork for something `nc` already does. |
| Run `live/pi_ingest.py` on the Pi | Same archive plus conversion, but needs Python and the C++ converter built on the Pi. |
