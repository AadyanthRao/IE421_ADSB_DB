# Warning screen

Replays a few recorded minutes as the warning system would have shown them: aircraft,
warnings with their risk, predicted paths, and at the end what became of each warning.
It uses the autopilot version of the prediction (`verify/KALMAN.md`). The live ranking
is a separate thing and does not use this yet.

```bash
python3 demo/replay.py NAME.pkl A31ABD A72C32 2026-11-24T18:00:28Z OUT --parquet PARQUET
open OUT/screen.html
node --experimental-websocket demo/record.mjs OUT/screen.html OUT/demo.mp4
```

`NAME.pkl` is a day prepared by `verify/kalman_compare.py`. The recording needs Google
Chrome and ffmpeg. Output stays outside the repository.

- Positions and warnings use only reports received up to that moment. The one exception
  is in the preparation: which aircraft send their own position is read from the whole day.
- Aircraft that are not airline flights get letters, since a tail number can lead to its owner.
- The model leaves out aircraft below 1,500 ft, so it cannot warn about them.
