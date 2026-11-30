"""Debug: run the calibration with skills flags overridden.
Usage: dbg_flag.py OUT.json NAME=VALUE ... -- [files]"""
import json, sys
from pathlib import Path
import calibrate, skills
out, args = sys.argv[1], sys.argv[2:]
sep = args.index("--") if "--" in args else len(args)
for a in args[:sep]:
    k, v = a.split("=", 1)
    setattr(calibrate if hasattr(calibrate, k) else skills, k, eval(v))
files = [Path(p) for p in args[sep + 1:]] or sorted((Path(__file__).parent.parent.parent / "game-capture-setup" / "decoded").glob("*match_msgs.json"))
rows = []
for path in files:
    for info, rallies in calibrate.matches_in(path):
        calibrate.replay(info, rallies, rows)
print(" ".join(args[:sep]))
calibrate.report(rows)
json.dump(rows, open(out, "w"))
