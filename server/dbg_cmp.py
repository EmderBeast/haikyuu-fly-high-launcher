"""Debug: compare two calibrate_rows dumps group by group (card, formula, value)."""
import json, sys
from collections import defaultdict
a, b = (json.load(open(p)) for p in sys.argv[1:3])
d = defaultdict(lambda: [0, 0, 0])
for x, y in zip(a, b):
    for k in ("attr", "mult", "crit", "bonus"):
        ok = lambda r: bool(r[k][1]) and abs(r[k][0] / r[k][1] - 1) <= 0.02
        g = (x["conf"], x["formula"], k)
        d[g][0] += ok(x); d[g][1] += ok(y); d[g][2] += 1
order = sorted(d.items(), key=lambda kv: kv[1][1] - kv[1][0])
print("worse:", [(k, v) for k, v in order if v[1] < v[0]][:15])
print("better:", [(k, v) for k, v in order if v[1] > v[0]][-15:])
