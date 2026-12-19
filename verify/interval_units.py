"""How wide is the fair test's interval if the unit resampled is the aircraft or a block of time, not the pair?

    python verify/interval_units.py SCORED.pkl [RESAMPLES]

SCORED.pkl is what `fresh_test.py score` keeps: one row per prediction with its outcome and each
model's risk. The comparison is the test's own (`kalman_compare.false_share` at a matched catch);
only the unit that is drawn with replacement changes. Nothing here is part of the test itself.
See docs/studies/interval-units.md.
"""
import os
import sys
import numpy as np
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import forecast_check as fc  # noqa: E402
import kalman_compare as kc  # noqa: E402

pkl, n_boot = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2000
d = pd.read_pickle(pkl).reset_index(drop=True)
print(len(d), "predictions,", int(d.entered.sum()), "entered moments; columns", list(d.columns))
main, new, thr = "current", "autopilot", 0.10
entered = d.entered.to_numpy()
catch = float((d[main].to_numpy()[entered] >= thr).mean())
r_main, r_new = d[main].to_numpy(), d[new].to_numpy()
point = kc.false_share(r_new, entered, catch)[0] - kc.false_share(r_main, entered, catch)[0]
print(f"point: {100*kc.false_share(r_main, entered, catch)[0]:.1f}% -> {100*kc.false_share(r_new, entered, catch)[0]:.1f}%, diff {100*point:+.1f}")
cand = entered | (r_main > 0.002) | (r_new > 0.002)
e, a, b = entered[cand], r_main[cand], r_new[cand]


def run(weights, label):
    rng = np.random.default_rng(5)
    out = []
    for _ in range(n_boot):
        w = weights(rng)
        if (w * e).sum() == 0:
            continue
        c = (w * e * (a >= thr)).sum() / (w * e).sum()
        out.append(kc.false_share(b, e, c, w)[0] - kc.false_share(a, e, c, w)[0])
    out = 100 * np.array(out)
    print(f"{label:34s} [{np.percentile(out, 2.5):+6.1f}, {np.percentile(out, 97.5):+6.1f}]  width {np.percentile(out, 97.5)-np.percentile(out, 2.5):5.1f}  share above 0: {100*(out >= 0).mean():.1f}%  n={len(out)}")


code = fc.pair_codes(d)[cand]
k = code.max() + 1
run(lambda g: np.bincount(g.integers(0, k, k), minlength=k)[code].astype(float), "pair (as the test did)")
ids, inv = np.unique(np.concatenate([d.icao1.to_numpy(), d.icao2.to_numpy()]), return_inverse=True)
i1, i2 = inv[:len(d)][cand], inv[len(d):][cand]
m = len(ids)


def by_aircraft(g):
    w = np.bincount(g.integers(0, m, m), minlength=m).astype(float)
    return w[i1] * w[i2]


run(by_aircraft, "aircraft (weight = product)")
for mins in (10, 20, 30):
    blk = np.unique((d.t_s.to_numpy()[cand] // (60 * mins)).astype(int), return_inverse=True)[1]
    nb = blk.max() + 1
    run(lambda g, blk=blk, nb=nb: np.bincount(g.integers(0, nb, nb), minlength=nb)[blk].astype(float), f"time blocks of {mins} min ({nb})")
# leave one aircraft out: how much does the result hang on any single aircraft?
ent_ids = np.unique(np.concatenate([d.icao1[entered], d.icao2[entered]]))
loo = []
for x in ent_ids:
    keep = (d.icao1.to_numpy() != x) & (d.icao2.to_numpy() != x)
    en = entered[keep]
    c = float((r_main[keep][en] >= thr).mean())
    loo.append(100 * (kc.false_share(r_new[keep], en, c)[0] - kc.false_share(r_main[keep], en, c)[0]))
loo = np.array(loo)
print(f"leave one aircraft out ({len(loo)} aircraft with an entry): diff from {loo.min():+.1f} to {loo.max():+.1f}")
