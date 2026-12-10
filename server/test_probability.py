"""Skill column Probability (09.12.2026): 1106 S2 (11062111) runs with 30/45/60 %% by skill level, skills without it always."""
import random

import skills


def main():
    ok = 0
    row = skills.SKILLS[11062111]
    random.seed(7)
    for level, want in ((1, 3000), (2, 4500), (3, 6000), (5, 6000)):
        hits = sum(skills.Battle._lucky(row, level) for _ in range(20000)) / 2
        good = abs(hits - want) < 250
        print(("ok  " if good else "BAD ") + f"level {level}: {hits:.0f} of 10000, want about {want}")
        ok += good
    plain = skills.SKILLS[55063121]
    good = all(skills.Battle._lucky(plain, 1) for _ in range(1000))
    print(("ok  " if good else "BAD ") + "a skill without Probability always runs")
    ok += good
    print(f"{ok}/5 ok")
    raise SystemExit(0 if ok == 5 else 1)


if __name__ == "__main__":
    main()
