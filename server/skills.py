"""
Skill interpreter (match engine stage 3): runs the game's own skill tables during a rally.

Data (decoded/analysis/skill_tables.md):
  card skills  = PlayerCard.skills (skilllist ids, base + level-1) -> skilllist.Skillid -> skill rows
               + resonance skills (resonanceskilldetail <card>50<n>, TotalLevel <= resonance level, AddSkill)
  skill row    = TimePoint, Trigger[] (AND of {Key, Args, Cmp, Value}), CD (CDType unit x CDValue),
                 RemainEnergy / EnergyCostList (stamina), SkillEffect[] (AddBuff, AddBuffByLevel, RemoveBuff,
                 LetSkillCD, OverrideSkill ...), Before/AfterSkill chains
  buff row     = Type (2 attribute, 6 action power, 1 marker, 19 crit, 3 result override, 21 morale,
                 5 CD change, 7 armed), ModifyTarget, ModifyType (1 flat, 2 percent), ArgsType/Args,
                 Time unit x TimeValue, OverlayType/OverlayLimit, MountType (1 player, 2 team)

What is approximated (no data says it exactly): the event a timing fires on, the meaning of a few
condition arguments, when a Type 7 (armed) buff converts (here: at the owner's next own touch),
and stacking details. Unknown condition keys fail, so a skill we cannot read does not fire.
Driving skills (ultimates, cast by the user) are not run here (engine stage 4).
"""
import json
import random
from dataclasses import dataclass, field
from pathlib import Path

import edition

ROOT = Path(__file__).parent.parent
CFG = edition.CFG  # tables of the edition the server runs (global / jp)
TYPED = edition.TYPED / "skill.json"
NONE = -2147483648
HOST, GUEST = 0, 1
TEAM_IDS = 13

# skill Type bit flags
DRIVING, PASSIVE = 4, 8
# TimeDef units for buff durations and cooldowns
T_MATCH, T_SET, T_RALLY, T_OWN_SCORE, T_OTHER_SCORE, T_NET, T_TOUCH = 1, 2, 3, 4, 5, 6, 7
T_SERVE, T_DIG_SERVE, T_SAVE, T_SET_TOUCH, T_SPIKE, T_BLOCK, T_DIG_SPIKE, T_DIG_NO_ATTACK = range(8, 16)
T_BOTH_TOUCH, T_OWN_TOUCH, T_OTHER_SPIKE = 18, 19, 20
ENERGY_MAX = 120.0
BOND_NEEDS_MEMBERS = True
BUFF_CHANGE_EVENT = True
BLOCK_MISS_NO_TOUCH = True
BOND_SELF_IS_MEMBERS = True
QUICK_COUNTS_AS_RECEIVE = True
LATE_TPS = ()  # experiment: TimePoints checked after the touch
TP_ORDER = False
# Target 28 (players with a skill of tag arg) also reaches the bench: Garena CC captures (Aone After-School 51033131,
# R2 51035221/31) show the buff on bench players with a block skill too, not only on the court. 7 cards use it
# (1112, 5103, 5104, 5603, 5702, 5801, 5902). False: court only, as up to 12.12.2026.
T28_BENCH = True
NO_TARGET_NO_BUFF = True
OWN_MARK_SKIP = False
SKILL_TAG_ZERO = True  # a tag condition without a number means tag 0 (Power Attack), not "any tag"
BUFF_TAG_EVENT = True  # GetBuffTag / LoseBuffTag / HaveBuffTag read the buff table's Tag column
BUFF_COUNT_EVENT = True  # IGetBuff / BuffNumberDecrease: checked for the holder when that buff comes / shrinks
TYPE_REMOVAL = True  # RemoveRandomTypeBuff / RemoveAllTypeBuff take debuffs (buff table BuffType2) away
COME_ON_NOW = True  # ComeOnPlayer = stands on the court right now (False: or was on it earlier in the set)
POSITION_ARGS = True  # ToPosition 1-4 and PlayerPosition 7 / 8 / none read by their number (rows, leaving, bench)
BENCH_CD_FREEZE = False  # experiment: cooldowns of players who are not on the court stand still
RESET_AT_ENTRY = True  # see _reset_waiting
RESET_CONSUME = True
SEL6_ALL = True  # cooldown buffs with selector 6 act on every Ultimate (False: Block Ultimates only)
STAMINA_FORMS = True  # stamina buffs with a duration or with ArgsType 3 / 9 / 10 change stamina too (once)
STAMINA_COUNTERS = True  # AddBuffByTeamEnergyCost / AddBuffByPropertyCostByLevel count stamina spent / regained
LOSE_DEBUFF_EVENT = True  # ILoseDeBuff: checked for the holder for every stack of a debuff he loses
TAG_KEYS = {"GetBuffTag", "LoseBuffTag", "HaveBuffTag"}  # their Value names the tag (none = tag 0)
# trigger keys that never keep an ultimate out of a window (none of them is a failed_condition in the 3741
# captured windows with failed_skill_infos)
WINDOW_IGNORED: set = set()
WINDOW_ORDER = ("energy", "cd", "silence", "trigger")  # which reason Garena names first
# Type 16 buffs: "opponent players cannot cast Spike / Receive Ultimates" (5602's 56022121 ModifyTarget 4 /
# 56022141 5); they lock only real ultimates (SkillUniqueType 1) of that gate: captured windows with the buff
# on: 23 of 28 such spike ultimates NoSlienced (the rest offered), never 55022111 / 57022111 / 111851111
SILENCE_GATE = {4: "spike", 5: "catch", 6: "block"}
LATE_CROSSING_CD = True  # see Battle.received
SEL6_PASSIVES = True  # see Battle._cd_skills
TARGETS_20_15_12_30 = True  # see Battle._targets
PRETICK_ANSWER = True  # see Battle.add_buff
ARGS16 = True  # see Battle._buff_value
PRE_CRIT = True  # GetPreCrit triggers (see Battle.event_of)
# Team Morale gained in the match (team property 137 AddMorale, decoded/analysis/config_consts.txt): counted by
# Battle.gain_morale, read by TeamGetMoraleBuff / AddBuffBySelfTeamProperty / GetOwnTeamProperty 137. 7 cards use it
# (5201-5206 Blazing Beach, 5505 Bokuto / 5506 Konoha School Festival). False: as up to 18.12.2026, their "for every 10
# Team Morale your side gains" parts never ran (Discord 18.12.: Bokuto ScF "Power Attack stat Up ... by 0 points").
MORALE_GAIN_EVENT = True
ADD_MORALE = 137
SELF_RATIO = True  # ArgsType 3 on its own property: of the buffed value (see Battle._buff_value)
ARGS9_POWER_SNAP = True  # ArgsType 9 power buffs: stacks counted when given (see _buff_value)
BUFFCOUNT_TP2 = True  # see Battle.event_of
TAG_CD_CUT_ONLY = True  # see Battle._passes
TAGCD_SECOND_PASS = True  # see Battle.rally_start
END_COUNT_CHECK = True  # see Battle.rally_end
MORALE_VARIANT = True  # lent morale skills replace the morale skill (see _arm_all)
RATIO_PER_TOUCH = True  # ...worked out once per touch, as Garena gives it again after every touch
ARGS4 = True  # see Battle._buff_value
GROUP_HOME = True  # TeamSpecificGroup reads the home team's specialty (see _value)
SPEC_HOME = True  # TeamSpecific too: own = home, other = away, for both sides
BLOCK_LATE = False  # see Battle._run / _arm_all; off: LATE_TP5_FORMULAS covers the block (both on counted twice: base 4908 -> 4469)
UNANSWERED_CROSSING = True  # a crossing nobody touched after (an ace, a kill) still counts
LATE_CROSSING_BUFFS = False  # buffs counted in crossings: at the crossing (see Battle.received)
DEFENSE_CROSSING = False  # see Battle._cooling (tried: 1033 instead of 1045 equal windows)
# skill column Probability (x10000, one value per skill level, the last one for higher levels): the skill runs only with
# that chance once its conditions hold. Only 3 skills have it (Global and JP alike): 11062111 (1106 S2 "60% chance to
# remove debuffs", 3000/4500/6000), 5100006 (7000) and 12162121 (1000). Up to 09.12.2026 the column was not read.
PROBABILITY = True
# Korai (5701) in the first line-up place (index 0 of the formation, the first server): his S3 property buffs
# ("Awareness over 105 %: Strength +50 %" 57013164, "Reflex over 100 %: Spirit +70 %" 57013165, one rally) are not
# given again for the next rally when they run out, so he has them only every other rally. In every other place
# they are renewed each rally end. Captures (22.12.2026): at index 0 we had them and Garena did not in 67 and 75
# of about 210 rallies, elsewhere in 12 of 363 and 0 of 363. The CC simulator has the same rule (korS3Pos1).
KORAI_S3_POS1 = True
KORAI_S3 = {57013162: 57013164, 57013163: 57013165}  # skill -> the buff it gives


# Type 5 buffs, selector 5 / 7 (by skill tag): the player Ultimates of those tags, also the set and serve ones, which
# are passive rows (PlayerSkillCDType 1, not DRIVING). Selector 5 was DRIVING only, selector 7 was not read: Aone's
# 52032121 ("cooldown of opponents' Set skills +4") and Kageyama's 11094121 (Block skills +4) did nothing.
TAG_CD_PASSIVE_ULTS = True
# 52032121 also puts a set skill that is ready on cooldown (captures: all 14 opposing set skills reported a cooldown
# right after it, 12 of them exactly 4). Selector 7 (11094121) only adds to running ones: ready block skills
# reported 0 or nothing after it.
CD_ADD_STARTS_READY = True
# Skills whose OtherLastTouchBallIsCrit means the opponent's critical *spike* (5702 Resonance II 57025241: "When
# the opponent player performs a Critical spike"; the table only asks for OtherFormulaResult of formula 5, which
# any earlier spike satisfies). Others mean any critical play (11093131, 51011121).
CRIT_SPIKE_ONLY = {57025241}
# IsCurrentFormulaCrit: only a critical touch of the owner's own side (16013111 "When your players land Critical
# Spikes"; every other skill with it speaks of the own player or side). False: the opponent's counted too.
CRIT_OWN_SIDE = True
# Skills that use up a buff which other skills of the same touch still ask for: they run after those (TP_ORDER is
# off, so the list order decided). 59013131 (Hinata Jazz, TimePoint 3) removed the 59013111 stacks before the
# TimePoint 2 skills 59015211 / 59015421 were checked: Garena gives both at that spike, we never gave 59015421.
SPEND_LAST = {59013131}


def _stag(skill: dict) -> int:
    """SkillTagType of a skill: 0 Power Attack (the table leaves the field out), 1 Quick Attack,
    2 Block, 3 Receive, 4 Serve, 5 Set; -1 = no tag."""
    if not skill:
        return -1
    v = skill.get("SkillTagType", 0)
    return v if isinstance(v, int) and v != NONE else (0 if v is None else -1)


# Skills that also count with a second tag. Skill text of 5701's ultimate [SCORING MACHINE] (57014111): "When your
# Lineup Specialty is Block or Quick ATK, ... [SCORING MACHINE] is also treated as a Quick Spike skill" (the only
# such text in the game). Club boss capture (match_msgs.json, home Lineup Specialty Quick ATK): with every
# 57014111 spike Korai's [Well-Rounded] (57013151) rose by 3 = 57013121 (+2, own player uses a tag-1 skill) +
# 57013152 (+1, his own tag-1 spike), so Garena counts the ultimate as tag 1 there.
# skill id -> (TeamSpecificGroup of the owner's team that switches it on, the extra tag)
EXTRA_TAGS = {57014111: (0, 1)}


def _tag(row: dict):
    """Tag of a buff row (0 morale skill, 3 stamina recovery, 7 Attack Tempo, ...) or None."""
    v = row.get("Tag")
    return v if isinstance(v, int) and v != NONE else None
FRESH_AT_END = True
SNAPSHOT = True  # ArgsType 10 values are fixed when the buff is given
TEAM_BUFF_EVENT = True
EARLY_TP5 = True
# TimePoint 5 skills at a receive (2), block (6) or dig (7) come after the touch's power: in Garena's
# property_data the block value of power_des is the stat right after the TimePoint 3 buffs of the block
# frame, before the TimePoint 5 ones of the same frame (57011123 0 of 810 blocks, 44 of 44 spikes).
LATE_TP5_FORMULAS = {2, 6, 7}  # see _event_at
CRIT_EVENT = True
RESULT_KEYS = {"TouchBallEvaluate", "IsFormulaCrit", "IsCurrentFormulaCrit", "OwnFRWithStep", "OtherFRWithStep",
               "OtherFormulaResult", "OwnFormulaResultAfterPower", "OwnFormulaResultByLink",
               "OwnFormulaResult", "OwnTounchBallNumber", "LastFormula"}
TOUCH_OK = {1: 1, 2: 3, 3: 3, 4: 4, 5: 4, 6: 2, 7: 3, 8: 3}  # formula -> lowest result that is not BAD
TOUCH_TOP = {1: 1, 2: 5, 3: 5, 4: 5, 5: 5, 6: 3, 7: 5, 8: 5}  # formula -> lowest PERFECT result
SERVE_EVALUATE = 0  # what a serve counts as (0 BAD / 1 / 2 PERFECT)
COUNTERS = {0: 3, 3: 1, 1: 2, 2: 0}  # Lineup Specialty -> the one it counters
STATE_SKILLS = True
_CHECKABLE: dict[int, bool] = {}  # skill id -> all its trigger keys are known
USE_UP = False  # an armed buff stays when its lent skill has run (Garena never sent its removal)
OWN_CLOCKS = False  # OverlayType 1 stacks with their own duration: no gain on the captures so far
GRANTED = True  # armed buffs lend skills (False: the older "armed buff turns into its inner buff")
STAMINA = 8  # property id
PROP_TP7_TOUCH = True  # TimePoint 7 property-only skills are checked at every touch, last
PROP_KEYS = {"GetProperty", "GetOwnTeamProperty", "ComeOnPlayer"}
PROP_SECOND_PASS = True  # property-only start skills are checked again after the start buffs
CHAIN_TRIGGERS = True  # Before/AfterSkills check their own triggers
LAST_SCORING_TOUCH = True  # LastFormula at RoundEnd = the scoring team's last touch
TA_FIRST = 300  # TA0-TA22 (PropertyType 300-322): per-match counters that buffs write and other buffs read
FATIGUE_20, FATIGUE_50, FATIGUE_IMMUNE = 20019, 20020, 20021
FORMULA_UNIT = {1: T_SERVE, 2: T_DIG_SERVE, 3: T_SAVE, 4: T_SET_TOUCH, 5: T_SPIKE, 6: T_BLOCK, 7: T_DIG_SPIKE,
                8: T_DIG_NO_ATTACK}
CATCH = {2, 3, 7, 8}
FORMULA_PROP = {1: 5, 2: 4, 3: 6, 4: 2, 5: 1, 6: 3, 7: 4, 8: 4}  # stat each formula uses
# trigger commands read since 22.12.2026 (before, a skill with one of them never ran; see skill_coverage.py)
NEW_TOUCH_KEYS = {"SelfCatchResult", "LastTouchBallManHaveBuffType1", "LastTouchBallManHaveDebuff",
                  "LastTouchBallManPlayerTag", "TouchBallManPlayerTag", "OtherLastTouchBallManBuffNumber",
                  "OtherLastTouchBallManProperty", "OtherLastTouchBallFormulaResult", "LastTouchBallManAttackBehaviour",
                  "BallPossession", "UseEffectTypeSkill", "AnohterSkillTagType", "LastSkillBehaviour"}
# their Value names the player tag (0 power, 1 quick, 2 block, 3 receive, 4 serve, 5 set; playerlist.PlayerTag)
PLAYER_TAG_KEYS = {"GetPlayerTag", "TouchBallManPlayerTag", "LastTouchBallManPlayerTag"}
TOUCH_KEYS = {"GetSelfFormulaType", "SelfFormulaIsCatch", "SelfTouchBallMan", "MyTouchBallSkillTagType",
              "TouchBallSkillTagType", "OwnPlayerUniqueSkillTagType", "TouchBallPlayerProfile",
              "SelfFormulaTypeIsAttack", "OwnTounchBallNumber", "TouchBallEvaluate",
              "TouchBallSkillEnergyCostList", "TeamParticipateMultipleBlock", "FormulaType", "SomeoneTouchBall",
              "OtherFormulaResult", "OwnFormulaResultAfterPower", "OwnFormulaResultByLink",
              "OwnPlayerTouchBallSkillTagType", "TouchBallTeam", "Link", "IsFormulaCrit", "IsCurrentFormulaCrit",
              "TouchBallSkillUnique", "LastFormula", "IAttackType", "OwnFRWithStep", "OtherFRWithStep",
              "OwnFormulaResult", "SelfIsLastTouchBallMan", "OwnLastTouchBallManIsSelf", "ParticipateMultipleBlock"}
TOUCH_KEYS |= NEW_TOUCH_KEYS
RESULT_KEYS |= {"SelfCatchResult", "LastTouchBallManAttackBehaviour"}
VALUE_IS_TAG = TAG_KEYS | PLAYER_TAG_KEYS
MORALE_MAX = 120


def _load(name):
    return json.loads((CFG / f"{name}.json").read_text(encoding="utf-8"))


def _list(v):
    if v is None or v == NONE:
        return []
    return v if isinstance(v, list) else [v]


def _flat(v):
    """Some table columns are nested lists; flatten them to ints."""
    out = []
    for x in _list(v):
        out += _flat(x) if isinstance(x, list) else [x]
    return out


def _num(v, default=0):
    return v if isinstance(v, int) and v != NONE else default


SKILLS = {s["ID"]: s for s in json.loads(TYPED.read_text(encoding="utf-8"))} if TYPED.exists() else {}
BUFFS = {b.get("ID", 0): b for b in _load("buff")} if (CFG / "buff.json").exists() else {}
SKILLLIST = {r["ID"]: r for r in _load("skilllist")} if (CFG / "skilllist.json").exists() else {}
RESONANCE = {r["ID"]: r for r in _load("resonanceskilldetail")} if (CFG / "resonanceskilldetail.json").exists() else {}
COACHBUFF = {r["ID"]: r for r in _load("coachbuff")} if (CFG / "coachbuff.json").exists() else {}
PLAYERS = {r["ID"]: r for r in _load("playerlist")} if (CFG / "playerlist.json").exists() else {}
TRAMMEL = {r["ID"]: r for r in _load("trammel")} if (CFG / "trammel.json").exists() else {}
# 12.12.2026: Shirabu BB (5205) R4 exit buff 52055421 (+40 % Strength/Spirit when his S3 ends the awakening, AfterSkill
# of 52053121). The table checks SkillResonanceNumber >= 10 (= R4); Garena gave it at every step up to 11.12.2026 and from
# R2 (TotalLevel 6) on since 12.12.2026 (the user). The removal 52055431 stays in the R4 step. None = as the table.
SHIRABU_R4_FROM = 6
if SHIRABU_R4_FROM is not None and 52055421 in SKILLS:
    for _t in SKILLS[52055421].get("Trigger") or []:
        if _t.get("Key") == "SkillResonanceNumber":
            _t["Value"] = SHIRABU_R4_FROM
# school bonds: line-up bond ids under 100 are schools (schoolinfoconfig ID), their bond row is
# TrammeIsSchool (11 -> 1072: four Karasuno players of its CharacterID list)
SCHOOL_BOND = ({r["ID"]: _num(r.get("TrammeIsSchool")) for r in _load("schoolinfoconfig")}
               if (CFG / "schoolinfoconfig.json").exists() else {})
# bonds with a joint skill (trammelskill: 1001, 1019, 1031, 1254) -> their skill list ids; the line-up
# lists a second id for them (100107 next to 100101) that Garena never reports as active
BOND_SKILL_IDS: dict[int, set] = {}
for _r in (_load("trammelskill") if (CFG / "trammelskill.json").exists() else []):
    BOND_SKILL_IDS.setdefault(_r["TrammelID"], set()).add(_r["SkillListID"])
TRAMMELPROPERTY = {r["ID"]: r for r in _load("trammelproperty")} \
    if (CFG / "trammelproperty.json").exists() else {}
BOND_LINES: dict[int, list] = {}  # bond -> its characters in row order
for _r in sorted(TRAMMELPROPERTY.values(), key=lambda r: r["ID"]):
    if _r["CharacterPropertyID"] not in BOND_LINES.setdefault(_r["TrammelID"], []):
        BOND_LINES[_r["TrammelID"]].append(_r["CharacterPropertyID"])
AVAILABLE = bool(SKILLS and BUFFS)
# behaviour skill -> the skills that put it in with OverrideSkill
OVERRIDDEN_BY: dict[int, list[int]] = {}
for _sid, _s in SKILLS.items():
    for _e in _s.get("SkillEffect") or []:
        if isinstance(_e, dict) and _e.get("Key") == "OverrideSkill":
            OVERRIDDEN_BY.setdefault(_num(_e.get("V1")), []).append(_sid)

# skills that only run as part of another one (Before/AfterSkill, OverrideSkill, LetSkillCD targets)
# or carry the touch itself (SkillBehaviour): never fired on their own
# buffs some skill waits for: "getbuff" (IGetBuff) / "buffdown" (BuffNumberDecrease) -> buff ids
WATCHED = {ev: {_num(t.get("Args")) for s in SKILLS.values() for t in s.get("Trigger") or []
                if isinstance(t, dict) and t.get("Key") == key}
           for ev, key in (("getbuff", "IGetBuff"), ("buffdown", "BuffNumberDecrease"))}
CHAINED = {x for s in SKILLS.values() for k in ("BeforeSkill", "AfterSkill") for x in _flat(s.get(k))} | {
    _num(e.get("V1")) for s in SKILLS.values() for e in s.get("SkillEffect") or []
    if e.get("Key") == "OverrideSkill"} | {
    s["ID"] for s in SKILLS.values() if any(e.get("Key") == "SkillBehaviour" for e in s.get("SkillEffect") or [])}


def bond_row(fid: int) -> dict | None:
    """trammel row of a line-up bond id (formation.fetter_id_levels): skill list id // 100, school ids
    (under 100) through their school's bond."""
    return TRAMMEL.get(SCHOOL_BOND.get(fid, 0) if fid < 100 else fid // 100)


# Bonds whose skill list lines are not SkillCharacterID's first: line (= place of the listed row's character) -> who
# the line's skills belong to. The tables do not tell, so read from the skill texts and the stat each line gives:
# 1033 "YAKU's Receive and LEV's Quick Attack" has Quick in line 0 (game, friendly match 22.12.2026: Quick on Lev,
# Receive on Yaku), 1023 the same with Kindaichi / Kunimi; 1210's line 0 is Satori's (Awareness to 0, DEF Technique)
# and line 1 asks for Osamu's place relative to the owner, so it is Atsumu's.
BOND_LINE_OWNERS = {1023: (1213, 1212), 1033: (1311, 1303), 1210: (5601, 5602, 5603)}


def bond_owner(fid: int, tram: dict) -> int:
    """Character a bond's skill line belongs to ("self" of its effects, "I serve" of its triggers): the
    first line that has skills is SkillCharacterID's, the later ones the other characters' in
    trammelproperty order (captures: 111661125 only on 2513, 111441115 only on 5003, SkillCharacterID
    is 2510 / 5001; bond 1197 has skills in its second line only and they are SkillCharacterID's)."""
    who = _num(tram.get("SkillCharacterID"))
    row = TRAMMELPROPERTY.get(fid)
    if not who or not row or row["TrammelID"] in BOND_SKILL_IDS:
        return who
    chars = BOND_LINES[row["TrammelID"]]
    fixed = BOND_LINE_OWNERS.get(row["TrammelID"])
    if fixed:
        return fixed[chars.index(row["CharacterPropertyID"])]
    base = row["TrammelID"] * 100 + row["TrammelLevel"]
    lines = [k for k in range(len(chars)) if _list((SKILLLIST.get(base + 10 * k) or {}).get("Skillid"))]
    line = chars.index(row["CharacterPropertyID"])
    rank = lines.index(line) if line in lines else 0
    others = [c for c in chars if c != who]
    return others[rank - 1] if 0 < rank <= len(others) else who


def bond_skill_row(fid: int) -> dict | None:
    """skill list row of a line-up bond id. The id is a trammelproperty row (bond, level, character);
    the bond's skills are in skill list rows bond*100 + 10*line + level, one line per character
    (01-05 first, 11-15 second, 21-25 third). The two tables do not share ids for the later lines:
    116610 (bond 1166 level 5, second character) has its skill in 116615 (captures: buffs 111661130
    with line-ups that list 116605 and 116610). Bonds with a joint skill keep their listed id."""
    row = TRAMMELPROPERTY.get(fid)
    if not row or row["TrammelID"] in BOND_SKILL_IDS:
        return SKILLLIST.get(fid)
    line = BOND_LINES[row["TrammelID"]].index(row["CharacterPropertyID"])
    return SKILLLIST.get(row["TrammelID"] * 100 + 10 * line + row["TrammelLevel"])


def active_bonds(fetter_ids, conf_ids) -> list[int]:
    """Bonds of a line-up that are active with these players in the first seven places (court and
    libero; the bench does not count): "Activate by deploying N players from this Bond", N =
    CharacterNumber of the bond's CharacterID list. In line-up order without repeats, as Garena lists
    them in team_data.trammel_ids at the match start and in every 0x0309 reply (all 174 captured cases,
    order included)."""
    here = {c % 10000 for c in conf_ids}
    out = []
    for fid in dict.fromkeys(fetter_ids):
        tram = bond_row(fid)
        if not tram:
            continue
        if fid >= 100 and fid // 100 in BOND_SKILL_IDS and fid not in BOND_SKILL_IDS[fid // 100]:
            continue
        need = _num(tram.get("CharacterNumber"))
        if BOND_NEEDS_MEMBERS and need and len(here & set(_flat(tram.get("CharacterID")))) < need:
            continue
        out.append(fid)
    return out


def card_skills(card, resonance: bool = True) -> list[tuple[int, int]]:
    """(skill row id, level) for a PlayerCard: its 4 skill slots plus unlocked resonance skills."""
    out = []
    for sl in card.skills:
        row = SKILLLIST.get(sl)
        if not row:
            continue
        level = _num(row.get("Skilllevel"), 1)
        out += [(sid, level) for sid in _list(row.get("Skillid"))]
    reso = card.skill_resonance_unlock_level if resonance else -1
    import gameconfig  # tier rows via resonanceskillmodel: their ids are not conf_id-based for every card
    for row in gameconfig.resonance_rows(card.conf_id):
        if _num(row.get("TotalLevel"), 99) <= reso:
            out += [(sid, 1) for sid in _flat(row.get("AddSkill"))]
    return [(sid, lv) for sid, lv in out if sid in SKILLS]


# ---------------------------------------------------------------- state

@dataclass
class Buff:
    id: int
    row: dict
    stacks: int
    left: int | None  # remaining duration in row Time units (None = until removed)
    caster: int
    level: int = 1  # level of the skill that gave it (armed buffs convert to the inner buff of that level)
    lefts: list | None = None  # OverlayType 1: remaining duration of every stack (each has its own clock)
    snap: int | None = None  # ArgsType 10: stacks of the counted buff when this buff was given
    wide: bool = False  # given to a group (team, row, ...), not just to the caster himself
    fixed: float | None = None  # TA buffs: the value of one stack, worked out when the buff was given


def _count_tp7(skill: dict) -> bool:
    keys = {t.get("Key") for t in skill.get("Trigger") or []}
    return bool(keys) and keys <= {"TeamBuffNumber", "BuffNumber"} and _num(skill.get("TimePoint")) == 7


def _own_touch_only(skill: dict) -> bool:
    keys = {t.get("Key") for t in skill.get("Trigger") or []}
    return bool(keys) and keys <= {"TeamBuffNumber", "BuffNumber"} and _num(skill.get("TimePoint")) == 2


@dataclass
class Ctx:
    """What is happening when skills are checked."""
    event: str  # "start", "touch", "after", "end", "over"
    actor: int | None = None
    formula: int = 0
    link: int = 0
    result: int = -1
    crit: bool = False
    skill_id: int = 0  # skill the toucher uses (default action or an override)
    scorer: int | None = None
    driving: bool = False  # checking a manually cast skill (ultimate / morale)
    gate: str = ""  # "spike", "block" or "catch": which ultimate trigger this touch is
    hand: int = 0  # hand serve result 1 bad / 2 normal / 3 good
    tag: int = -1  # buff tag of a "gettag" / "losetag" event
    buff: int = 0  # buff of a "getbuff" / "buffdown" event
    count: int = 0  # stacks that came / went in that event


@dataclass
class Cast:
    skill_id: int
    player: int
    level: int


@dataclass
class BuffChange:
    entity: tuple  # ("p", id) or ("t", team); ("e", id) = that player's stamina is now `count`
    buff_id: int
    count: int
    cd: int
    value: float | None = None  # shown value of one stack (share or points), see Battle.flush


# the game's effect window reads a buff's number from FrameData.buff_modified_data, which Garena sends with
# every buff of these types (captured matches, 22.12.2026); without it the client shows 0 for a worked-out one
SHOWN_TYPES = {2, 5, 6, 13, 17, 21, 22}
WORKED_OUT = {3, 9, 10, 12, 13, 15, 16, 18}  # ArgsType whose value can change while the buff stays
TEAM_MORALE_PROPS = (7, 137)  # ArgsType 12 team properties we count: Morale, Morale gained in the match


class Battle:
    """Skill/buff state of one match."""

    def __init__(self, info, stats: dict):
        self.stats = stats  # base attributes (engine.stats_for)
        # Lineup Specialty (formation.genre: 0 Power ATK, 1 Quick ATK, 2 Block, 3 Receive, 4 none).
        # Rule text of the game: Power Attack counters Receive, Receive counters Quick Attack, Quick
        # Attack counters Block, Block counters Power Attack.
        genre = {HOST: info.home.formation.genre.value, GUEST: info.away.formation.genre.value}
        self.genre = genre
        self.counter = {t: COUNTERS.get(genre[t]) == genre[1 - t] for t in (HOST, GUEST)}
        self.cards = {}
        self.skills: dict[int, list[tuple[dict, int]]] = {}
        self.bond_members: dict[tuple[int, int], list[int]] = {}  # (owner, bond skill id) -> members
        self.fetters = {HOST: list(info.home.formation.fetter_id_levels),
                        GUEST: list(info.away.formation.fetter_id_levels)}
        self.bonds: dict[int, list[int]] = {HOST: [], GUEST: []}  # active bond ids (trammel_ids)
        self.lineup: dict[int, set] = {HOST: set(), GUEST: set()}  # first seven places, after substitutions
        self.bond_lineup: dict[int, set] = {HOST: set(), GUEST: set()}  # ... counted for bonds (user subs only)
        self._bond_given: dict[tuple[int, int], tuple] = {}  # (team, bond id) -> (owner, skill entries, members)
        self._lead: dict[int, int | None] = {}
        extras = {}  # pid -> skill ids Garena listed for the player (PlayerCardInfo.skill_extras)
        for team, t in ((HOST, info.home), (GUEST, info.away)):
            for i, p in enumerate(t.formation.players):
                if p.info.conf_id:
                    pid = team * TEAM_IDS + i
                    self.cards[pid] = p.info
                    extras[pid] = [e.skill_id for e in p.skill_extras if e.skill_id in SKILLS]
                    own = [(SKILLS[sid], lv) for sid, lv in card_skills(p.info, resonance=not extras[pid])]
                    # skill_extras = resonance, specialty sets, recalling and coach skills, as the
                    # server computed them for this room; used as is when present
                    self.skills[pid] = own + [(SKILLS[sid], self._extra_level(p, sid)) for sid in extras[pid]]
        self.buffs: dict[tuple, dict[int, Buff]] = {}  # entity -> buff id -> Buff
        self.jobs = {pid: _num(PLAYERS.get(c.conf_id, {}).get("Job")) for pid, c in self.cards.items()}
        for team, t in ((HOST, info.home), (GUEST, info.away)):
            lead = min((p for p in self.cards if self.team_of(p) == team), default=None)
            # players without skill_extras (rooms we built ourselves): coach position buffs from the tables.
            # Per player: matches.switch_coach writes them into the extras of players that have extras (memory,
            # potential sets), so a team with one such card left the others without any coach skill before
            for jb in t.formation.coach_card.job_buffs:  # coachbuff row -> skill for that position
                # CoachBuffId is one skill or a list (80 of 330 rows, e.g. 4071 [6113008, 6113018]:
                # ATK Technique and stamina on scoring): every listed skill goes to the position
                sids = _flat(COACHBUFF.get(jb.buff_id, {}).get("CoachBuffId"))
                for pid in [p for p in self.cards if self.team_of(p) == team and self.jobs.get(p) == jb.job
                            and not extras.get(p)]:
                    self.skills[pid] += [(SKILLS[sid], 1) for sid in sids if sid in SKILLS]
            if lead is not None and TEAM_BUFF_EVENT:  # the game's own marker rules (ids under 1000)
                self.skills[lead] += [(sk, 1) for sid, sk in SKILLS.items() if 0 < sid < 1000 and any(
                    t.get("Key") == "TeamBuffNumberChange" for t in sk.get("Trigger") or [])]
            if lead is not None:  # team-wide extras (e.g. 6100121 → ourTeam)
                self.skills[lead] += [(SKILLS[e.skill_id], 1) for e in t.skill_extras if e.skill_id in SKILLS]
            # bonds: only those with enough members in the first seven places are active (see
            # active_bonds); substitutions change that from the next rally on (rally_start)
            self._lead[team] = lead
            self.lineup[team] = {p for p in self.cards if self.team_of(p) == team and p % TEAM_IDS < 7}
            self.bond_lineup[team] = set(self.lineup[team])
            self._set_bonds(team)
        self.cd: dict[tuple[int, int], list] = {}  # (pid, skill id) -> [unit, left]
        self._answering = False  # inside the before-skills of the touch that answers a crossing
        self.hand_hint = 0  # replays: the hand serve result read from the capture (calibrate.py)
        self._ratio_busy: set = set()  # self-ratio buffs being worked out (see _buff_value)
        self._late: set = set()  # (entity, buff) given with a block that do not count for it yet
        self._late_on = False
        self._block_now = False
        self._crossed = False
        self._bond: list | None = None  # members of the bond whose skill is running
        self._wide = False  # the buff being given goes to a group (see Buff.wide)
        self.energy = {pid: ENERGY_MAX for pid in self.cards}
        self.morale = [0.0, 0.0]
        self.morale_gained = [0.0, 0.0]  # all Team Morale each team gained in the match (see gain_morale)
        self._gaining = False  # TeamGetMoraleBuff skills are running
        self.on_court: set[int] = set()
        self.was_on_court: set[int] = set()
        self.ever_on_court: set[int] = set()  # stood on the court in this set
        self.behind_libero: set[int] = set()  # replaced by their team's libero right now
        self.morale_active = [0, 0]  # touches left of a released morale skill
        self.front: dict[int, set] = {}  # team -> front-row player ids this rally
        self.was_front: dict[int, set] = {}  # ... in the rally before
        self.last_winner: int | None = None
        # rotation slot (0..5) of the players on court: starters by line-up order, whoever comes in
        # takes the slot of the one who left. Diagonal partners are the slots three apart.
        self.slot = {pid: pid % TEAM_IDS for pid in self.cards if pid % TEAM_IDS < 6}
        self._copying = False
        self._lender: int | None = None  # caster of the armed buff whose lent skill is being checked
        self._cd_tag: int | None = None  # tag of the skill whose cooldown just ended (see _cd_done)
        self._tbuff: int | None = None  # team buff whose count just changed (see _team_buff_changed)
        self._fresh: set | None = None  # buffs given while the rally-end skills run
        self._pbuff: set = set()  # buffs whose change is being handled (see _buff_changed)
        self._tags: set = set()  # (event, tag) being handled (see _tag_event)
        self._losing = False  # ILoseDeBuff skills are being checked (see _debuff_lost)
        self._counting: set = set()  # (event, buff) being handled (see _count_event)
        self.spent: dict[int, float] = {}  # team -> stamina its players have spent so far
        self.healed: dict[int, float] = {}  # player -> stamina he has got back so far
        self._paid: dict[tuple, float] = {}  # (owner, buff) -> part of spent / healed already turned into stacks
        self._entered: int | None = None  # ultimate that just went on cooldown (SkillEnterCD)
        self._korai_off: set = set()  # (player, skill) not checked this rally (see KORAI_S3_POS1)
        self.last_skill: dict[int, int] = {}  # player -> skill id of his last touch
        self.last_tag: dict[int, int] = {}  # player -> tag of the last skill (with a tag) he touched with
        self.ptags = {pid: set(_flat(PLAYERS.get(c.conf_id, {}).get("PlayerTag"))) for pid, c in self.cards.items()}
        self.schools = {pid: _num(PLAYERS.get(c.conf_id, {}).get("SchoolID")) for pid, c in self.cards.items()}
        self._healing = False  # OneFPSEnergyHeal skills are running
        self.points = [0, 0]  # rallies won by each team in this match
        self.history: list[tuple] = []  # (team, link, formula, result, player, crit) this rally
        self.casts: list[Cast] = []  # collected since the last flush
        self.changes: list[BuffChange] = []
        self.display = False  # fill BuffChange.value (a live match); simulations do not need it
        self.shown: dict[tuple, float] = {}  # (entity, buff) -> value the client has
        self.armed_fired: set = set()

    def _set_bonds(self, team: int):
        """Bonds of the team active with its current line-up (self.bond_lineup): skills of bonds that came
        in are added, those of bonds that went out stop. Their buffs that are still running stay:
        Garena sends no removal for them (garena2, hfa_1, hfa_3, hfa_series1: bond 1001/1187 buffs
        stay listed for the rest of the match after the bond went out)."""
        now = active_bonds(self.fetters[team], [self.cards[p].conf_id for p in self.bond_lineup[team]])
        if now == self.bonds[team]:
            return
        for fid in self.bonds[team]:
            if fid not in now:
                owner, entries, _ = self._bond_given.pop((team, fid), (None, [], {}))
                if owner is not None:
                    self.skills[owner] = [e for e in self.skills[owner] if not any(e is x for x in entries)]
        for fid in now:
            if fid not in self.bonds[team]:
                self._bond_on(team, fid)
        self.bonds[team] = now
        self.bond_members = {}
        for owner, _, members in self._bond_given.values():
            self.bond_members.update(members)

    def _bond_on(self, team: int, fid: int):
        lead = self._lead.get(team)
        sl = bond_skill_row(fid)  # school bonds have no skills
        if not sl or lead is None:
            return
        # a bond's skills belong to its SkillCharacterID (trammel.json): triggers such as
        # "I serve" are about that player, not about the first one of the line-up
        tram = bond_row(fid) or {}
        who = bond_owner(fid, tram)
        owner = next((p for p in self.cards if self.team_of(p) == team
                      and self.cards[p].conf_id % 10000 == who), None if who else lead)
        if owner is None:
            # the bond's skill character is not in this team: its skill does not run
            # (captures: bond 1184 with only 5501 and 5502 never gave its round-start buff)
            return
        entries = [(SKILLS[s], _num(sl.get("Skilllevel"), 1)) for s in _list(sl.get("Skillid")) if s in SKILLS]
        self.skills[owner] += entries
        chars = set(_flat(tram.get("CharacterID")))
        members = {}
        for s in _list(sl.get("Skillid")):
            keys = {t.get("Key") for t in SKILLS.get(s, {}).get("Trigger") or []}
            if "RoundStart" not in keys or "OwnPlayerPosition" in keys:
                continue  # skills about named players are their SkillCharacterID's
            members[(owner, s)] = [p for p in self.cards if self.team_of(p) == team
                                   and self.cards[p].conf_id % 10000 in chars]
        self._bond_given[(team, fid)] = (owner, entries, members)

    def substitute(self, on: int, off: int, user: bool = True):
        """A substitution (on comes in for off): line-up places change. Only the user's own
        substitutions (0x0309) change the active bonds, from the next rally_start on. Substitutions of
        the server's side (sent in the frames) do not: Garena kept the opponent's bond buffs after them
        (hfa_atsumu2: bond 1213 after 5702 went out, 19 touches; hfa_peak2111)."""
        team = self.team_of(off)
        if on in self.cards and self.team_of(on) == team and off in self.lineup[team] and on not in self.lineup[team]:
            self.lineup[team] = (self.lineup[team] - {off}) | {on}
            if user and off in self.bond_lineup[team]:
                self.bond_lineup[team] = (self.bond_lineup[team] - {off}) | {on}

    def _follow_lineup(self, subs):
        """Line-up places from who stands on the court (or behind the libero) now. Replays of captures
        do not see the user's substitutions (Garena echoes them in the 0x0309 reply, not in the frames):
        a player new on the court took the place of a line-up player who is gone; the libero's place
        stays, and a player missing from the court already in the rally before (behind the libero
        without a new swap message) is the last one taken to have left. Only the user's side (HOST)
        substitutes that way; the other side's changes all come in the frames."""
        for on, off in subs:  # the server side's substitutions and libero swaps
            self.substitute(on, off, user=False)
        for team in (HOST, GUEST):
            here = {p for p in self.on_court | self.behind_libero if self.team_of(p) == team}
            if len([p for p in self.on_court if self.team_of(p) == team]) < 6:
                continue  # no full court known: keep the line-up as it is
            new = sorted(here - self.lineup[team])
            if new:
                gone = sorted((p for p in self.lineup[team] if p not in here and p % TEAM_IDS != 6),
                              key=lambda p: (p not in self.was_on_court, p))
                for on, off in zip(new, gone):  # the user's substitutions (the user is HOST)
                    self.substitute(on, off, user=team == HOST)
            self._set_bonds(team)

    @staticmethod
    def _extra_level(entry, sid: int) -> int:
        """Level for an extra skill: recalling skills (2xxxxxxxx) use the recalling stage (buff
        215701111 + stage 5 - 1 = 215701115 as in the captures), the others level 1."""
        if 200000000 <= sid < 300000000 and entry.recalling_entity.stage:
            return entry.recalling_entity.stage
        return 1

    # ------------------------------------------------ helpers
    def flush(self):
        if self.display:
            self._show_values()
        casts, changes = self.casts, self.changes
        self.casts, self.changes = [], []
        return casts, changes

    def _show_values(self):
        """Puts the shown value on every buff change, and lists a worked-out buff again when its value is
        not the one the client has any more (e.g. the stacks it counts grew). Changes nothing else."""
        keep = [(b, getattr(b, "ratio_snap", None)) for have in self.buffs.values() for b in have.values()]
        listed = set()
        for c in self.changes:
            if c.entity[0] == "e":
                continue
            key = (c.entity, c.buff_id)
            b = self.buffs.get(c.entity, {}).get(c.buff_id)
            if c.count and not b and c.buff_id in BUFFS:  # used up again within the same event
                b = Buff(c.buff_id, BUFFS[c.buff_id], c.count, None,
                         c.entity[1] if c.entity[0] == "p" else min(self.members(c.entity[1])))
            if not c.count:
                self.shown.pop(key, None)
            elif self._shows(b):
                c.value = self.shown[key] = self._shown_value(c.entity, b)
                listed.add(key)
        for entity, have in self.buffs.items():
            for bid, b in have.items():
                if ((entity, bid) in listed or _num(b.row.get("ArgsType"), 1) not in WORKED_OUT
                        or not self._shows(b)):
                    continue
                v = self._shown_value(entity, b)
                if self.shown.get((entity, bid)) != v:
                    self.shown[(entity, bid)] = v
                    self.changes.append(BuffChange(entity, bid, b.stacks, b.left or 0, v))
        for b, snap in keep:
            if snap is None:
                b.__dict__.pop("ratio_snap", None)
            else:
                b.ratio_snap = snap

    def _shows(self, b: Buff) -> bool:
        """Whether we know the buff's value: an ArgsType we do not work out sends none (the client shows 0
        as before) rather than a wrong number."""
        t, at = _num(b.row.get("Type")), _num(b.row.get("ArgsType"), 1)
        if t not in SHOWN_TYPES:
            return False
        if at == 12:
            return self._args(b.row)[0] in TEAM_MORALE_PROPS
        return at == 1 or at in WORKED_OUT or (at == 4 and t == 6)

    def _shown_value(self, entity: tuple, b: Buff) -> float:
        if entity[0] == "p":
            owner = entity[1]
        else:
            owner = b.caster if self.team_of(b.caster) == entity[1] else min(self.members(entity[1]))
        return round(self._buff_value(b, owner) / 10000, 6)

    @staticmethod
    def team_of(pid: int) -> int:
        return HOST if pid < TEAM_IDS else GUEST

    def members(self, team: int) -> list[int]:
        return [p for p in self.cards if self.team_of(p) == team]

    def court(self, team: int) -> list[int]:
        return [p for p in self.on_court if self.team_of(p) == team]

    def stacks(self, entity: tuple, buff_id: int) -> int:
        b = self.buffs.get(entity, {}).get(buff_id)
        return b.stacks if b else 0

    # ------------------------------------------------ stamina
    def spend(self, pid: int, amount: float):
        """Stamina change of a player (negative amount = recovery), with the fatigue rule of the system
        skills 20019/20020: at 20 % or less all stats -20 % (buff 20019), at 5 % or less -50 % (20020)."""
        old = self.energy.get(pid, ENERGY_MAX)
        new = max(0.0, min(ENERGY_MAX, old - amount))
        if new == old:
            return
        self.energy[pid] = new
        if new < old:
            self.spent[self.team_of(pid)] = self.spent.get(self.team_of(pid), 0.0) + old - new
        else:
            self.healed[pid] = self.healed.get(pid, 0.0) + new - old
            if not self._healing:
                self._healing = True
                try:
                    ctx = Ctx("heal", pid)
                    ctx.count = new - old
                    self.fire(ctx, owners=[pid])
                finally:
                    self._healing = False
        self.changes.append(BuffChange(("e", pid), 0, new, 0))
        ratio = new / ENERGY_MAX
        me = ("p", pid)
        # system skills 20023-20025: on every stamina change the fatigue buff that no longer fits goes
        if self.stacks(me, FATIGUE_20) and (ratio <= 0.05 or ratio > 0.20):
            self.remove_buff(me, FATIGUE_20)
        if self.stacks(me, FATIGUE_50) and ratio > 0.05:
            self.remove_buff(me, FATIGUE_50)
        if not self.stacks(me, FATIGUE_IMMUNE):
            if 0.05 < ratio <= 0.20 and not self.stacks(me, FATIGUE_20):
                self.add_buff(me, FATIGUE_20, 1, pid)
            if ratio <= 0.05 and not self.stacks(me, FATIGUE_50):
                self.add_buff(me, FATIGUE_50, 1, pid)

    def gain_morale(self, team: int, amount: float):
        """Team Morale of the team changes by amount (0..MORALE_MAX). A gain also counts into morale_gained (team
        property 137 AddMorale: all Morale gained in the match, beyond the bar's cap and during an awakening too, as
        the CC-Sim's moraleGained) and runs the team's TeamGetMoraleBuff skills (5505 Bokuto School Festival: "for
        every 10 points of Morale your side gains, Power Attack +50 points").
        Read from the skill tables and texts; no capture shows the stacks yet."""
        self.morale[team] = min(MORALE_MAX, max(0.0, self.morale[team] + amount))
        if amount <= 0 or not MORALE_GAIN_EVENT:
            return
        self.morale_gained[team] += amount
        if self._gaining:  # a gain while those skills run is counted, they see it at the next gain
            return
        self._gaining = True
        try:
            self.fire(Ctx("moralegain"), owners=[p for p in self.cards if self.team_of(p) == team])
        finally:
            self._gaining = False

    def _recover(self):
        """Rally end: the fatigue buffs that no longer fit are taken off (system skills 20016-20018).
        Stamina itself only comes back through skills (stamina buffs, see add_buff): in the captures
        the user's players got about 8 back per rally from their skills, the stage team nothing."""
        for pid in sorted(self.cards):
            ratio = self.energy.get(pid, ENERGY_MAX) / ENERGY_MAX
            me = ("p", pid)
            if self.stacks(me, FATIGUE_20) and (ratio <= 0.05 or ratio > 0.20):
                self.remove_buff(me, FATIGUE_20)
            if self.stacks(me, FATIGUE_50) and ratio > 0.05:
                self.remove_buff(me, FATIGUE_50)

    # ------------------------------------------------ buffs
    def add_buff(self, entity: tuple, buff_id: int, stacks: int, caster: int, level: int = 1):
        row = BUFFS.get(buff_id)
        if not row:
            return
        if self._late_on and not self.stacks(entity, buff_id):
            self._late.add((entity, buff_id))
        if (_num(row.get("Type")) == 2 and _flat(row.get("ModifyTarget")) == [STAMINA]
                and self._stamina_form(row)):
            # stamina buffs act once and stay (no RevertAddition): +/- Args / 10000
            pids = [entity[1]] if entity[0] == "p" else self.court(entity[1])
            for pid in pids:
                self.spend(pid, -self._stamina_amount(row, pid) * stacks)
            self._tag_event(entity, row, True)
            return
        if _num(row.get("MountType"), 1) == 2 and entity[0] == "p":
            entity = ("t", self.team_of(entity[1]))
        have = self.buffs.setdefault(entity, {})
        limit = _num(row.get("OverlayLimit"), 99) or 99
        left = _num(row.get("TimeValue"), 0) if _num(row.get("Time"), 0) else None
        for keeper in have.values():  # Type 13 with ModifyTarget [0, buff]: that buff lasts Args units
            if _num(keeper.row.get("Type")) == 13 and _flat(keeper.row.get("ModifyTarget")) == [0, buff_id]:
                left = max(left or 0, self._args(keeper.row)[0] // 10000)
        if (PRETICK_ANSWER and left is not None and left > 1 and self._answering
                and _num(row.get("Time"), 0) == T_NET):
            # given by the answering touch's before-skills: Garena casts them at the touch's announcement,
            # before the ball it answers crosses the net, so that crossing already counts for them
            left -= 1
        b = have.get(buff_id)
        had = b.stacks if b else 0
        own_clock = OWN_CLOCKS and left is not None and _num(row.get("OverlayType"), 2) == 1
        if b and _num(row.get("OverlayType"), 2) in (1, 3):
            b.stacks = min(limit, b.stacks + stacks)
            b.left = left
            if own_clock:  # every stack runs for itself; at the limit the oldest stacks are renewed
                b.lefts = sorted((b.lefts or []) + [left] * stacks)[-limit:]
                b.stacks = len(b.lefts)
        elif b:
            b.stacks = min(limit, max(b.stacks, stacks))
            b.left = left
        else:
            b = have[buff_id] = Buff(buff_id, row, min(limit, stacks), left, caster, level)
            if own_clock:
                b.lefts = [left] * b.stacks
        b.wide = self._wide
        tg = _flat(row.get("ModifyTarget"))
        if _num(row.get("Type")) == 2 and tg and all(t >= TA_FIRST for t in tg):
            # a TA property (300+, a per-match counter such as "stamina lost on 5102's entry"): Garena keeps
            # the value it had when given (5102 After-School: TA3 = 50 % of the stamina then, read by 51023143;
            # club boss capture: Korai's Basic Stats +998 = 27 per point x the 50 stamina he lost)
            b.fixed = None
            b.fixed = self._buff_value(b, entity[1] if entity[0] == "p" else min(self.members(entity[1])))
        if _num(row.get("ArgsType")) == 10 or (ARGS9_POWER_SNAP and _num(row.get("ArgsType")) == 9
                                                and _num(row.get("Type")) == 6):
            a = self._args(row)
            who = entity[1] if entity[0] == "p" else None
            team_ = self.team_of(who) if who is not None else entity[1]
            b.snap = (self.stacks(("p", who), a[0]) if who is not None else 0) or self.stacks(("t", team_), a[0])
        self.changes.append(BuffChange(entity, buff_id, b.stacks, b.left or 0))
        if self._fresh is not None:
            self._fresh.add((entity, buff_id))
        self._buff_changed(entity, buff_id)
        if entity[0] == "t":
            self._team_buff_changed(entity[1], buff_id)
        self._tag_event(entity, row, True)
        self._count_event("getbuff", entity, buff_id, max(b.stacks - had, 0))
        if _num(row.get("BuffType2")) == 1 and entity[0] == "p" and entity[1] in self.cards and b.stacks > had:
            key = ("getdebuff", entity[1])
            if key not in self._counting:
                self._counting.add(key)
                try:
                    self.fire(Ctx("getdebuff", entity[1]), owners=[entity[1]])
                finally:
                    self._counting.discard(key)
        btype = _num(row.get("Type"))
        if btype == 13:  # duration keeper (captures: 111851121 keeps the marker 55011131 for 99 rallies)
            tg = _flat(row.get("ModifyTarget"))
            kept = have.get(tg[1]) if len(tg) == 2 and tg[0] == 0 else None
            if kept is not None and kept.left is not None:
                kept.left = max(kept.left, self._args(row)[0] // 10000)
                self.changes.append(BuffChange(entity, kept.id, kept.stacks, kept.left))
        if btype == 21:  # morale
            team = entity[1] if entity[0] == "t" else self.team_of(entity[1])
            self.gain_morale(team, self._args(row)[0] / 10000 * stacks)
        elif btype == 5:  # cooldown change
            self._cd_change(entity, row)

    @staticmethod
    def _stamina_form(row: dict) -> bool:
        """Whether a stamina buff is one we can apply: a fixed amount without a duration (all the
        captures show), and with STAMINA_FORMS also the rows with a duration (none of them has
        RevertAddition, so the change stays: 5703's -12 / +10 per stack) and the amounts that depend on
        something (ArgsType 3 share of a property, 9 / 10 per stack of a buff)."""
        at, timed = _num(row.get("ArgsType"), 1), _num(row.get("Time"), 0) > 0
        if at == 1 and not timed:
            return True
        return STAMINA_FORMS and at in (1, 3, 9, 10) and _num(row.get("RevertAddition"), 0) <= 0

    def _stamina_amount(self, row: dict, pid: int) -> float:
        """Stamina one stack of the buff gives pid (negative = takes)."""
        args, at = self._args(row), _num(row.get("ArgsType"), 1)
        if at == 3 and len(args) >= 2:
            # share of a property; [8, -2000] = 20 % of the stamina he has now (5704 "teammates lose
            # 20 % of their current Stamina")
            base = self.energy.get(pid, ENERGY_MAX) if args[0] == STAMINA else self.attr(pid, args[0], raw=True)
            return base * args[1] / 10000
        if at in (9, 10) and len(args) >= 2:  # per stack of a buff he (or his team) has, up to args[2]
            n = self.stacks(("p", pid), args[0]) or self.stacks(("t", self.team_of(pid)), args[0])
            v = args[1] * n
            return (min(v, args[2]) if len(args) > 2 and args[2] > 0 else v) / 10000
        return args[0] / 10000

    def _tag_event(self, entity: tuple, row: dict, gained: bool):
        """A buff with a Tag was given (every time) or is gone: the holder's GetBuffTag / LoseBuffTag
        skills of that tag are checked (54013111 "each time he recovers Stamina" = tag 3; resonance
        55055211 = tag 0, the team's morale skill)."""
        tag = _tag(row)
        if tag is None or not BUFF_TAG_EVENT or not self.cards:
            return
        event = "gettag" if gained else "losetag"
        if (event, tag) in self._tags:
            return
        self._tags.add((event, tag))
        try:
            pids = [entity[1]] if entity[0] == "p" else [p for p in self.cards if self.team_of(p) == entity[1]]
            ctx = Ctx(event)
            ctx.tag = tag
            self.fire(ctx, owners=[p for p in pids if p in self.cards])
        finally:
            self._tags.discard((event, tag))

    def _count_event(self, event: str, entity: tuple, buff_id: int, count: int):
        """A player got a buff ("getbuff": his IGetBuff skills for it) or has fewer stacks of it
        ("buffdown": BuffNumberDecrease). ctx.count = the stacks that came / went, for the effects
        that give something per stack (AddBuffByIGetBuff, AddBuffByILoseDeBuff). Read from the skill
        texts (5703 "for every stack of the debuff he gets, he loses 12 Stamina"); no capture."""
        if (not BUFF_COUNT_EVENT or entity[0] != "p" or entity[1] not in self.cards
                or (event, buff_id) in self._counting or buff_id not in WATCHED.get(event, ())):
            return
        self._counting.add((event, buff_id))
        try:
            ctx = Ctx(event)
            ctx.buff, ctx.count = buff_id, count
            self.fire(ctx, owners=[entity[1]])
        finally:
            self._counting.discard((event, buff_id))

    def _debuff_lost(self, entity: tuple, row: dict, stacks: int):
        """A player lost stacks of a debuff (BuffType2 1; removed or run out): his ILoseDeBuff skills
        are checked once per stack (skill text 5604 "each time he loses 1 stack of a debuff, he gains
        1 stack"; 5053612 limits itself by its own cooldown). No capture shows such a skill: the
        count per stack is read from the text."""
        if (not LOSE_DEBUFF_EVENT or stacks <= 0 or entity[0] != "p" or entity[1] not in self.cards
                or _num(row.get("BuffType2")) != 1 or self._losing):
            return
        self._losing = True
        try:
            for _ in range(stacks):
                self.fire(Ctx("losedebuff"), owners=[entity[1]])
        finally:
            self._losing = False

    def _buff_changed(self, entity: tuple, buff_id: int):
        """Skills with a BuffNumberChange trigger for that buff run for its holder (a team buff: for
        everyone on the team)."""
        if not BUFF_CHANGE_EVENT or buff_id in self._pbuff:
            return
        self._pbuff.add(buff_id)
        try:
            ctx = Ctx("pbuff")
            pids = [entity[1]] if entity[0] == "p" else [p for p in self.cards if self.team_of(p) == entity[1]]
            for pid in pids:
                for skill, lv in list(self.skills.get(pid, [])):
                    if any(t.get("Key") == "BuffNumberChange" and _num(t.get("Args")) == buff_id
                           for t in skill.get("Trigger") or []):
                        self._run(skill, pid, lv, ctx)
        finally:
            self._pbuff.discard(buff_id)

    def _team_buff_changed(self, team: int, buff_id: int):
        """Skills with a TeamBuffNumberChange trigger for that buff run (e.g. system skill 803: every
        change of Attack Tempo gives the team's Awareness buff 122 anew)."""
        if self._tbuff is not None or not TEAM_BUFF_EVENT:
            return
        self._tbuff = buff_id
        try:
            ctx = Ctx("tbuff")
            for pid in [p for p in self.cards if self.team_of(p) == team]:
                for skill, lv in list(self.skills.get(pid, [])):
                    if any(t.get("Key") == "TeamBuffNumberChange" and _num(t.get("Args")) == buff_id
                           for t in skill.get("Trigger") or []):
                        self._run(skill, pid, lv, ctx)
        finally:
            self._tbuff = None

    def remove_buff(self, entity: tuple, buff_id: int, stacks: int = 99):
        have = self.buffs.get(entity, {})
        b = have.get(buff_id)
        if not b and entity[0] == "p":
            entity = ("t", self.team_of(entity[1]))
            have = self.buffs.get(entity, {})
            b = have.get(buff_id)
        if not b:
            return
        lost = min(b.stacks, stacks)
        b.stacks -= stacks
        if b.stacks <= 0:
            del have[buff_id]
            self.changes.append(BuffChange(entity, buff_id, 0, 0))
        else:
            self.changes.append(BuffChange(entity, buff_id, b.stacks, b.left or 0))
        if entity[0] == "t":
            self._team_buff_changed(entity[1], buff_id)
        if b.stacks <= 0:
            self._tag_event(entity, b.row, False)
        self._debuff_lost(entity, b.row, lost)
        self._count_event("buffdown", entity, buff_id, lost)

    def tick(self, unit: int, team: int | None = None, pids=None, spare=None, buffs=True, cds=True):
        """One unit of time passes: buffs and cooldowns counted in it run down. spare = (entity, buff)
        pairs that were given just now and keep their full time."""
        gone, debuffs, down = [], [], []
        for entity, have in (self.buffs.items() if buffs else ()):
            if pids is not None and (entity[0] != "p" or entity[1] not in pids):
                continue
            if team is not None and (entity[1] if entity[0] == "t" else self.team_of(entity[1])) != team:
                continue
            for bid in list(have):
                b = have[bid]
                if b.left is None or _num(b.row.get("Time")) != unit:
                    continue
                if spare and (entity, bid) in spare:
                    continue
                if b.lefts:
                    b.lefts = [x - 1 for x in b.lefts if x > 1]
                    if b.lefts:
                        if len(b.lefts) != b.stacks:
                            debuffs.append((entity, b.row, b.stacks - len(b.lefts)))
                            down.append((entity, bid, b.stacks - len(b.lefts)))
                            b.stacks = len(b.lefts)
                            self.changes.append(BuffChange(entity, bid, b.stacks, max(b.lefts)))
                        b.left = max(b.lefts)
                        continue
                    b.left = 1
                b.left -= 1
                if b.left <= 0:
                    del have[bid]
                    self.changes.append(BuffChange(entity, bid, 0, 0))
                    debuffs.append((entity, b.row, b.stacks))
                    down.append((entity, bid, b.stacks))
                    if _tag(b.row) is not None:
                        gone.append((entity, b.row))
        for entity, row in gone:
            self._tag_event(entity, row, False)
        for entity, row, n in debuffs:
            self._debuff_lost(entity, row, n)
        for entity, bid, n in down:
            self._count_event("buffdown", entity, bid, n)
        for (pid, sid), c in (list(self.cd.items()) if cds else ()):
            if c[0] != unit:
                continue
            if pids is not None and pid not in pids:
                continue
            if team is not None and self.team_of(pid) != team:
                continue
            if self.cd.get((pid, sid)) is not c:  # ended meanwhile by a skill that ran in this loop
                continue
            if BENCH_CD_FREEZE and self.on_court and pid not in self.on_court:
                continue
            c[1] -= 1
            if c[1] <= 0:
                del self.cd[(pid, sid)]
                self._cd_done(pid, sid)

    def _cd_done(self, pid: int, sid: int):
        """A skill is ready again: skills with a TagTypeSkillCDComplete trigger (TimePoint 11) of that
        player run, e.g. 51045211 "+10 % stats for everyone on court when the Block Ultimate is ready"."""
        tag = _stag(SKILLS.get(sid, {}))
        if tag < 0 or self._cd_tag is not None:
            return
        self._cd_tag = tag
        try:
            ctx = Ctx("cd", pid)
            # for everyone on the team: in the captures 51045211 of card 5104 also comes when a
            # teammate's Block Ultimate is ready again
            for mate in [p for p in self.cards if self.team_of(p) == self.team_of(pid)]:
                for skill, lv in list(self.skills.get(mate, [])):
                    if any(t.get("Key") == "TagTypeSkillCDComplete" for t in skill.get("Trigger") or []):
                        self._run(skill, mate, lv, ctx)
        finally:
            self._cd_tag = None

    def _cd_skills(self, pid: int, row) -> list[int] | None:
        """Skill ids of pid a cooldown buff (Type 5) acts on. ModifyTarget = [mode, selector, ...]:
        selector 2 = the listed skills, 5 and 7 = player Ultimates with a listed tag, the passive set / serve
        ones too (see TAG_CD_PASSIVE_ULTS), 6 = every Ultimate (see SEL6_ALL; was read as Block Ultimates
        only), 3 = every skill. None = a selector we cannot read."""
        tg = _flat(row.get("ModifyTarget"))
        sel, rest = (tg[1] if len(tg) > 1 else 2), tg[2:]
        own = [sk for sk, _ in self.skills.get(pid, [])]
        if sel == 2:
            return list(rest)
        if sel == 3:
            return [sk["ID"] for sk in own]
        if sel == 6 and SEL6_ALL:
            # every Ultimate of the player: skill texts 5505203 "the Ultimate cooldowns for players on
            # both sides decrease", 6002303 "reduces your players' Ultimate maximum cooldown"; Garena's
            # cooldowns (record_cd_info_skills) under 5702's [1, 6] -4 shortened Hoshiumi's spike and dig
            # Ultimates by 4 too (251 + 124 casts), not only Block Ultimates. It also shortens the holder's
            # other player skills (PlayerSkillCDType 1), e.g. Korai's serve 57012111 6 -> 2: fired every rally
            # in the captures; reported cooldowns of such skills 11914 -> 12057 equal, calibrate base value
            # 4126 -> 4182 and multiplier 5543 -> 5604 within 2 %. Internal helper skills (no PlayerSkillCDType)
            # keep theirs (taking every skill with a cooldown was worse)
            return [sk["ID"] for sk in own if _num(sk.get("Type")) & DRIVING
                    or (SEL6_PASSIVES and _num(sk.get("PlayerSkillCDType")) == 1)]
        if sel in (5, 6, 7):
            if sel == 7 and not TAG_CD_PASSIVE_ULTS:
                return None
            tags = {2} if sel == 6 else set(rest)
            return [sk["ID"] for sk in own if _stag(sk) in tags and (_num(sk.get("Type")) & DRIVING
                    or (TAG_CD_PASSIVE_ULTS and sel != 6 and _num(sk.get("PlayerSkillCDType")) == 1))]
        return None

    def _cd_length(self, pid: int, skill: dict) -> int:
        """Cooldown a skill starts with: its CDValue and the cooldown-length buffs (mode 1) on the player."""
        base = max(_flat(skill.get("CDValue")) or [1])
        change = 0
        for b in self._active(pid):
            # modes 1 and 2 change the length (captures: 5702's own [2, 2, 57024111] -2 counts with the
            # [1, 6] -4 he gives: 12 - 6 is under 8, the 12 - 4 of card 5302 is not)
            if _num(b.row.get("Type")) == 5 and (_flat(b.row.get("ModifyTarget")) or [0])[0] in (1, 2):
                ids = self._cd_skills(pid, b.row)
                if ids and skill["ID"] in ids:
                    change += self._args(b.row)[0] // 10000 * b.stacks
        return max(base + change, 0)

    def _reset_waiting(self, pid: int, sid: int) -> bool:
        """A cooldown reset buff (Type 5, mode 0, -99) that the player already holds when the skill
        enters its cooldown resets it then (5502 "when he uses [DIVINE REFLEXES] ... resets its
        cooldown": the buff comes with the touch, before the cooldown starts). With RESET_CONSUME the
        buff is used up by it."""
        for b in list(self._active(pid)):
            r = b.row
            if (_num(r.get("Type")) == 5 and (_flat(r.get("ModifyTarget")) or [9])[0] == 0
                    and self._args(r)[0] <= -900000 and sid in (self._cd_skills(pid, r) or [])):
                if RESET_CONSUME:
                    self.remove_buff(("p", pid), b.id)
                return True
        return False

    def _cd_change(self, entity, row):
        amount = self._args(row)[0]
        tg = _flat(row.get("ModifyTarget"))
        starts = CD_ADD_STARTS_READY and amount > 0 and len(tg) > 1 and tg[0] == 0 and tg[1] == 5
        pids = [entity[1]] if entity[0] == "p" else self.members(entity[1])
        for pid in pids:
            for sid in self._cd_skills(pid, row) or []:
                c = self.cd.get((pid, sid))
                if not c:
                    unit = _num(SKILLS.get(sid, {}).get("CDType"), 0)
                    if starts and unit > 0:
                        self.cd[(pid, sid)] = [unit, amount // 10000]
                    continue
                if amount <= -900000:
                    self.cd.pop((pid, sid), None)
                    self._cd_done(pid, sid)
                else:
                    c[1] += amount // 10000
                    if c[1] <= 0:
                        self.cd.pop((pid, sid), None)
                        self._cd_done(pid, sid)

    @staticmethod
    def _args(row) -> list[int]:
        return _flat(row.get("Args")) or [0]

    def _buff_value(self, b: Buff, owner: int) -> float:
        """Magnitude (x10000 units) of one stack of b, by ArgsType."""
        args = self._args(b.row)
        at = _num(b.row.get("ArgsType"), 1)
        if b.fixed is not None:
            return b.fixed
        if at == 3 and len(args) >= 2:  # ratio of the owner's own property, capped at args[2]
            # stamina (8) is the current stamina; a TA property (300+) is made of buffs, so it is read with
            # them (5302 [315, 10000]: +1600 flat = TA15; 235102145 [304, 33, 3000]: 0.33 % per point, max 30 %)
            if args[0] == STAMINA:
                base = self.energy.get(owner, ENERGY_MAX)
            elif SELF_RATIO and args[0] < TA_FIRST and args[0] in _flat(b.row.get("ModifyTarget")):
                # a ratio of the same property ("Awareness is doubled", 5503's 55033111 [9, 10000]) is taken
                # of the current value with the other buffs, without itself: Garena's property_data takes it
                # off (0.764) and gives it again (1.528) at every touch of the owner
                if b.id in self._ratio_busy:
                    return 0.0
                now = len(self.history)
                snap = getattr(b, "ratio_snap", None)
                if RATIO_PER_TOUCH and snap is not None and snap[0] == now:
                    base = snap[1]
                else:
                    self._ratio_busy.add(b.id)
                    try:
                        base = self.attr(owner, args[0])
                    finally:
                        self._ratio_busy.discard(b.id)
                    b.ratio_snap = (now, base)
            else:
                base = self.attr(owner, args[0], raw=args[0] < TA_FIRST)
            v = base * 10000 * args[1] / 10000
            return min(v, args[2]) if len(args) > 2 and args[2] > 0 else v
        if at == 9 and len(args) >= 2:  # per stack of a buff the owner has right now, up to args[2]
            # (57013152: Awareness and Reflex +20 % per [Well-Rounded], at most 300 %)
            n = self.stacks(("p", owner), args[0]) or self.stacks(("t", self.team_of(owner)), args[0])
            if ARGS9_POWER_SNAP and b.snap is not None and _num(b.row.get("Type")) == 6:
                # a power buff counts the stacks it was given with (2513's 25135222 "+4 % per [Receive the
                # Next]" is given just before the same skill uses up 2 of them: Garena's dig counts them)
                n = b.snap
            v = args[1] * n
            return min(v, args[2]) if len(args) > 2 and args[2] > 0 else v
        if at == 10 and len(args) >= 2:  # per stack of another buff, counted when this buff was given
            # (57023123: 5.5 % per [Role Swap], which the same skill consumes right after; 122 is given
            # again whenever Attack Tempo changes), up to args[2]
            n = b.snap if b.snap is not None and SNAPSHOT else (
                self.stacks(("p", owner), args[0]) or self.stacks(("t", self.team_of(owner)), args[0]))
            v = args[1] * n
            return min(v, args[2]) if len(args) > 2 and args[2] > 0 else v
        if at == 15 and len(args) >= 4:
            # share of the other players' property in one row of the owner's court, capped: args[0] 1 = front
            # row, 2 = back row (5302 Fireworks: "Spirit increases by 50 % of each other player's Spirit in the
            # same row, up to 100 %" = [1 / 2, 13, 5000, 10000]; club boss capture: his block crit damage +1.0)
            if self._copying:
                return 0.0
            team = self.team_of(owner)
            front = self.front.get(team, set())
            row = [p for p in self.court(team) if p != owner and ((p in front) == (args[0] == 1))]
            self._copying = True
            try:
                v = sum(self.attr(p, args[1]) for p in row) * 10000 * args[2] / 10000
            finally:
                self._copying = False
            return min(v, args[3]) if args[3] > 0 else v
        if at == 4 and len(args) == 2 and ARGS4 and _num(b.row.get("Type")) == 6:
            # power multiplier [n, value]: n times value. Club boss captures: the boss blockers' 15063111 [4, 50]
            # and 15073111 [4, 100] together make Garena's block multiplier 0.06 higher than without them, at
            # every one of the boss's blocks (it fell through to args[0] = 4, i.e. +0.0004)
            return args[0] * args[1]
        if at == 18 and len(args) >= 4 and ARGS16:
            # the owner's property args[0] above args[1], times args[2] / 10000, capped at args[3]: 5502's
            # 55025421 [9, 10000, 10000, 8000] = his attack crit rate over 100 % as defence crit rate, up to
            # +80 % (Garena's property_data: crit rate 1.28 -> +0.28, 1.525 -> +0.525)
            if self._copying:
                return 0.0
            self._copying = True
            try:
                v = self.attr(owner, args[0]) * (10000 if args[0] >= 7 else 1)
            finally:
                self._copying = False
            v = max(v - args[1], 0) * args[2] / 10000
            return min(v, args[3]) if args[3] > 0 else v
        if at == 16 and len(args) >= 3 and ARGS16:
            # table by the stacks of another buff on the owner: [buff, stacks1, value1, stacks2, value2, ...],
            # the value of the highest listed stack count reached (5501's 55013132: [55013131, 1, 4000, 2, 7000,
            # 3, 9000, 4, 10000] = +40 % ... +100 % attack crit rate). It fell through to args[0], the buff id:
            # 5502's crit rate became 5502, so his "crit rate over 100 %" skills (55021121) always ran
            # the counted buff may sit on the holder, on the one who gave this buff or on the team
            n = max(self.stacks(("p", owner), args[0]), self.stacks(("p", b.caster), args[0]),
                    self.stacks(("t", self.team_of(owner)), args[0]))
            best = 0
            for i in range(1, len(args) - 1, 2):
                if n >= args[i]:
                    best = args[i + 1]
            return best
        if at == 12 and len(args) >= 3 and args[0] in TEAM_MORALE_PROPS:
            # team property args[0] times args[1] / 10000, capped at args[2] (captures: 26062201 [7, 10000, ..]
            # showed 82 at 82 Morale; it fell through to args[0], so e.g. Morale 120 x 0.33 % counted as 0.07 %)
            team = self.team_of(owner)
            v = (self.morale[team] if args[0] == 7 else self.morale_gained[team]) * args[1]
            return min(v, args[2]) if args[2] > 0 else v
        if at == 13 and len(args) >= 3:  # share of the caster's current property, capped
            # Garena uses the caster's buffed value (captures: Oikawa SF 55015426 gave teammates the
            # full +1.0 Strength cap); buffs that copy stats are left out of it to avoid loops
            if self._copying:
                return 0.0
            self._copying = True
            try:
                prop = self.energy.get(b.caster, ENERGY_MAX) if args[0] == STAMINA else self.attr(b.caster, args[0])
                v = prop * 10000 * args[2] / 10000
            finally:
                self._copying = False
            return min(v, args[3]) if len(args) > 3 and args[3] > 0 else v
        return args[0]

    def _active(self, pid: int):
        """Buffs that act on player pid (own and team buffs)."""
        yield from self.buffs.get(("p", pid), {}).values()
        yield from self.buffs.get(("t", self.team_of(pid)), {}).values()

    # ------------------------------------------------ numbers used by the engine
    def attr(self, pid: int, prop: int, raw: bool = False) -> float:
        """Current property: base stat with Type 2 buffs (flat + percent)."""
        base = self.stats.get(pid, {}).get(prop, 0.0)
        flat = pct = 0.0
        if not raw:
            for b in self._active(pid):
                if _num(b.row.get("Type")) != 2:
                    continue
                if self._late and (("p", pid), b.id) in self._late:
                    continue
                targets = _flat(b.row.get("ModifyTarget"))
                hit = prop in targets or (prop < 7 and 200 + prop in targets)
                if not hit:
                    continue
                v = self._buff_value(b, pid) * b.stacks
                if _num(b.row.get("ModifyType"), 1) == 2 or 200 + prop in targets:
                    pct += v / 10000
                else:
                    flat += v / 10000
        return max(0.0, base * (1 + pct) + flat)

    def set_dump(self, skill_id: int) -> bool:
        """A setter dump that is played with the Set stat: SkillBehaviour 103000 plus a Type 6 buff of its
        own on the Set stat (11094111 "with 250% of his Set stat as power"; captures: Garena's power_des
        shows the Set stat). The plain dumps (10300, 10301) keep the attack stat."""
        effects = SKILLS.get(skill_id, {}).get("SkillEffect") or []
        if not any(e.get("Key") == "SkillBehaviour" and _num(e.get("V1")) == 103000 for e in effects):
            return False
        rows = (BUFFS.get(_num(e.get("V1"))) for e in effects if str(e.get("Key")).startswith("AddBuff"))
        return any(r and _num(r.get("Type")) == 6 and _flat(r.get("ModifyTarget")) == [2] for r in rows)

    def power_mult(self, pid: int, prop: int) -> float:
        """Action power multiplier ((倍率) in power_des) from Type 6 buffs on that stat."""
        m = 1.0
        for b in self._active(pid):
            if _num(b.row.get("Type")) == 6 and prop in _flat(b.row.get("ModifyTarget")):
                m += self._buff_value(b, pid) * b.stacks / 10000
        return max(m, 0.1)

    def force_crit(self, pid: int, formula: int) -> bool:
        return any(_num(b.row.get("Type")) == 19 and formula in _flat(b.row.get("ModifyTarget"))
                   for b in self._active(pid))

    def override_result(self, pid: int, formula: int, result: int) -> int:
        for b in self._active(pid):
            if _num(b.row.get("Type")) == 3 and formula in _flat(b.row.get("ModifyTarget")):
                pairs = self._args(b.row)
                for i in range(0, len(pairs) - 1, 2):
                    if pairs[i] == result:
                        return pairs[i + 1]
        return result

    # ------------------------------------------------ conditions
    def _last(self, team: int, link: int | None = None, formula: int | None = None):
        for h in reversed(self.history):
            if h[0] == team and (link is None or h[1] == link) and (formula is None or h[2] == formula):
                return h
        return None

    def _tags_used(self, ctx: Ctx) -> set[int]:
        """Tags of the skill a touch is played with (_stag), plus the extra tag of EXTRA_TAGS."""
        tags = {_stag(SKILLS.get(ctx.skill_id, {}))}
        extra = EXTRA_TAGS.get(ctx.skill_id)
        if extra and ctx.actor is not None:
            team = self.team_of(ctx.actor)
            if {0: 1, 3: 1, 1: 0, 2: 0}.get(self.genre[team], -1) == extra[0]:
                tags.add(extra[1])
        return tags

    def _value(self, key: str, arg: int, owner: int, ctx: Ctx):
        team = self.team_of(owner)
        me = ctx.actor == owner
        if key == "SelfCatchResult":  # result of the receive / save the owner is making right now
            return ctx.result if me and ctx.event == "after" and ctx.formula in CATCH else -1
        if key == "GetPropertyFactor":
            # how far the power of the owner's touch is above the stat it uses (arg), x10000: skill text 2510
            # "when the receive's power exceeds 170 % of Receive stat" = GE 7000, 5601 "200 %" = GE 10000
            if ctx.event != "crit" or not me:
                return -1
            return (self.power_mult(owner, arg if arg > 0 else 0) - 1) * 10000
        if key == "BaseBonusSize":
            # 5301 "if ATK Technique is not lower than DEF Technique at match start": the [Attack] state, else
            # [Defense]. Captures: 0 / 0 gave the Attack buffs 53013111, 0 / 15 % the Defense buffs 53013211
            return self.attr(owner, 11, raw=True) >= self.attr(owner, 14, raw=True)
        if key == "UseEffectTypeSkill":
            # 1 (the lent marker sits on the spiker): my touch; 2 ("when your players trigger a result-modifying
            # skill"): any touch of my team
            mine = me if arg == 1 else ctx.actor is not None and self.team_of(ctx.actor) == team
            return mine and ctx.event in ("touch", "after", "crit") and arg in self._effect_types(ctx.skill_id)
        if key == "SelfDuty":
            return self.jobs.get(owner, 0)
        if key == "IsStarter":  # in the first seven places of the line-up the match began with
            return owner % TEAM_IDS < 7
        if key == "GameInnings":  # the set of the match; the server plays one
            return 1
        if key == "GetPlayerTag":  # arg = the tag (from Value)
            return arg in self.ptags.get(owner, ())
        if key == "TouchBallManPlayerTag":
            # "the setter is a Quick Attack-type player" (1110): the toucher before this one of our team
            past = self.history
            if ctx.event == "after" and past and past[-1][4] == ctx.actor:
                past = past[:-1]  # the touch being played is already in the history
            h = next((h for h in reversed(past) if h[0] == team), None)
            return bool(h) and arg in self.ptags.get(h[4], ())
        if key == "LastTouchBallManPlayerTag":  # the opponent who touched last
            h = self._last(1 - team)
            return bool(h) and arg in self.ptags.get(h[4], ())
        if key == "OurBackPlayerTagNumber":
            front = self.front.get(team, set())
            return sum(1 for p in self.court(team) if p not in front and arg in self.ptags.get(p, ()))
        if key == "OtherFrontPlayerTagNumber":
            return sum(1 for p in self.front.get(1 - team, ()) if arg in self.ptags.get(p, ()))
        if key == "LastTouchBallManHaveBuffType1":  # arg 1 = the opponent's toucher, Value 1 = a debuff
            h = self._last(1 - team)
            return int(bool(h) and any(_num(b.row.get("BuffType2")) == 1 for b in self._active(h[4])))
        if key == "LastTouchBallManHaveDebuff":
            h = self._last(1 - team)
            return bool(h) and any(_num(b.row.get("BuffType2")) == 1 for b in self._active(h[4]))
        if key == "OtherLastTouchBallManBuffNumber":
            h = self._last(1 - team)
            return self.stacks(("p", h[4]), arg) if h else 0
        if key == "OtherLastTouchBallManProperty":  # 8: his stamina in per cent (5103 "below 30 %")
            h = self._last(1 - team)
            if not h:
                return ENERGY_MAX
            if arg == STAMINA:
                return self.energy.get(h[4], ENERGY_MAX) / ENERGY_MAX * 100
            return self.attr(h[4], arg)
        if key == "OtherLastTouchBallFormulaResult":
            h = self._last(1 - team)
            return h[3] if h else -1
        if key == "LastTouchBallManAttackBehaviour":  # the opponent attacks with this touch (serve or spike)
            return (ctx.event in ("after", "crit") and ctx.actor is not None and self.team_of(ctx.actor) != team
                    and ctx.formula in (1, 5))
        if key == "BallPossession":  # arg 1: the other side is playing the ball
            return ctx.actor is not None and self.team_of(ctx.actor) == (1 - team if arg == 1 else team)
        if key == "LastSkillBehaviour":  # SkillBehaviour of the skill the opponent touched with (100200 jump serve)
            h = self._last(1 - team)
            sk = SKILLS.get(self.last_skill.get(h[4], 0), {}) if h else {}
            return next((_num(e.get("V1")) for e in sk.get("SkillEffect") or [] if e.get("Key") == "SkillBehaviour"), 0)
        if key == "AnohterSkillTagType":  # (sic) this skill is of another kind than the owner's skill before
            tag = _stag(SKILLS.get(ctx.skill_id, {}))
            return (me and ctx.event in ("touch", "after", "crit") and tag >= 0 and ctx.skill_id >= 100000
                    and self.last_tag.get(owner) != tag)
        if key == "GetTagTypeSkillCD":  # what is left of the cooldown of the owner's skill of that tag
            return max((c[1] for (p, sid), c in self.cd.items() if p == owner and _stag(SKILLS.get(sid, {})) == arg),
                       default=0)
        if key == "GetMySkillTagMaxCD":
            mine = [sk for sk, _ in self.skills.get(owner, []) if _stag(sk) == arg and _num(sk.get("Type")) & DRIVING]
            return max(self._cd_length(owner, sk) for sk in mine) if mine else -1
        if key == "EnterSchoolPlayerNumber":
            return sum(1 for p in self.court(team) if self.schools.get(p) == arg)
        if key == "IsParticipateBlock":  # that card stands at the net: the front row joins every block
            return any(self.cards[p].conf_id == arg for p in self.front.get(team, ()))
        if key == "OtherTeamBuffNumber":
            return self.stacks(("t", 1 - team), arg) + sum(self.stacks(("p", p), arg) for p in self.members(1 - team))
        if key == "GetBuffDurationByTag":  # touches the team's morale awakening (buff tag 0) still has
            return self.morale_active[team]
        if key == "IGetBuffType":  # the owner got a debuff (skill texts 5503, bond 1192)
            return ctx.event == "getdebuff" and ctx.actor == owner
        if key == "OneFPSEnergyHeal":  # one recovery of this much stamina
            return ctx.count * 10000 if ctx.event == "heal" and ctx.actor == owner else 0
        if key == "SkillUniqueEnterCD":
            return ctx.event == "entercd" and ctx.actor == owner and _num(SKILLS.get(self._entered or 0, {}).get(
                "SkillUniqueType")) == 1
        if key == "RoundStart":
            return ctx.event == "start"
        if key == "RoundEnd":
            return ctx.event == "end"
        if key == "TeamGetMoraleBuff" and MORALE_GAIN_EVENT:  # Args 1: our team gained Morale (gain_morale)
            return ctx.event == "moralegain"
        if key == "GetOwnTeamProperty" and arg == ADD_MORALE and MORALE_GAIN_EVENT:
            # Morale gained in the match, x10000 like the other properties (5206 "GE 200000" with "for every 20")
            return self.morale_gained[team] * 10000
        if key == "Score":
            # Args 1: the other side scored (skill texts of all 16 such triggers: "when your side loses a point",
            # "when your side concedes"; club boss capture: 5102's 51025431 / 51025451 never came, the boss
            # never scored)
            return ctx.event == "end" and ctx.scorer == (1 - team if arg == 1 else team)
        if key == "TeamBeat":
            # "when your Lineup Specialty counters the opponent's" (skill texts); in the captures bond
            # 1213 ran only in the one match where the home specialty countered
            return self.counter[team]
        if key == "ParticipateMultipleBlock":  # our blocks: the front row joins every block
            return (ctx.formula == 6 and ctx.actor is not None and self.team_of(ctx.actor) == team
                    and (owner == ctx.actor or owner in self.front.get(team, ())))
        if key == "FormulaType":  # the touch being played is of that kind
            return ctx.event in ("touch", "after", "crit") and ctx.formula == arg
        if key == "SomeoneTouchBall":
            return ctx.event in ("touch", "after", "crit") and ctx.actor is not None
        if key == "OtherHaveDebuff":
            return any(_num(b.row.get("BuffType2")) == 1 for p in self.court(1 - team) for b in self._active(p))
        if key == "OtherFormulaResult":
            h = self._last(1 - team, formula=arg)
            return h[3] if h else -1
        if key == "OwnFormulaResultAfterPower":
            h = self._last(team, formula=arg)
            return h[3] if h else -1
        if key == "OwnFormulaResultByLink":
            h = self._last(team, link=arg)
            return h[3] if h else -1
        if key == "OurTeamHavePlayer":
            return any(self.cards[p].conf_id % 10000 == arg % 10000 for p in self.court(team))
        if key == "InAttackArea":  # the owner stands in the front row
            return owner in self.front.get(team, ())
        if key in ("OurFrontPlayerTagNumber", "GetSkillTagNumber"):
            # how many of our front-row players / players on court have a skill of that tag
            pool = self.front.get(team, ()) if key == "OurFrontPlayerTagNumber" else self.court(team)
            return sum(1 for p in pool if self._tagged(p, arg, False))
        if key == "TeamScore" and arg == 1 and ctx is not None:
            # own points minus the opponents': "L" / "G" without a value = behind / ahead
            return self.points[team] - self.points[1 - team]
        if key == "SkillEnterCD":  # see _entered_cd
            return ctx.event == "entercd" and arg == self._entered
        if key == "TeamParticipateMultipleBlock":  # our team blocks with more than one player: the
            # engine's blocks always have the front row jumping along (and so do nearly all captured ones)
            return (ctx.event in ("touch", "after", "crit") and ctx.formula == 6 and ctx.actor is not None
                    and self.team_of(ctx.actor) == team)
        if key == "TeamSpecific":  # Lineup Specialty of our team (arg 1: of the opponents)
            if GROUP_HOME and SPEC_HOME:
                return self.genre[GUEST if arg == 1 else HOST]
            return self.genre[1 - team if arg == 1 else team]
        if key == "TeamSpecificGroup":
            # skill text of 5701's ultimate: "when your Lineup Specialty is Power ATK or Receive" is
            # group 1 (57015111), "Block or Quick ATK" group 0
            # Garena reads it with the user's (home) team's specialty for both sides: Korai on the other side
            # cast the group that matched the home team's specialty in all 30 captured matches where his own
            # did not (and both agreed in the rest)
            return {0: 1, 3: 1, 1: 0, 2: 0}.get(self.genre[HOST if GROUP_HOME else team], -1)
        if key == "BallOverNet":
            return ctx.event == "over"
        if key == "ComeOnPlayer":
            # "while he is on the court": stands on it right now. Tests in the game and captures: after
            # a sub-out 5102's heal 51023151 stopped (02.11.), 5802's [Scoring Ace] parts stopped
            # (capture lev2211), 5104 got no new stacks (capture 19.11.), and the NIF parts of 5203 /
            # 5401 ("while he is not on the court") ran again. What looked like "keeps working after
            # a sub-out" (5103 R2, 6001 R4) are buffs that last a set. One report says otherwise
            # (5103 R4, 23.11., not tested): the old reading stays behind COME_ON_NOW = False.
            if COME_ON_NOW:
                return owner in self.on_court
            return owner in self.on_court or (owner in self.ever_on_court and owner not in self.behind_libero)
        if key == "ReplaceByL":
            return owner in self.behind_libero
        if key == "PlayerPosition":
            if not POSITION_ARGS:  # old reading: 7 = on court, 8 = on the bench
                return owner in self.on_court if arg == 7 else (owner not in self.on_court if arg == 8 else False)
            # skill texts: 7 = in the front row (1109's dump), 8 = in the back row (5302 "players in the
            # same row", 1335), no number = on the bench (5901 "while he is on the bench"); 3 (two
            # system rows) is taken as off the court like ToPosition 3
            if arg in (7, 8):
                front = self.front.get(team)
                if not front:  # rows unknown: on the court counts as front row
                    return owner in self.on_court and arg == 7
                return owner in self.on_court and (owner in front) == (arg == 7)
            return owner not in self.on_court
        if key == "ToPosition":
            # checked at the rally start. Skill texts: 4 = comes onto the court (1104 "when he enters
            # the court"), 3 = leaves it (1109, 5802: his buff is taken away), 1 / 2 = comes into the
            # front / back row (1707 "while he is in the front row ... in the back row")
            if ctx.event != "start":
                return False
            on, was = owner in self.on_court, owner in self.was_on_court
            if not POSITION_ARGS or arg not in (1, 2, 3):
                return on and not was
            if arg == 3:
                return was and not on and owner not in self.behind_libero
            front, before = self.front.get(team), self.was_front.get(team)
            if not on or not front:
                return False
            now_front = owner in front
            was_there = was and before is not None and (owner in before) == now_front
            return now_front == (arg == 1) and not was_there
        if key == "GetSkillCD":
            c = self.cd.get((owner, arg))
            return c[1] if c else 0
        if key == "GetSelfFormulaType":
            # 0 for everyone who is not touching: "NE" without a value means "I am the one touching"
            # (it was -1, which made that true for all the others: Attack Tempo ran up six times as fast)
            return ctx.formula if me and ctx.event in ("touch", "after", "crit") else 0
        if key in ("SelfFormulaIsCatch",):
            return me and ctx.formula in CATCH
        if key in ("SelfTouchBallMan", "MyTouchBallSkillTagType", "OwnPlayerTouchBallSkillTagType"):
            if ctx.event not in ("touch", "after", "crit") or ctx.actor is None:
                return False
            used = self._tags_used(ctx)  # tags of the skill the touch is played with
            if key == "OwnPlayerTouchBallSkillTagType":  # one of our players touches with a skill of that tag
                return self.team_of(ctx.actor) == team and (arg in used if SKILL_TAG_ZERO else True)
            if key == "SelfTouchBallMan":
                return me
            return me and (arg in used if SKILL_TAG_ZERO else (not arg or arg in used))
        if key == "TouchBallTeam":
            return ctx.actor is not None and self.team_of(ctx.actor) == team
        if key == "BuffNumber":
            return self.stacks(("p", owner), arg)
        if key == "TeamBuffNumber":
            return self.stacks(("t", team), arg) + sum(self.stacks(("p", p), arg) for p in self.members(team))
        # "step" arg of the two below = link + 1: 3 the receive, 4 the set, 5 the spike (table texts: 5504 "when
        # the opponent's receive result is not BAD" = step 3, 5005 "spike is PERFECT" = step 5; system rows
        # 203-222 pair step 3 / 4 / 5 with Link 2 / 3 / 4; captures: setter dumps follow a receive above 2)
        if key == "OwnFRWithStep":
            h = self._last(team, link=arg - 1)
            return h[3] if h else -1
        if key == "OtherFRWithStep":
            h = self._last(1 - team, link=arg - 1)
            return h[3] if h else -1
        if key == "OwnFormulaResult":
            h = self._last(team, formula=arg)
            return h[3] if h else -1
        if key == "LastFormula":
            h = self.history[-2] if ctx.event == "after" and len(self.history) > 1 else (
                self.history[-1] if self.history else None)
            if ctx.event == "end" and LAST_SCORING_TOUCH:
                # at the end of a rally: the touch that won the point, not the other side's failed answer to
                # it (club boss capture: 6113017 "+12 stamina when he scores with a spike" came after each
                # of Korai's scoring spikes although the boss's failed dig was the last touch)
                # (and the boss's block without touch before it): the scoring team's last touch
                h = next((x for x in reversed(self.history) if x[0] == ctx.scorer), None)
            return h[2] if h else 0
        if key == "Link":
            return ctx.link == arg
        if (key == "IsCurrentFormulaCrit" and CRIT_OWN_SIDE and ctx.actor is not None
                and self.team_of(ctx.actor) != team):
            return False
        if key in ("IsFormulaCrit", "IsCurrentFormulaCrit") and ctx.event == "crit":
            return ctx.crit
        if key in ("IsFormulaCrit", "IsCurrentFormulaCrit"):
            return ctx.event == "after" and ctx.crit
        if key == "TouchBallSkillUnique":
            # the touch is played with a skill of the character, not with a plain action (captures of
            # 57018131: it comes with 57012121 serve, 57012211 receive and 57014111 ultimate, never with
            # 10020 / 10301 / 10601)
            return ctx.skill_id >= 100000
        if key == "GetProperty":
            return self.attr(owner, arg) * (10000 if arg >= 7 else 1)
        if key == "GetPreCrit" and PRE_CRIT:
            # the owner's crit rate before the roll, in GetProperty's units (251601121 "> 2000" with its
            # buff "crit damage + crit rate over 20 %"; Args 98 is no property)
            return self.attr(owner, 9) * 10000
        if key == "SkillResonanceNumber":
            return self.cards[owner].skill_resonance_unlock_level
        if key == "OwnPlayerPosition":
            return int(any(self.cards[p].conf_id == arg for p in self.court(team))) * 0xFFFF
        if key == "OwnLastTouchBallManIsSelf":
            h = self._last(team)
            return bool(h and h[4] == owner)
        if key == "SelfIsLastTouchBallMan":
            return bool(self.history and self.history[-1][4] == owner)
        if key == "IAttackType":
            if not me or ctx.formula != 5:
                return 0
            sub = SKILLS.get(ctx.skill_id, {}).get("SkillSubtype")
            # 1 = power attack, 2 = quick attack: in the captures 6100123 ("IAttackType 1", +20 % Power
            # Attack) only went to players spiking a NormalSpike, never to FastSpike ones
            if sub in ("FastSpike", "NormalSpike"):  # the attack he actually plays decides
                return 2 if sub == "FastSpike" else 1
            s = self.stats.get(owner, {})
            return 2 if s.get(0, 0) > s.get(1, 0) else 1
        if key == "Morale":
            return self.morale[team]
        if key == "IHaveDebuff":
            return any(_num(b.row.get("BuffType2")) == 1 for b in self._active(owner))
        if key == "DrivingCast":
            return ctx.driving
        if key == "SpikeTrigger":
            return ctx.driving and ctx.gate == "spike"
        if key == "BlockTrigger":
            return ctx.driving and ctx.gate == "block"
        if key == "CatchTrigger":
            return ctx.driving and ctx.gate == "catch"
        if key == "SelfProfile":
            return self.jobs.get(owner, 0)
        if key == "OwnNotInMoraleActive":
            return not self.morale_active[team]
        if key == "InMoraleActive":  # arg 1: the opponents' (5505 "if the opponent is also in the Awakening")
            return bool(self.morale_active[1 - team if arg == 1 else team])
        if key == "ExceptCatchS":
            return True
        if key == "RecentTouchBallMan":
            # an attack ultimate is chosen while the set is being played: "recent" is then the touch
            # before the set (captures: 111851111 "not after 5501" is cast off 5501's own set)
            hist = self.history
            if ctx.driving and hist and hist[-1][2] == 4 and len(hist) > 1:
                hist = hist[:-1]
            return self.cards[hist[-1][4]].conf_id if hist else 0
        if key == "HandServeControlResult":
            return ctx.hand or self.hand_hint
        if key in ("HaveSkillTag", "HaveUniqueSkillTag"):
            if key == "HaveSkillTag" and arg == 3 and QUICK_COUNTS_AS_RECEIVE and self._tagged(owner, 1, False):
                # "has receive skills": Garena also took players with a Quick Attack skill (tag 1) and
                # no receive skill (captures of 58011131: 78 times given to 5702 / 5802 / 5601 / 1109,
                # never in 99 touches of players with neither tag)
                return True
            return bool(self._tagged(owner, arg, key == "HaveUniqueSkillTag"))
        if key == "GetMyUniqueSkillTagCD":
            # cooldown length of my ultimate-type skill with that tag, with the cooldown buffs on me
            # (captures, card 5702: "-4" goes to teammates whose tag-2 skill has CD 12 or 10, the +15 %
            # stats to those who are then under 8)
            mine = [sk for sk, _ in self.skills.get(owner, [])
                    if _stag(sk) == arg and _num(sk.get("Type")) & DRIVING]
            if not mine:
                return -1
            return max(self._cd_length(owner, sk) for sk in mine)
        if key in ("TouchBallSkillTagType", "OwnPlayerUniqueSkillTagType"):
            if ctx.event not in ("touch", "after", "crit") or ctx.actor is None:
                return False
            sk = SKILLS.get(ctx.skill_id, {})
            if key == "OwnPlayerUniqueSkillTagType" and (self.team_of(ctx.actor) != team
                                                         or _num(sk.get("SkillUniqueType")) != 1):
                return False
            tags = self._tags_used(ctx)
            return arg in tags if SKILL_TAG_ZERO else (arg in tags if arg else max(tags) > 0)
        if key == "BattleEnergy":
            return self.energy.get(owner, ENERGY_MAX)
        if key == "BattleEnergyRatio":
            return self.energy.get(owner, ENERGY_MAX) / ENERGY_MAX * 10000
        if key == "TouchBallPlayerProfile":
            return self.jobs.get(ctx.actor, 0) if ctx.actor is not None else 0
        if key == "SelfFormulaTypeIsAttack":
            return me and ctx.formula in (1, 4, 5)
        if key == "TagTypeSkillCDComplete":  # see _cd_done
            return ctx.event == "cd" and self._cd_tag is not None and (not arg or arg == self._cd_tag)
        if key == "TouchBallSkillEnergyCostList":
            # stamina cost of the skill I touch with (x10000): "when he uses skills" asks for more than 1
            if not me or ctx.event not in ("touch", "after", "crit"):
                return 0
            cost = max(_flat(SKILLS.get(ctx.skill_id, {}).get("EnergyCostList")) or [0])
            if not cost and ctx.skill_id in OVERRIDDEN_BY:
                # a behaviour skill (Type 10) put in by OverrideSkill costs nothing itself; the skill that put it
                # in pays (club boss capture: Korai's serve 57012121, from 57012111 with cost 10000, gave
                # 57016111 "+0.5 power when he uses skills" its stack like his other skill touches)
                cost = max(max(_flat(SKILLS.get(p_, {}).get("EnergyCostList")) or [0]) for p_ in OVERRIDDEN_BY[ctx.skill_id])
            return cost
        if key == "BuffNumberChange":  # see _buff_changed: the count the buff has now
            if ctx.event != "pbuff" or arg not in self._pbuff:
                return 0
            return self.stacks(("p", owner), arg) or self.stacks(("t", team), arg)
        if key == "TeamBuffNumberChange":  # see _team_buff_changed
            return 0xFFFF if ctx.event == "tbuff" and arg == self._tbuff else 0
        if key in ("GetBuffTag", "LoseBuffTag"):  # see _tag_event; arg = the tag (from Value)
            return 0xFFFF if ctx.event == ("gettag" if key == "GetBuffTag" else "losetag") and ctx.tag == arg else 0
        if key == "ILoseDeBuff":  # see _debuff_lost
            return ctx.event == "losedebuff"
        if key in ("IGetBuff", "BuffNumberDecrease"):  # see _count_event
            return ctx.event == ("getbuff" if key == "IGetBuff" else "buffdown") and ctx.buff == arg
        if key == "PlayerSkillCDType":
            # the PlayerSkillCDType column of the skill the ball is touched with (1 = a skill with a
            # cooldown of its own; 5704 "when a teammate uses a ball-touch skill")
            return max(_num(SKILLS.get(ctx.skill_id, {}).get("PlayerSkillCDType"), 0), 0)
        if key == "TeamEnergy":  # stamina of the team's players on court, added up
            return sum(self.energy.get(p, ENERGY_MAX) for p in self.court(team))
        if key == "HaveBuffTag":  # the owner (or his team) has a buff of that tag
            if not BUFF_TAG_EVENT:
                return 0xFFFF
            return 0xFFFF if any(_tag(b.row) == arg for b in self._active(owner)) else 0
        if key == "OwnTounchBallNumber":
            # (sic) a touch of our team, attempts included (captures of 57023111 "when your players
            # touch the ball": serves, spikes and block jumps without a touch count too)
            return ctx.event in ("touch", "after", "crit") and ctx.actor is not None and self.team_of(ctx.actor) == team
        if key == "TouchBallEvaluate":
            # quality of a touch: 0 BAD, 1 normal, 2 PERFECT. Garena works a touch out when the touch
            # before it is played and sends its effects then; read that way, the [Maintain] stacks of
            # 58011121 / 58013121 (+1 not BAD, +2 PERFECT) give: receives and saves 3-4 normal, 5
            # PERFECT; sets and spikes 4 normal, 5-6 PERFECT; blocks 2 (touch) normal, 3 (stuff) PERFECT
            if ctx.event != "after" or (arg and not me):
                return -1
            f, r = ctx.formula, ctx.result
            if f == 1:
                return SERVE_EVALUATE if r >= 1 else 0
            if r < TOUCH_OK.get(f, 3):
                return 0
            return 2 if r >= TOUCH_TOP.get(f, 5) else 1
        if key == "OtherLastTouchBallManAttackType":  # 1 power / 2 quick, like IAttackType
            h = self._last(1 - team)
            if not h:
                return 0
            st = self.stats.get(h[4], {})
            return 2 if st.get(0, 0) > st.get(1, 0) else 1
        if key == "UseSecondAttack":  # the setter's dump: not played by the engine
            return False
        if key == "OtherLastTouchBallIsCrit":
            h = self._last(1 - team)
            return bool(h and h[5])
        raise KeyError(key)

    @staticmethod
    def _effect_types(skill_id: int) -> set:
        """What the touch's skill does to results (UseEffectTypeSkill): 2 = it gives a result-modifying buff
        (Type 3), 1 = one of them on blocks, i.e. the spike ignores blocks. Its Before/AfterSkills count.
        Captures: 225901121 / 59025431 came with spikes of 59014111, 112331111 and 56034111 (all block-ignoring)."""
        out, todo, seen = set(), [skill_id], set()
        while todo:
            sid = todo.pop()
            if sid in seen or sid not in SKILLS:
                continue
            seen.add(sid)
            sk = SKILLS[sid]
            todo += _flat(sk.get("BeforeSkill")) + _flat(sk.get("AfterSkill"))
            for e in sk.get("SkillEffect") or []:
                if e.get("Key") not in ("AddBuff", "AddBuffByLevel"):
                    continue
                row = BUFFS.get(_num(e.get("V1"))) or {}
                if _num(row.get("Type")) == 3:
                    out.add(2)
                    if 6 in _flat(row.get("ModifyTarget")):
                        out.add(1)
        return out

    def _tagged(self, owner: int, tag: int, unique: bool) -> list[int]:
        """Ids of the owner's skills with that SkillTagType (unique: only his ultimate-type ones; the
        captures show card 5701 counted with a tag-2 ultimate that is not marked SkillUniqueType)."""
        return [sk["ID"] for sk, _ in self.skills.get(owner, [])
                if _stag(sk) == tag and (not unique or _num(sk.get("Type")) & DRIVING)]

    @staticmethod
    def _cmp(value, cmp: str, ref: int) -> bool:
        if cmp == "IF":
            return bool(value)
        if cmp == "NIF":
            return not value
        if isinstance(value, bool):
            value = int(value)
        if cmp == "E":
            return value == ref
        if cmp == "NE":
            return value != ref
        if cmp == "G":
            return value > ref
        if cmp == "GE":
            return value >= ref
        if cmp == "L":
            return value < ref
        if cmp == "LE":
            return value <= ref
        if cmp == "AND":
            return bool(int(value) & ref) if ref else bool(value)
        if cmp == "NAND":
            return not (int(value) & ref) if ref else not value
        return False

    def _tag_base_cd(self, owner: int, tag: int) -> int:
        """Longest base cooldown (CDValue) of the owner's action skills with that tag, -1 without one."""
        mine = [max(_flat(sk.get("CDValue")) or [0]) for sk, _ in self.skills.get(owner, [])
                if _stag(sk) == tag and _num(sk.get("Type")) & DRIVING]
        return max(mine) if mine else -1

    @staticmethod
    def _unread(t: dict) -> bool:
        """A command we know whose meaning in this form we do not: GetTagTypeSkillCD "> nothing" (5103 R2 / R4).
        Garena ran it for players whose block skill had not been used yet, so it is not simply "cooling down".
        Such a skill is treated as unreadable, as before."""
        return t.get("Key") == "GetTagTypeSkillCD" and _num(t.get("Value")) <= 0

    def _passes(self, skill: dict, owner: int, ctx: Ctx) -> bool:
        for t in skill.get("Trigger") or []:
            try:
                if self._unread(t):
                    return False
                if t["Key"] in VALUE_IS_TAG:  # Value is the tag, not a number to compare with
                    v = self._value(t["Key"], max(_num(t.get("Value"), 0), 0), owner, ctx)
                    if not self._cmp(v, t.get("Cmp", "IF"), 0):
                        return False
                    continue
                v = self._value(t["Key"], _num(t.get("Args")), owner, ctx)
            except KeyError:
                return False
            if not self._cmp(v, t.get("Cmp", "IF"), _num(t.get("Value"))):
                return False
            if (TAG_CD_CUT_ONLY and t["Key"] == "GetMyUniqueSkillTagCD" and t.get("Cmp") == "L"
                    and self._tag_base_cd(owner, _num(t.get("Args"))) <= _num(t.get("Value"))):
                # "under 8 after the cut": Garena gives 5702's +15 % (57021141) only to players whose tag-2 skill
                # was over 8 before (and got the -4): 5701 (10), the 12s - never 5104 (8) or 5802 (6), who hold
                # the lent skill too (Garena 0 times, we 9 / 60)
                return False
        if skill.get("ID") in CRIT_SPIKE_ONLY:
            last = self._last(1 - self.team_of(owner))
            if not last or last[2] != 5 or not last[5]:
                return False
        return True

    # ------------------------------------------------ running skills
    def _targets(self, code: int, owner: int, ctx: Ctx, arg: int = 0) -> list[tuple]:
        """Buff targets by stateTargetDef (decoded/analysis/config_consts.txt); arg = the effect's V4
        (card id, buff id, position or attack type, depending on the target)."""
        team = self.team_of(owner)
        P_ = lambda ids: [("p", p) for p in ids]
        on = lambda t: self.court(t)
        bench = lambda t: [p for p in self.members(t) if p not in self.on_court]
        has = lambda p, bid: self.stacks(("p", p), bid) > 0
        if code == 1 and self._bond and BOND_SELF_IS_MEMBERS:
            # a bond's "self" are its members (1213 "[Winter Sports] players' Basic Stats increase by
            # 20 %": both members have 112131121 in the captures)
            return P_([p for p in self._bond if p in self.on_court])
        if code in (0, 1, NONE):
            return [("p", owner)]
        if code == 4:
            return P_([ctx.actor] if ctx.actor is not None else [])
        if code in (5, 13):  # last toucher (13: the opponents' last one)
            want = team if code == 5 else 1 - team
            last = next((h[4] for h in reversed(self.history) if h[0] == want), None)
            return P_([last] if last is not None else [])
        if code in (2, 3, 16):  # players of a position (Job) arg
            t = 1 - team if code == 3 else team
            pool = on(t) if code != 16 else self.members(t)
            return P_([p for p in pool if self.jobs.get(p) == arg])
        if code in (6, 25, 17):  # lowest Block / highest Power Attack / highest total among our court
            pool = on(team)
            if not pool:
                return []
            if code == 6:
                return P_([min(pool, key=lambda p: self.attr(p, 3))])
            if code == 25:
                return P_([max(pool, key=lambda p: self.attr(p, 1))])
            return P_([max(pool, key=lambda p: sum(self.attr(p, k) for k in range(7)))])
        if code in (7, 8):  # least stamina (7 whole team, 8 on court)
            pool = self.members(team) if code == 7 else on(team)
            return P_([min(pool, key=lambda p: self.energy.get(p, 0))]) if pool else []
        if code in (100, 107):
            return P_(on(team))
        if code == 27:  # PlayerAtkCritRateLEX: our players on court whose Awareness (attack crit rate)
            # is at most arg / 10000
            return P_([p for p in on(team) if self.attr(p, 9) <= arg / 10000])
        if code == 21:  # DiagonalPlayer: the teammate three rotation slots from the owner
            mine = self.slot.get(owner)
            if mine is None:
                return []
            return P_([p for p in on(team) if self.slot.get(p) == (mine + 3) % 6])
        if code in (18, 19):  # (own / other) on-court player that is card arg, else everyone there
            t = team if code == 18 else 1 - team
            pool = on(t)
            return P_([p for p in pool if self.cards[p].conf_id == arg] if arg else pool)
        if code == 101:
            return P_(bench(team))
        if code == 201:
            return P_(bench(1 - team))
        if code == 102:
            return P_(self.members(team))
        if code == 34:  # one other player of ours on court, at random (6001 "any other player on your side gains the
            # same number": in the captures the stacks went to Kuroo and to one teammate, a different one each time)
            pool = [p for p in on(team) if p != owner]
            return P_([random.choice(pool)]) if pool else []
        if code == 108:
            return P_([p for p in on(team) if p != owner])
        if code == 109:  # own players of attack type arg (1 power / 2 quick, see IAttackType)
            typ = lambda p: 2 if self.stats.get(p, {}).get(0, 0) > self.stats.get(p, {}).get(1, 0) else 1
            return P_([p for p in on(team) if typ(p) == arg])
        if code in (22, 29):  # players of our / their team that carry buff arg
            t = team if code == 22 else 1 - team
            return P_([p for p in self.members(t) if has(p, arg)])
        if code in (14, 31):  # players on our court with a debuff (14: one of them)
            pool = [p for p in on(team) if any(_num(b.row.get("BuffType2")) == 1 for b in self._active(p))]
            return P_(pool[:1] if code == 14 else pool)
        if code == 28:  # own players with a skill of tag arg; with T28_BENCH also those on the bench
            pool = self.members(team) if T28_BENCH else on(team)
            return P_([p for p in pool
                       if any(_stag(sk) == arg for sk, _ in self.skills.get(p, []))])
        if code == 106:
            return [("t", team)]
        if code == 200:
            return P_(on(1 - team))
        if code == 202:
            return P_(self.members(1 - team))
        if code == 206:
            return [("t", 1 - team)]
        if code in (104, 105, 204, 205):
            t = team if code in (104, 105) else 1 - team
            front = self.front.get(t)
            if not front:
                return P_(on(t))
            return P_([p for p in on(t) if (p in front) == (code in (104, 204))])
        if code == 20 and TARGETS_20_15_12_30:
            # RandomOtherTeam6: arg (default one) random players on the other court. Before, it fell through
            # to the owner: 5302's 53021211 put its "Enrage -10 % attack" on 5302 himself; Garena gave it to
            # the boss players (club boss capture hfa_series1: 13, 15, 16, 17, 19)
            pool = on(1 - team)
            n = arg if 0 < arg <= 6 else 1
            return P_(random.sample(pool, min(n, len(pool)))) if pool else []
        if code == 15 and TARGETS_20_15_12_30:  # RandomOurTeam7: one random player of ours (court and libero)
            pool = on(team)
            return P_([random.choice(pool)]) if pool else []
        if code == 12 and TARGETS_20_15_12_30:  # OwnEnterSkillTagMan: our players on court with a skill of tag arg
            return P_([p for p in on(team) if any(_stag(sk) == arg for sk, _ in self.skills.get(p, []))])
        if code in (103, 203) and TARGETS_20_15_12_30:
            # ourPos / otherPos: the player standing at rotation position arg (1 = the serving position).
            # Garena: 5402's 54021121 / 54021122 (arg 1) went to whoever was in position 1 that rally
            # (0 in the club boss matches, where the user serves every rally; 13, 14, 15, 16 on the other side)
            t = team if code == 103 else 1 - team
            return P_([p for p in on(t) if self.slot.get(p) == arg - 1])
        if code == 30 and TARGETS_20_15_12_30:  # OwnPlayerBlockSkillCD: our players whose block skill cools down
            return P_([p for p in on(team) if any(k[0] == p and _stag(SKILLS.get(k[1], {})) == 2
                                                  for k in self.cd)])
        return [("p", owner)]

    def _effects(self, skill: dict, owner: int, level: int, ctx: Ctx):
        outer, self._bond = self._bond, self.bond_members.get((owner, skill["ID"]))
        try:
            self._effects_of(skill, owner, level, ctx)
        finally:
            self._bond = outer

    def _effects_of(self, skill: dict, owner: int, level: int, ctx: Ctx):
        for e in skill.get("SkillEffect") or []:
            k = e.get("Key")
            v1, v2, v3, v4 = _num(e.get("V1")), _num(e.get("V2")), _num(e.get("V3")), _num(e.get("V4"))
            if k == "AddBuff":
                if NO_TARGET_NO_BUFF and e.get("V3") is None:
                    # no target named: Garena never showed or used such a buff (5302's "next action
                    # of the same type +40 %": 0 of 330 touches have it in the power Garena reports)
                    continue
                self._wide = v3 not in (0, 1, NONE)
                for ent in self._targets(v3, owner, ctx, v4):
                    self.add_buff(ent, v1, max(v2, 1), owner, level)
                self._wide = False
            elif k == "AddBuffByLevel":
                self._wide = v2 not in (0, 1, NONE)
                for ent in self._targets(v2, owner, ctx, v3):
                    self.add_buff(ent, v1 + level - 1, 1, owner, level)
                self._wide = False
            elif k == "AddBuffBySelfBuffValue":
                # V2 with as many stacks as there are of V1 (58013171: the [Maintain] stacks consumed
                # at the end of the rally are kept as 58013151 for the next rally's bonus)
                n = self.stacks(("p", owner), v1) or self.stacks(("t", self.team_of(owner)), v1)
                if n > 0:
                    for ent in self._targets(v3, owner, ctx, v4):
                        self.add_buff(ent, v2, n, owner, level)
            elif k == "RemoveBuff":
                for ent in self._targets(v3, owner, ctx, v4):
                    self.remove_buff(ent, v1, v2 or 99)
            elif k == "RemoveBuffByLevel":
                for ent in self._targets(v3 or v2, owner, ctx):
                    self.remove_buff(ent, v1 + level - 1, 99)
            elif k in ("RemoveRandomTypeBuff", "RemoveAllTypeBuff") and TYPE_REMOVAL:
                # V1 = BuffType2 (1 debuff), V2 = stacks (99 and more: all), V3 = target. Random: the
                # stacks come off debuffs picked at random (5605 "removes 1 stack of a random debuff
                # from the teammates on court"); All: every debuff goes.
                for ent in self._targets(v3, owner, ctx, v4):
                    mine = [b for b in list(self.buffs.get(ent, {}).values())
                            if _num(b.row.get("BuffType2")) == v1]
                    if k == "RemoveAllTypeBuff" or v2 >= 99:
                        for b in mine:
                            self.remove_buff(ent, b.id, 99)
                        continue
                    for _ in range(max(v2, 1)):
                        mine = [b for b in mine if self.stacks(ent, b.id)]
                        if not mine:
                            break
                        self.remove_buff(ent, random.choice(mine).id, 1)
            elif k == "RemoveDeBuffRandom" and TYPE_REMOVAL:
                # V1 stacks, V2 target: that many stacks come off debuffs (buff table BuffType2 1) picked at random,
                # per target (5505 R4 "all players on the court randomly have 1 stack of a Debuff removed", 5502 S3,
                # coach rows 41131xx). Unknown to the server up to 18.12.2026 (skill_coverage.py).
                for ent in self._targets(v2, owner, ctx, v3):
                    for _ in range(max(v1, 1)):
                        mine = [b for b in list(self.buffs.get(ent, {}).values())
                                if _num(b.row.get("BuffType2")) == 1 and self.stacks(ent, b.id)]
                        if not mine:
                            break
                        self.remove_buff(ent, random.choice(mine).id, 1)
            elif k in ("AddBuffByIGetBuff", "AddBuffByILoseDeBuff"):
                # V2 once per stack of V1 that came / went in this event (5703: -12 Stamina per stack
                # of his debuff he gets, +10 per stack he loses)
                if ctx.buff == v1 and ctx.count > 0:
                    self.add_buff(("p", owner), v2, ctx.count, owner, level)
            elif k == "AddBuffBySelfTeamProperty" and MORALE_GAIN_EVENT:
                # V1 team property (137 AddMorale; no other is used), V2 per how much, V3 buff, V4 target: one stack
                # of V3 per V2 Morale the team gained in the match, the rest is kept (like AddBuffByTeamEnergyCost)
                if v1 == ADD_MORALE:
                    step = max(v2, 1)
                    have = self.morale_gained[self.team_of(owner)]
                    n = int((have - self._paid.get((owner, v3), 0.0)) // step)
                    if n > 0:
                        self._paid[(owner, v3)] = self._paid.get((owner, v3), 0.0) + n * step
                        for ent in self._targets(v4, owner, ctx):
                            self.add_buff(ent, v3, n, owner, level)
            elif k == "AddBuffByTeamEnergyCost" and STAMINA_COUNTERS:
                # one stack of V2 per V1 Stamina the team has spent since this skill ran last, the rest
                # is kept (5704 "for every 10 Stamina lost, 1 stack")
                step = max(v1, 1)
                n = int((self.spent.get(self.team_of(owner), 0.0) - self._paid.get((owner, v2), 0.0)) // step)
                if n > 0:
                    self._paid[(owner, v2)] = self._paid.get((owner, v2), 0.0) + n * step
                    for ent in self._targets(v3, owner, ctx):
                        self.add_buff(ent, v2, n, owner, level)
            elif k == "AddBuffByPropertyCostByLevel" and STAMINA_COUNTERS:
                # V1 136 (EnergyHeal) = Stamina the owner got back, V3 = per how much, V4 = buff (by
                # level), V5 = target (5703 "for every 20 Stamina he regains, Power Attack +10 %").
                # V1 135 and V2 are not understood: only 136 is counted.
                if v1 == 136:
                    step = max(v3, 1)
                    n = int((self.healed.get(owner, 0.0) - self._paid.get((owner, v4), 0.0)) // step)
                    if n > 0:
                        self._paid[(owner, v4)] = self._paid.get((owner, v4), 0.0) + n * step
                        for ent in self._targets(_num(e.get("V5"), 1), owner, ctx):
                            self.add_buff(ent, v4 + level - 1, n, owner, level)
            elif k == "RemoveBuffByTag":
                # V1 = target. All rows ask for tag 0, the morale awakening: it ends (2606 "the opponent is forced
                # out of the Awakening", 5205 "your side exits the Awakening")
                for ent in self._targets(v1, owner, ctx):
                    for b in [b for b in self.buffs.get(ent, {}).values() if _tag(b.row) == 0]:
                        self.remove_buff(ent, b.id, 99)
                    self.morale_active[ent[1] if ent[0] == "t" else self.team_of(ent[1])] = 0
            elif k == "AddBuffByEnterSchoolPlayer":
                # one stack per player of a school on court: (school, buff, target), or (buff, target) for the
                # school of the holder (recalling skills, "for every player from the same school")
                if v1 in BUFFS:
                    school, bid, target = self.schools.get(owner), self._inner_id(v1, level), v2
                else:
                    school, bid, target = v1, v2, v3
                team = self.team_of(owner)
                n = sum(1 for p in self.court(team) if self.schools.get(p) == school)
                if n:
                    for ent in self._targets(target, owner, ctx):
                        self.add_buff(ent, bid, n, owner, level)
            elif k == "AddBuffBySelfProperty":
                # (property, per how much x10000, buff, target, card): 2510 "for every 10 % Reflex, 1 stack"
                n = int(self.attr(owner, v1) * (10000 if v1 >= 7 else 1) // max(v2, 1))
                if n > 0:
                    for ent in self._targets(v4, owner, ctx, _num(e.get("V5"))):
                        self.add_buff(ent, v3, n, owner, level)
            elif k == "AddBuffBySelfMax":
                # (100 max stamina, per how much, buff, target): one stack per V2 the holder's stamina is below
                # the maximum (5704 "for every 8 points of difference")
                n = int((ENERGY_MAX - self.energy.get(owner, ENERGY_MAX)) // max(v2, 1))
                if v1 == 100 and n > 0:
                    for ent in self._targets(v4, owner, ctx):
                        self.add_buff(ent, v3, n, owner, level)
            elif k == "LetSkillCD":
                row = SKILLS.get(v1)
                if row and _num(row.get("CDType")):
                    self.cd[(owner, v1)] = [row["CDType"], max(_flat(row.get("CDValue")) or [1])]
            elif k == "OverrideSkill":
                row = SKILLS.get(v1)
                if row and ctx.actor == owner:
                    ctx.skill_id = v1
                    self._run(row, owner, level, ctx, check=False)

    def _chain_ok(self, skill: dict, owner: int, ctx: Ctx) -> bool:
        """A Before/AfterSkill still needs its own triggers (no cooldown or stamina check). Club boss capture:
        11093141 (1109) ran with Korai's attack and its BeforeSkill 11095221 gave him +15 % Awareness, but
        11095231 (team 11090001 > 2, there were 1) and the AfterSkill 11095241 (11095211 on himself) did not."""
        if not CHAIN_TRIGGERS or not skill.get("Trigger"):
            return True
        return self._passes(skill, owner, ctx)

    @staticmethod
    def _lucky(skill: dict, level: int) -> bool:
        """Roll the skill's Probability column (see PROBABILITY); True when it has none."""
        chances = [p for p in _flat(skill.get("Probability")) if p != NONE]
        if not chances:
            return True
        chance = chances[min(max(level, 1), len(chances)) - 1]
        return random.random() * 10000 < chance

    def _run(self, skill: dict, owner: int, level: int, ctx: Ctx, check: bool = True) -> bool:
        sid = skill["ID"]
        if check:
            if (owner, sid) in self.cd or (owner, sid) in self._korai_off:
                return False
            need = _num(skill.get("RemainEnergy")) / 10000
            if need and self.energy.get(owner, 0) < need:
                return False
            if not self._passes(skill, owner, ctx):
                return False
            if PROBABILITY and not self._lucky(skill, level):
                return False
        for before in _flat(skill.get("BeforeSkill")):
            if before in SKILLS and self._chain_ok(SKILLS[before], owner, ctx):
                self._run(SKILLS[before], owner, level, ctx, check=False)
        keys_ = {t.get("Key") for t in skill.get("Trigger") or []}
        late = (BLOCK_LATE and ctx.event == "touch" and ctx.formula == 6 and "Link" in keys_
                and keys_ & {"ParticipateMultipleBlock", "TeamParticipateMultipleBlock"})
        if late:
            # the buffs of a "joins the block (Link 5)" skill come with the block but count only from the next
            # touch: Garena's block power is the Block value without them (memory 225203121's 225203125: the
            # difference at 183 of 5702's and 117 of 5302's blocks), while 57025411 / 57025412 (no Link) count
            was, self._late_on = self._late_on, True
        self._effects(skill, owner, level, ctx)
        if late:
            self._late_on = was
        for after in _flat(skill.get("AfterSkill")):
            if after in SKILLS and self._chain_ok(SKILLS[after], owner, ctx):
                self._run(SKILLS[after], owner, level, ctx, check=False)
        cost = max(_flat(skill.get("EnergyCostList")) or [0]) / 10000
        if cost:
            self.spend(owner, cost)
        if _num(skill.get("CDType")):
            length = self._cd_length(owner, skill)
            if length > 0 and RESET_AT_ENTRY and self._reset_waiting(owner, sid):
                length = 0
            if length > 0:
                self.cd[(owner, sid)] = [skill["CDType"], length]
                if _num(skill.get("Type")) & DRIVING and self._entered is None:
                    self._entered = sid
                    try:
                        for sk, lv in list(self.skills.get(owner, [])):
                            if any(t.get("Key") in ("SkillEnterCD", "SkillUniqueEnterCD") for t in sk.get("Trigger") or []):
                                self._run(sk, owner, lv, Ctx("entercd", owner))
                    finally:
                        self._entered = None
        self.casts.append(Cast(sid, owner, level))
        return True

    @staticmethod
    def _event_at(skill: dict, ctx: Ctx) -> str:
        """event_of for this touch: TimePoint 5 skills that would come before the touch come after it
        when the touch is one of LATE_TP5_FORMULAS."""
        ev = Battle.event_of(skill)
        if (ev == "touch" and ctx.formula in LATE_TP5_FORMULAS and _num(skill.get("TimePoint")) == 5
                and ctx.event in ("touch", "after")):
            return "after"
        return ev

    @staticmethod
    def event_of(skill: dict) -> str:
        """Which engine event a passive skill is checked on: its event-type trigger key decides,
        else touch-related keys with the TimePoint (before/after the touch), else rally start."""
        keys = {t.get("Key") for t in skill.get("Trigger") or []}
        if not keys:  # no trigger at all: checked before every touch (Garena casts e.g. 55015431 then)
            return Battle._touch_event(skill, keys)
        if keys & {"RoundStart", "ToPosition"}:
            return "start"
        if BUFFCOUNT_TP2 and keys <= {"TeamBuffNumber", "BuffNumber"} and _num(skill.get("TimePoint")) == 2:
            # TimePoint 2 = before the owner's own touch: 5801's 58014141 (+2.0 set rate while [58014122] is
            # there) came with his sets in Garena's buff_data, not at the rally start (see fire)
            return "touch"
        if "GetPreCrit" in keys and PRE_CRIT:
            # "before the crit roll": checked at every touch, before its power (251601121: Garena gives its
            # crit damage buff again for every touch, it lasts one touch, and the power counts it)
            return "touch"
        if "TagTypeSkillCDComplete" in keys:
            return "cd"
        if keys & {"SkillEnterCD", "SkillUniqueEnterCD"}:
            return "entercd"
        if "IGetBuffType" in keys:
            return "getdebuff"
        if "OneFPSEnergyHeal" in keys:
            return "heal"
        if "GetPropertyFactor" in keys:
            return "crit"  # once the power of the touch is known (crit_known), before it is used
        if "TeamBuffNumberChange" in keys:
            return "tbuff"
        if "BuffNumberChange" in keys:
            return "pbuff"
        if "TeamGetMoraleBuff" in keys and MORALE_GAIN_EVENT:
            return "moralegain"
        if "GetBuffTag" in keys:
            return "gettag"
        if "LoseBuffTag" in keys:
            return "losetag"
        if "ILoseDeBuff" in keys:
            return "losedebuff"
        if BUFF_COUNT_EVENT and "IGetBuff" in keys:
            return "getbuff"
        if BUFF_COUNT_EVENT and "BuffNumberDecrease" in keys:
            return "buffdown"
        if keys & {"RoundEnd", "Score"}:
            return "end"
        if "BallOverNet" in keys:
            return "over"
        if keys & TOUCH_KEYS:
            return Battle._touch_event(skill, keys)
        if PROP_TP7_TOUCH and _num(skill.get("TimePoint")) == 7 and keys <= PROP_KEYS:
            # TimePoint 7 = when the properties change: checked at every touch, after the touch's other skills
            # (club boss capture, rally 0 frame 9: 57013163 "+0.5 crit damage when Korai's crit rate is over
            # 100 %" came with his serve, right after 57018131 / 11093146 had raised the rate)
            return "touch"
        return "start"

    @staticmethod
    def _touch_event(skill: dict, keys: set) -> str:
        """Before or after the touch. TimePoint 5 skills come with the announcement of the touch in the
        captures (57011121: the toucher's own touch already has the bonus) unless they ask for the
        outcome of the touch. At a receive, block or dig they come after it (see LATE_TP5_FORMULAS)."""
        tp = _num(skill.get("TimePoint"))
        if tp == 6 and "IsCurrentFormulaCrit" in keys and CRIT_EVENT:
            return "crit"  # "when performing Critical plays": the critical touch itself has the bonus
        if tp == 5 and EARLY_TP5:
            return "after" if keys & RESULT_KEYS else "touch"
        if tp in LATE_TPS:
            return "after"
        return "after" if tp in (4, 5, 6, 8, 9) else "touch"

    def fire(self, ctx: Ctx, owners=None, only=None, strict=False):
        """Check every passive skill that belongs to this event, for all owners (default: everyone);
        only: a test a skill must pass to be checked (e.g. the property checks of a second start pass)."""
        rows = []
        for pid in (owners if owners is not None else self.cards):
            for skill, lv in self.skills.get(pid, []):
                stype = _num(skill.get("Type"))
                if stype & DRIVING or (not skill.get("Trigger") and skill["ID"] in CHAINED):
                    continue
                if self._event_at(skill, ctx) != ctx.event or (only and not only(skill)):
                    continue
                if BUFFCOUNT_TP2 and ctx.event == "touch" and pid != ctx.actor and _own_touch_only(skill):
                    continue
                rows.append((_num(skill.get("TriggerOrder"), 0), pid, skill, lv, None))
            if GRANTED:
                for skill, lv, armed in self._granted(pid):
                    if self._event_at(skill, ctx) == ctx.event and (not strict or only(skill)):
                        rows.append((_num(skill.get("TriggerOrder"), 0), pid, skill, lv, armed))
        if TP_ORDER:  # the game checks one TimePoint after the other (2 before 3): a marker that a
            # TimePoint 3 skill puts on at this touch is not used up by a TimePoint 2 skill of the same
            # touch (5302: his serve marks the team, the +40 % is for the next serve)
            rows.sort(key=lambda r: (_num(r[2].get("TimePoint"), 0), r[0]))
        else:
            rows.sort(key=lambda r: (r[0], r[2]["ID"] in SPEND_LAST))
        if PROP_TP7_TOUCH:  # property checks (TimePoint 7) last: they look at what the others gave
            rows.sort(key=lambda r: _num(r[2].get("TimePoint")) == 7 and
                      {t.get("Key") for t in r[2].get("Trigger") or []} <= PROP_KEYS)
        for _, pid, skill, lv, armed in rows:
            if armed and not self.stacks(armed[0], armed[1]):
                continue  # the armed buff is gone meanwhile
            self._lender = armed[2] if armed else None
            ran = self._run(skill, pid, lv, ctx)
            self._lender = None
            if ran and armed and USE_UP:
                self.remove_buff(armed[0], armed[1])

    def _granted(self, pid: int):
        """Type 7 (armed) buffs lend their holder a skill: Args[0] is a skill id (956 of the 960 armed
        buffs name a skill with a trigger). The skill is checked like the player's own ones; when it
        runs, the armed buff is used up. Yields (skill, level, (entity, armed buff id))."""
        for entity in (("p", pid), ("t", self.team_of(pid))):
            for b in list(self.buffs.get(entity, {}).values()):
                if _num(b.row.get("Type")) != 7:
                    continue
                if OWN_MARK_SKIP and b.wide and b.caster == pid and entity[0] == "p":
                    # a marker handed to the whole team is for the others: its giver does not use it
                    # (5302: his touch gives "your side's next action of the same type" +40 %; in the
                    # captures his own next serves and blocks never have it)
                    continue
                args = self._args(b.row)
                skill = SKILLS.get(args[0]) if args else None
                if skill and not _num(skill.get("Type")) & DRIVING and self._checkable(skill):
                    yield skill, b.level, (entity, b.id, b.caster)

    def _checkable(self, skill: dict) -> bool:
        """Whether every trigger key of the skill is one _value knows."""
        sid = skill["ID"]
        if sid not in _CHECKABLE:
            ok = True
            probe = Ctx("touch")
            for t in skill.get("Trigger") or []:
                if self._unread(t):
                    ok = False
                    break
                try:
                    self._value(t["Key"], _num(t.get("Args")), next(iter(self.cards)), probe)
                except KeyError:
                    ok = False
                    break
                except Exception:
                    pass
            _CHECKABLE[sid] = ok
        return _CHECKABLE[sid]

    def _legacy(self, b: Buff) -> bool:
        """Armed buffs whose lent skill has a trigger we cannot read: they turn into their inner buff
        at the next fitting touch, as before (better than never, by the captures)."""
        if not GRANTED:
            return True
        args = self._args(b.row)
        skill = SKILLS.get(args[0]) if args else None
        if not skill:
            return True
        if not _num(skill.get("Type")) & DRIVING and self._checkable(skill):
            return False
        # only when the lent skill gives the buff that carries its own id: otherwise the id is another
        # buff by coincidence (235202212..15 are level variants of one +15 % buff and four skills)
        return any(isinstance(e, dict) and str(e.get("Key", "")).startswith("AddBuff") and e.get("V1") == args[0]
                   for e in _list(skill.get("SkillEffect")))

    def _granted_state(self, ctx: Ctx):
        """Lent skills that only ask for a state (no event key) are checked before every touch: an
        armed buff put on at rally start is used at the serve announcement, as in the captures."""
        for pid in list(self.cards):
            for skill, lv, armed in list(self._granted(pid)):
                if self.event_of(skill) != "start":
                    continue
                if any(t.get("Key") in ("RoundStart", "ToPosition") for t in skill.get("Trigger") or []):
                    continue
                if not self.stacks(armed[0], armed[1]):
                    continue
                self._lender = armed[2]
                ran = self._run(skill, pid, lv, ctx)
                self._lender = None
                if ran and USE_UP:
                    self.remove_buff(armed[0], armed[1])
            if not STATE_SKILLS:
                continue
            # own skills that only ask for a state and have a cooldown: also checked before a touch
            # (Garena: 55011141 comes with the serve announcement, once its marker buff is there)
            for skill, lv in self.skills.get(pid, []):
                keys = {t.get("Key") for t in skill.get("Trigger") or []}
                if (not keys or _num(skill.get("Type")) & DRIVING or not _num(skill.get("CDType"))
                        or self.event_of(skill) != "start" or keys & {"RoundStart", "ToPosition"}):
                    continue
                if keys == {"BuffNumber"}:
                    # asks only for a marker buff: it works for whoever on the team carries the marker
                    # (captures: 55011141 of card 5501 runs on his diagonal partner, who has 55011131)
                    for mate in self.court(self.team_of(pid)):
                        self._run(skill, mate, lv, ctx)
                else:
                    self._run(skill, pid, lv, ctx)

    def _arm(self, pid: int, formula: int = 0, prop: int = -1):
        """Type 7 (armed) buffs turn into their inner buff when the owner makes a touch the inner
        buff acts on: Type 6 power on the stat this touch uses, Type 19 crit / Type 3 result
        override on this formula. Other armed buffs have triggers the tables don't spell out and
        stay armed (calibrate.py: converting them on any touch overshot Garena's values)."""
        for b in list(self.buffs.get(("p", pid), {}).values()):
            if _num(b.row.get("Type")) != 7 or not self._legacy(b):
                continue
            args = self._args(b.row)
            inner = BUFFS.get(args[0]) if args else None
            if not inner:
                continue
            itype, targets = _num(inner.get("Type")), _flat(inner.get("ModifyTarget"))
            fits = (itype == 6 and prop in targets) or (itype in (19, 3) and formula in targets)
            if not fits:
                continue
            self.remove_buff(("p", pid), b.id)
            self.add_buff(("p", pid), self._inner_id(args[0], b.level), max(args[1] if len(args) > 1 else 1, 1),
                          b.caster, b.level)

    @staticmethod
    def _inner_id(base: int, level: int) -> int:
        """Armed buffs hold the level-1 inner buff id; Garena applies the one of the caster's skill
        level (captures: armed 57011121 at level 3 -> 57011123, recalling stage 5 -> ...145)."""
        lv = base + level - 1
        return lv if level > 1 and lv in BUFFS and _num(BUFFS[lv].get("Type")) == _num(BUFFS[base].get("Type")) else base

    def _arm_all(self):
        """Armed buffs whose inner buff is not an action buff (stats, markers, CDs ...) turn into it
        at the next touch of anyone: in the captures they convert on the serve announcement right
        after RoundStart (e.g. 57021121 -> 57021141 for every player that has it)."""
        for entity, have in list(self.buffs.items()):
            for b in list(have.values()):
                if _num(b.row.get("Type")) != 7 or not self._legacy(b):
                    continue
                args = self._args(b.row)
                inner = BUFFS.get(args[0]) if args else None
                if not inner or _num(inner.get("Type")) in (6, 19, 3):
                    continue
                if MORALE_VARIANT and args and _num(SKILLS.get(args[0], {}).get("Type")) == 20:
                    # a lent morale skill (Bokuto 17041132 -> 311 "Team Morale Awakening becomes +40 %") replaces
                    # the team's morale skill (cast_morale); it is no buff of its own: club contest captures, boss
                    # touches with 311 armed in rally 0 were 1.3-1.4 x too high, Garena's property_data had no 311
                    continue
                self.remove_buff(entity, b.id)
                late = BLOCK_LATE and self._block_now
                if late:
                    # armed buffs that turn into their inner buff at a block's announcement do not count for that
                    # block (57011123 / 57011133: the difference at 56 of 5702's and 27 of 5302's blocks)
                    was, self._late_on = self._late_on, True
                self.add_buff(entity, self._inner_id(args[0], b.level), max(args[1] if len(args) > 1 else 1, 1),
                              b.caster, b.level)
                if late:
                    self._late_on = was

    # ------------------------------------------------ events from the engine
    def rally_start(self, on_court: set[int], behind_libero: set[int] = frozenset(), front=None,
                    stance=None, subs=()):
        """stance: team -> the six players in rotation order (the engine knows it); subs: (on, off)
        pairs of this rally's substitutions (replays of captures). Both only keep the slots right."""
        self.was_front = self.front
        self.front = {t: set(v) for t, v in (front or {}).items()}
        self.was_on_court = self.on_court
        self.on_court = set(on_court)
        self.ever_on_court |= self.on_court
        self.behind_libero = set(behind_libero)
        self.history = []
        if getattr(self, "_crossed", False):  # the last crossing of the rally before had no answer
            self._crossed = False
            if UNANSWERED_CROSSING and (LATE_CROSSING_CD or LATE_CROSSING_BUFFS):
                self.tick(T_NET, buffs=LATE_CROSSING_BUFFS, cds=LATE_CROSSING_CD)
        for on, off in subs:
            if off in self.slot and on not in self.slot:
                self.slot[on] = self.slot.pop(off)
        for team in (HOST, GUEST):  # substitutes and the libero take over the slot of who they replace
            if stance and stance.get(team):
                # rotation moves everyone alike, so the order itself gives the diagonal partners
                for p in [q for q in self.slot if self.team_of(q) == team]:
                    del self.slot[p]
                for i, p in enumerate(stance[team]):
                    self.slot[p] = i
                continue
            here = sorted(p for p in self.on_court if self.team_of(p) == team)
            gone = sorted(p for p in self.slot if self.team_of(p) == team and p not in self.on_court)
            new = [p for p in here if p not in self.slot]
            for p, old in zip(new, gone):
                self.slot[p] = self.slot.pop(old)
        self._follow_lineup(subs)  # substitutions change the active bonds from this rally on
        self.fire(Ctx("start"))
        if PROP_SECOND_PASS:
            # skills that only ask for a property (GetProperty, "when Awareness exceeds 100 %") are checked
            # again once the rally-start buffs are on: club boss capture, rally 0 frame 9: 57013163 (+0.5 crit
            # damage when Korai's crit rate is over 100 %) came right after 57018131 / 11093146 raised it
            self.fire(Ctx("start"), only=lambda sk: {t.get("Key") for t in sk.get("Trigger") or []}
                      <= {"GetProperty", "GetOwnTeamProperty", "ComeOnPlayer"})
        if TAGCD_SECOND_PASS:
            # lent cooldown checks (5702's 57021131 -4 / 57021141 +15 %, lent with 57021121 in the same start pass)
            # once more after it: Garena gave 5702 and 5203 the +15 % from the first serve of the match on
            self.fire(Ctx("start"), only=lambda sk: "GetMyUniqueSkillTagCD" in {t.get("Key") for t in sk.get("Trigger") or []},
                      strict=True)

    def before_touch(self, pid: int, formula: int, link: int, skill_id: int) -> Ctx:
        ctx = Ctx("touch", pid, formula, link, skill_id=skill_id)
        # every action costs each player on court 1 stamina and the one who plays it 1 more (Garena's
        # property changes at every announcement)
        for p in sorted(self.on_court):
            self.spend(p, 2.0 if p == pid else 1.0)
        prop = FORMULA_PROP.get(formula, -1)
        if formula == 5 and self.attr(pid, 0) > self.attr(pid, 1):
            prop = 0
        self._late = set()
        self._block_now = formula == 6
        if GRANTED:
            self._granted_state(ctx)
        self._answering = bool(getattr(self, "_crossed", False))
        try:
            self._arm(pid, formula, prop)
            self._arm_all()
            self.fire(ctx)
        finally:
            self._answering = False
        return ctx

    def crit_known(self, ctx: Ctx, crit: bool):
        """Called once the touch is known to be critical or not, before its power is worked out: skills
        that ask for the current touch being critical (TimePoint 6) run now, so that their buff counts
        for this touch (5701's ultimate: "an additional 50 % when performing Critical plays")."""
        if not CRIT_EVENT:
            return
        event, ctx.event, ctx.crit = ctx.event, "crit", crit
        try:
            self.fire(ctx)
        finally:
            ctx.event = event

    def after_touch(self, ctx: Ctx, result: int, crit: bool):
        self._late = set()
        self._block_now = False
        ctx.event, ctx.result, ctx.crit = "after", result, crit
        team = self.team_of(ctx.actor)
        self.history.append((team, ctx.link, ctx.formula, result, ctx.actor, crit))
        self.gain_morale(team, 6)
        self.fire(ctx)
        self.last_skill[ctx.actor] = ctx.skill_id
        tag = _stag(SKILLS.get(ctx.skill_id, {}))
        if tag >= 0 and ctx.skill_id >= 100000:
            self.last_tag[ctx.actor] = tag
        # a block jump that does not reach the ball (result 1) is not one of the team's touches:
        # captures of morale buff 300 ("8 touches") never count it (306 of 306), every other touch counts
        if not (ctx.formula == 6 and result == 1 and BLOCK_MISS_NO_TOUCH):
            if self.morale_active[team]:
                self.morale_active[team] -= 1
            self.tick(T_TOUCH, team=team)
        self.tick(T_BOTH_TOUCH)
        self.tick(T_OWN_TOUCH, team=team)
        unit = FORMULA_UNIT.get(ctx.formula)
        if unit:
            self.tick(unit, pids={ctx.actor})
        if ctx.formula == 5:
            self.tick(T_OTHER_SPIKE, team=1 - team)

    def ball_over(self):
        self.fire(Ctx("over"))
        self.tick(T_NET, buffs=not LATE_CROSSING_BUFFS, cds=not LATE_CROSSING_CD)
        self._crossed = True

    def received(self):
        """The first touch after the ball came over the net is done. Garena counts the crossing for
        cooldowns only now: the remaining cooldowns it reports (record_cd_info_skills, 5800 at serves and
        spikes of all captures) match ours 3606 times this way against 1922 when counted at the crossing,
        and block / dig ultimates are ready again a crossing earlier (57022111, 57024111, 53024111)."""
        if getattr(self, "_crossed", False):
            self._crossed = False
            if LATE_CROSSING_CD or LATE_CROSSING_BUFFS:
                self.tick(T_NET, buffs=LATE_CROSSING_BUFFS, cds=LATE_CROSSING_CD)

    def rally_end(self, winner: int):
        self.last_winner = winner
        self.points[winner] += 1
        self.gain_morale(winner, 10)
        self.gain_morale(1 - winner, 30)
        # buffs given by the rally-end skills are for the next rally: they do not lose a rally right
        # away (57023123 "at the end of each turn ... increases your players' ATK and DEF Technique")
        self._fresh = set() if FRESH_AT_END else None
        self.fire(Ctx("end", scorer=winner))
        if END_COUNT_CHECK:
            # buff-count checks (TimePoint 7) right after the rally-end skills, before the rally's buffs and lent
            # skills run out: emder0312cc rally 0 - Aone's 52035211 put every boss player on 2 [Lock Down] at the
            # rally end and Garena turned them into 5 [Resilient Block] in the same frame (52033181, lent for
            # one rally); checked only at the next start, the lent skill was already gone
            self.fire(Ctx("start"), only=_count_tp7, strict=True)
        fresh, self._fresh = self._fresh, None
        held = [(pid, sid) for pid in self.cards if KORAI_S3_POS1 and pid % TEAM_IDS == 0
                for sid, bid in KORAI_S3.items() if self.stacks(("p", pid), bid)]
        self.tick(T_RALLY, spare=fresh)
        self.tick(T_OWN_SCORE, team=winner, spare=fresh)
        self.tick(T_OTHER_SCORE, team=1 - winner, spare=fresh)
        self._korai_off = {(pid, sid) for pid, sid in held if not self.stacks(("p", pid), KORAI_S3[sid])}
        self._recover()

    # ------------------------------------------------ manual casts (ultimates, morale skill)
    GENERIC = {"spike": (10301, 10401), "block": (10501,), "catch": (10601,)}

    def options(self, team: int, gate: str, players) -> list[tuple[int, int]]:
        """(player, skill) ultimates offered in a window: driving skills whose trigger has this gate,
        not cooling down, with enough stamina; plus the generic action ultimate."""
        key = {"spike": "SpikeTrigger", "block": "BlockTrigger", "catch": "CatchTrigger"}[gate]
        out = []
        for pid in players:
            own = []
            for skill, lv in self.skills.get(pid, []):
                if not _num(skill.get("Type")) & DRIVING or _num(skill.get("Type")) & 16:
                    continue
                if key not in {t.get("Key") for t in skill.get("Trigger") or []}:
                    continue
                if (pid, skill["ID"]) in self.cd:
                    continue
                if self.silenced(pid, skill, gate):
                    continue
                need = max(_num(skill.get("RemainEnergy")), max(_flat(skill.get("EnergyCostList")) or [0])) / 10000
                if self.energy.get(pid, 0) < need:
                    continue
                own.append(skill["ID"])
            for sid in self.GENERIC[gate]:
                row = SKILLS.get(sid)
                if row and self._profile_ok(row, pid):
                    own.append(sid)
                    break
            out += [(pid, sid) for sid in dict.fromkeys(own)]
        return out

    GATE_KEYS = {"spike": "SpikeTrigger", "block": "BlockTrigger", "catch": "CatchTrigger"}
    WINDOW_GATES = {"spike": ("spike",), "defense": ("block", "catch")}

    def _failed_key(self, skill: dict, owner: int, ctx: Ctx) -> str | None:
        """The first trigger of skill that does not hold (its Key, as Garena names it in
        failed_skill_infos), or None."""
        for t in skill.get("Trigger") or []:
            key = t.get("Key")
            try:
                if key in VALUE_IS_TAG:
                    v = self._value(key, max(_num(t.get("Value"), 0), 0), owner, ctx)
                    ok = self._cmp(v, t.get("Cmp", "IF"), 0)
                else:
                    ok = self._cmp(self._value(key, _num(t.get("Args")), owner, ctx), t.get("Cmp", "IF"),
                                   _num(t.get("Value")))
            except KeyError:
                ok = False
            if not ok:
                return key
        return None

    def window(self, team: int, kind: str, players, front=()) -> tuple[list, list]:
        """An ultimate window as Garena sends it (skill_data.ultimate_skills / failed_skill_infos):
        kind "spike" (own set: every player on court, the setter too, may attack) or "defense" (the
        other side sets: front row blocks, back row digs). Every player gets his ultimates of the
        window's gates and the generic ones (10301 / 10401, or 10501 / 10601); each is offered or listed
        with the reason it cannot be used: CD, RemainEnergy or the first trigger that fails
        (SelfProfile, BlockTrigger, CatchTrigger, PlayerPosition, RecentTouchBallMan ...).
        Returns ([(player, skill)], [(player, skill, reason)])."""
        gates = self.WINDOW_GATES[kind]
        keys = {self.GATE_KEYS[g] for g in gates}
        offered, failed = [], []
        for pid in sorted(players):
            gate = "spike" if kind == "spike" else ("block" if pid in front else "catch")
            own = []
            for skill, lv in self.skills.get(pid, []):
                typ = _num(skill.get("Type"))
                if not typ & DRIVING or typ & 16:
                    continue
                if not keys & {t.get("Key") for t in skill.get("Trigger") or []}:
                    continue
                own.append(skill)
            generic = [SKILLS[s] for g in gates for s in self.GENERIC[g] if s in SKILLS]
            for skill in list(dict((s["ID"], s) for s in own + generic).values()):
                sid = skill["ID"]
                ctx = Ctx("touch", actor=pid, formula={"spike": 5, "block": 6, "catch": 7}[gate],
                          skill_id=sid, driving=True, gate=gate)
                need = max(_num(skill.get("RemainEnergy")), max(_flat(skill.get("EnergyCostList")) or [0])) / 10000
                checks = {"trigger": lambda: self._failed_key(skill, pid, ctx),
                          "silence": lambda: "NoSlienced" if self.silenced(pid, skill, gate) else None,
                          "cd": lambda: "CD" if self._cooling(pid, sid, kind) else None,
                          "energy": lambda: "RemainEnergy" if self.energy.get(pid, 0) < need else None}
                reason = None
                for c in WINDOW_ORDER:
                    reason = checks[c]()
                    if reason is not None and reason not in WINDOW_IGNORED:
                        break
                    reason = None
                if reason in WINDOW_IGNORED:
                    reason = None
                if reason is None:
                    offered.append((pid, sid))
                else:
                    failed.append((pid, sid, reason))
        return offered, failed

    def set_ult_ready(self, pid: int) -> bool:
        """The player has a Set ultimate that is not cooling down."""
        return any(_stag(s) == 5 and _num(s.get("SkillUniqueType")) == 1 and not self.cd.get((pid, s["ID"]))
                   for s, _ in self.skills.get(pid, []))

    def silenced(self, pid: int, skill: dict, gate: str) -> bool:
        """An ultimate of this gate the player cannot cast now (Type 16 buff, see SILENCE_GATE)."""
        if _num(skill.get("SkillUniqueType")) != 1:
            return False
        return any(_num(b.row.get("Type")) == 16 and SILENCE_GATE.get(m) == gate
                   for b in self._active(pid) for m in _flat(b.row.get("ModifyTarget")))

    def _cooling(self, pid: int, sid: int, kind: str) -> bool:
        """Still cooling down for this window. In a defence window the other side's attack crosses the net
        before the block / dig, and Garena counts that crossing already: a skill with one crossing left is
        offered (captured defence windows: 127 such offers, e.g. 57022111 / 53024111 / 57012311)."""
        c = self.cd.get((pid, sid))
        if not c:
            return False
        return not (kind == "defense" and DEFENSE_CROSSING and c[0] == T_NET and c[1] <= 1)

    def _profile_ok(self, row, pid) -> bool:
        for t in row.get("Trigger") or []:
            if t.get("Key") == "SelfProfile" and not self._cmp(self.jobs.get(pid, 0), t.get("Cmp"), _num(t.get("Value"))):
                return False
        return True

    def cast_driving(self, ctx: Ctx, sid: int) -> bool:
        """The toucher casts the chosen ultimate (conditions checked with DrivingCast true)."""
        skill = SKILLS.get(sid)
        if not skill:
            return False
        level = next((lv for s, lv in self.skills.get(ctx.actor, []) if s["ID"] == sid), 1)
        ctx.driving = True
        try:
            ok = self._run(skill, ctx.actor, level, ctx)
        finally:
            ctx.driving = False
        if ok:
            ctx.skill_id = sid
        return ok

    def morale_ready(self, team: int) -> bool:
        return self.morale[team] >= MORALE_MAX and not self.morale_active[team]

    def morale_variant(self, team: int) -> int | None:
        """The team's morale skill when a card lent it its own (armed buff holding a Type 20 skill)."""
        for entity, have in self.buffs.items():
            if entity == ("t", team) or (entity[0] == "p" and self.team_of(entity[1]) == team):
                for b in have.values():
                    a = self._args(b.row) if _num(b.row.get("Type")) == 7 else None
                    if a and _num(SKILLS.get(a[0], {}).get("Type")) == 20:
                        return a[0]
        return None

    def cast_morale(self, team: int, skill_id: int = 300, force: bool = False) -> bool:
        """Morale skill (300 = all players +20 % basic stats for 8 touches; cards can swap in their own
        variant, e.g. 311). Morale goes back to 0."""
        if not force and not self.morale_ready(team):
            return False
        if MORALE_VARIANT and skill_id == 300:
            skill_id = self.morale_variant(team) or 300
        skill = SKILLS.get(skill_id) or SKILLS.get(300)
        if not skill:
            return False
        owner = min(self.members(team))
        self._effects(skill, owner, 1, Ctx("touch"))
        self.casts.append(Cast(skill["ID"], owner, 1))
        self.morale[team] = 0.0
        self.morale_active[team] = 8
        return True

    # ------------------------------------------------ re-simulation support
    def snapshot(self):
        return ({e: {k: Buff(b.id, b.row, b.stacks, b.left, b.caster, b.level, list(b.lefts) if b.lefts else None, b.snap, b.wide, b.fixed) for k, b in have.items()}
                 for e, have in self.buffs.items()},
                {k: list(v) for k, v in self.cd.items()}, dict(self.energy), list(self.morale),
                set(self.on_court), set(self.was_on_court), list(self.morale_active),
                set(self.ever_on_court), set(self.behind_libero), self.last_winner, dict(self.slot),
                list(self.points),
                ({t: set(v) for t, v in self.front.items()}, {t: set(v) for t, v in self.was_front.items()},
                 dict(self.spent), dict(self.healed), dict(self._paid), getattr(self, "_crossed", False),
                 list(self.morale_gained), dict(self.last_skill), dict(self.last_tag),
                 set(self._korai_off), dict(self.shown)))

    def restore(self, snap):
        buffs, cd, energy, morale, on, was, active, ever, behind, self.last_winner, slot, points, more = snap
        self.front, self.was_front = ({t: set(v) for t, v in x.items()} for x in more[:2])
        self.spent, self.healed, self._paid = dict(more[2]), dict(more[3]), dict(more[4])
        self._crossed = more[5] if len(more) > 5 else False
        self.morale_gained = list(more[6]) if len(more) > 6 else [0.0, 0.0]
        self.last_skill, self.last_tag = dict(more[7]), dict(more[8])
        self._korai_off = set(more[9])
        self.shown = dict(more[10])
        self.slot, self.points = dict(slot), list(points)
        self.ever_on_court, self.behind_libero = set(ever), set(behind)
        self.buffs = {e: {k: Buff(b.id, b.row, b.stacks, b.left, b.caster, b.level, list(b.lefts) if b.lefts else None, b.snap, b.wide, b.fixed) for k, b in have.items()}
                      for e, have in buffs.items()}
        self.cd = {k: list(v) for k, v in cd.items()}
        self.energy, self.morale = dict(energy), list(morale)
        self.on_court, self.was_on_court, self.morale_active = set(on), set(was), list(active)
        self.history, self.casts, self.changes = [], [], []
