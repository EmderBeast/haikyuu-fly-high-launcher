"""Which skill-table commands the private server's skill interpreter (skills.py) does not know.

A skill row whose trigger key is unknown never fires (skills.Battle._value raises KeyError), an unknown effect key
is skipped. Both are invisible in a match: the skill just does not proc (Discord 18.12.2026: "les skills des joueurs
proc pas tous", Bokuto School Festival +0 Power Attack). This lists them per key with the cards that use them, for
the edition the server runs (or all three table sets with --all).

    python skill_coverage.py            the server's edition
    python skill_coverage.py --all      Global, Global + JP cards, JP
    python skill_coverage.py --card 5505   only the rows of one card (skill ids <card>xxxx)
"""
import argparse
import collections
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TABLES = {
    "global": ROOT / "decoded" / "analysis" / "typed" / "skill.json",
    "glplus": ROOT / "gamedata-glplus" / "typed" / "skill.json",
    "jp": ROOT / "gamedata-jp" / "typed" / "skill.json",
}


def known_keys() -> set[str]:
    """Every CamelCase string literal in skills.py: trigger keys, effect keys and the event keys it reads."""
    return set(re.findall(r'"([A-Z][A-Za-z0-9]+)"', (HERE / "skills.py").read_text(encoding="utf-8")))


def card_of(skill_id: int) -> int | None:
    """Card id of a character skill row (8 digits: <card 4><slot ...>), None for system / bond / coach rows."""
    return skill_id // 10000 if 10_000_000 <= skill_id < 100_000_000 else None


def rows(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else list(data.values())


def unknown(path: Path, card: int | None = None) -> dict[tuple[str, str], set[int]]:
    """(kind, key) -> skill row ids, for keys skills.py does not know."""
    known = known_keys()
    out = collections.defaultdict(set)
    for r in rows(path):
        if card is not None and card_of(r["ID"]) != card:
            continue
        for kind, items in (("trigger", r.get("Trigger")), ("effect", r.get("SkillEffect"))):
            for t in items or []:
                k = t.get("Key")
                if k and k not in known:
                    out[(kind, k)].add(r["ID"])
    return out


def report(name: str, path: Path, card: int | None = None) -> int:
    if not path.exists():
        print(f"== {name}: {path} missing")
        return 0
    miss = unknown(path, card)
    cards = sorted({c for ids in miss.values() for c in map(card_of, ids) if c})
    print(f"== {name}: {len(miss)} unknown keys in {sum(map(len, miss.values()))} rows, {len(cards)} cards")
    for (kind, key), ids in sorted(miss.items(), key=lambda x: (-len(x[1]), x[0])):
        cs = sorted({c for c in map(card_of, ids) if c})
        print(f"  {kind:7} {key}: {len(ids)} rows" + (f", cards {' '.join(map(str, cs))}" if cs else ", system rows"))
    return len(miss)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--card", type=int)
    a = ap.parse_args(argv)
    if a.all:
        for name, path in TABLES.items():
            report(name, path, a.card)
        return
    import edition
    report(edition.label(), edition.TYPED / "skill.json", a.card)


if __name__ == "__main__":
    main()
