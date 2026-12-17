# Getting data from the Raspberry Pi to the computer

For recordings delivered as files, see the [receiver capture intake checklist](CAPTURE_INTAKE.md).

## How much data there is

Measured from the professor's capture (same receiver, 5 days):

| | Beast bytes | Messages |
|---|---|---|
| Average | **7.9 KB/s** (28 MB/hour, 0.68 GB/day) | 429 /s |
| Busiest hour | 14 KB/s | 764 /s |
| Busiest second | 19 KB/s | 1,018 /s |

At 18.3 bytes per message, even the peak is about 0.15 Mbit/s, less than a voice call. **Bandwidth isn't the constraint for any option.** What matters is:

- **Not losing data** when the network or the computer drops out.
- **Latency.** How fresh the data needs to be for live camera fusion.
- **Clock sync** between the Pi and the cameras.
- **How much runs on the Pi.**

## Options

| # | Approach | Latency | If the network / computer drops | Runs on the Pi | Effort |
|---|---|---|---|---|---|
| 1 | **Computer pulls the live Beast feed** over TCP (port 30005), archives hourly, converts and loads (`live/pi_ingest.py`) | < 1 s for the raw stream; one period (default 1 h) for Parquet/Postgres | **Data is lost** while disconnected (it reconnects automatically) | Nothing new: dump1090/readsb already serve 30005 | Done |
| 2 | **Pi archives to files; the computer copies them** periodically (`rsync` over SSH) | One period (e.g. 1–60 min) | Nothing lost while the Pi's SD card has room (0.7 GB/day) | A small archiver service plus SSH | Low |
| 3 | **Both (1 + 2)**: live pull for freshness, Pi archive to fill gaps | < 1 s | Nothing lost: gaps in the computer's archive are refilled from the Pi | Archiver service | Low |
| 4 | Pi converts to Parquet itself and ships Parquet | One period | Same as 2 | beast2parquet + pyarrow on ARM | Medium; saves only ~50% of an already tiny stream |
| 5 | Pi inserts rows straight into Postgres on the computer | Seconds | Lost unless the Pi buffers; the Pi and the DB are tightly coupled | DB client plus retry logic | Medium; no raw archive |
| 6 | Message bus (ZeroMQ PUB/SUB, MQTT, Kafka) | < 1 s | Depends on the bus (Kafka keeps a log, the others don't) | Bus client or broker | Medium–high; worth it only with several consumers |
| 7 | Group 09's MoldUDP64-style multicast feed | < 1 ms on the LAN | Sequence numbers detect gaps; their README describes A/B line arbitration for redundancy | Their pipeline | Theirs; consume it if they run it on the Pi |

## Recommendation: option 3

- **For the live link,** run `live/pi_ingest.py` on the computer. It's built and tested against a replayed capture (`tools/fake_pi.py`). Use `--rotate-seconds 60` if the camera work needs Parquet/Postgres within a minute; the raw stream itself is real time.
- **As a safety net,** run the same script on the Pi with `--host localhost --out /home/pi/adsb_archive` and no `--dsn` (it needs the converter built there), or just `nc localhost 30005` into hourly files. Then a nightly `rsync -av pi@raspberrypi.local:adsb_archive/raw/ ~/adsb_pi_archive/` copies anything the computer missed. At 0.7 GB/day, a 64 GB card holds about 2 months.
- **For multiple consumers,** use option 6 or Group 09's feed (option 7). That's the case where the camera-fusion process, the database and Group 09 all want the stream at once. A 30005 TCP feed already supports several simultaneous clients, so start with that.

## Clocks: needed for camera fusion

ADS-B gives positions, the cameras give pixels, and matching them depends on both carrying **the same time**. An airliner moves about 2.5 m in 10 ms, so:

- Run **chrony** (NTP) on the Pi, the camera host and the computer. On a home LAN that's typically good to about 1–5 ms.
- Put the **frame capture time** (libcamera / V4L2 sensor timestamp) in every detection, not the time it was processed.
- `pi_ingest.py` anchors each connection to the computer's clock at its first captured bytes. The converter carries the receiver's 12 MHz clock across rotations and handles wraps and resets. A reconnect, a failed conversion, or a difference of more than 0.5 s between the two clocks at the start of a period (`--max-clock-error`) starts a new anchor, so keep the computer's clock NTP-synced.
- For better than 1 ms, a GPS module with a PPS output on the Pi gives about microsecond time. It's also what multilateration across receivers would need.
