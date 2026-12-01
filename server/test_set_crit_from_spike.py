"""Crit damage the spike's skills give the setter counts for the set already (engine.SPIKE_SKILLS_IN_SET):
Garena's critical sets of 5501 are 0.15 higher exactly when the following spike adds a stack of 55013133
(242 of 284), equal when it does not (233 of 236). engine.with_crit_dmg raises a touch's crit damage.
  python test_set_crit_from_spike.py
"""
import engine

checks = []


def check(name, ok, detail=""):
    checks.append(ok)
    print(("ok   " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


des = "12000.000 = (属性值)4000.0000 * (倍率)1 * (爆伤)2.5 * (增伤)1.2 * (威力)1 * (克制系数)1 * (k)1"
pw = engine.Power(12000.0, 6000.0, True, des)
up = engine.with_crit_dmg(pw, 0.15)
check("crit damage 2.5 -> 2.65", "(爆伤)2.65" in up.des, up.des)
check("value and ball power scale with it", abs(up.value - 12720.0) < 1e-6 and abs(up.ball - 6360.0) < 1e-6,
      f"{up.value} {up.ball}")
check("the description starts with the new value", up.des.startswith("12720.000 ="), up.des[:20])
check("a touch that is not critical stays", engine.with_crit_dmg(engine.Power(1.0, 1.0, False, des), 0.15).value == 1.0)
check("switched on", engine.SPIKE_SKILLS_IN_SET)
print("ALL OK" if all(checks) else f"{checks.count(False)} FAILED")
raise SystemExit(0 if all(checks) else 1)
