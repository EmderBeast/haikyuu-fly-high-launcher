"""Club Contest AI ("CC-KI" button of the launcher): plays the user's attacker, blocker, substitution and morale
choices of a club boss match automatically.

On the private server, the server itself uses this module during simulation. On Garena, server/garena_relay.py
sits between the client and Garena as a protocol-aware TCP relay, reads the window data from Garena's frames,
and sends the AI choices back to Garena.

Off unless accounts/cc_ai.json says {"on": true} (written by the launcher); read when a match is created.

The rules come from the simulator (hfh-sim-repo/tools/ai, 03.12.2026: 187.0M against 177.5M of the old plan over 4200
matches) and are written for the cards of PLAN. Cards that are not in the line-up are skipped; what is left is general:
the strongest attacker spikes, a ready block ultimate leads the block.
"""
import json

import accounts

SWITCH = "cc_ai.json"
AUTO_SWITCH = "cc_auto.json"  # launcher "CC-Auto: Start/Stop", Garena relay only
ULT = 100000  # skill ids from here on are a card's own, below are the plain actions
PLAN = {
    "opening": 5104,  # first spike of the match: Futakuchi (his S3 and memory buff the team)
    "scorer": 1105,  # rally 2: Tanaka takes the spike that can score (R4: +40 % Power for the team)
    "carry": 5701,  # every other spike: Korai
    "block": (5302, 5702),  # ready block ultimates: Kuroo before Hirugami
    # (after rally, out, in); Aone stays on until rally 3 (account search 04.12.2026, sim +0.9 %)
    "subs": ((3, 5203, 5102), (1, 1508, 1105), (1, 5104, 5402), (2, 1105, 5501)),
}


PLANS = "cc_plans.json"  # {"power": state, "receive": ..., ...}: best team per opponent specialty (account search)
SPECIALTIES = ("receive", "quick", "block", "power")


def plan_from_state(state: dict) -> dict:
    """Account search state (hfh-sim-repo/tools/ai acc_best.json) -> PLAN."""
    return {"opening": state["open"], "scorer": state["fin"], "carry": state["main"],
            "block": tuple(state.get("blockUlt") or ()),
            "subs": tuple(tuple(s) for s in state.get("subs") or ())}


OPP_FILE = "cc_opp.json"  # {"specialty": "power"}: read off the club contest screen by the CC-Auto run


def opp_specialty() -> str | None:
    try:
        s = json.loads((accounts.ACCOUNTS / OPP_FILE).read_text(encoding="utf-8")).get("specialty")
        return s if s in SPECIALTIES else None
    except (OSError, ValueError, AttributeError):
        return None


def plans() -> dict:
    try:
        data = json.loads((accounts.ACCOUNTS / PLANS).read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if k in SPECIALTIES and isinstance(v, dict)}
    except (OSError, ValueError, AttributeError):
        return {}


def plan_for(specialty: str | None) -> dict:
    """The plan for this opponent specialty; the fixed PLAN if there is none."""
    state = plans().get(specialty or "")
    if state:
        try:
            return plan_from_state(state)
        except (KeyError, TypeError):
            pass
    return PLAN


def _switch(name: str) -> bool:
    try:
        return json.loads((accounts.ACCOUNTS / name).read_text(encoding="utf-8")).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


def enabled() -> bool:
    return _switch(SWITCH)


def auto() -> bool:
    return _switch(AUTO_SWITCH)


class Policy:
    """Choices for one match. Looks only at the arguments and the battle, so a rally that is simulated again
    (hand serve) follows the same rules."""

    def __init__(self, live):
        self.live = live
        self.conf = {i: p.info.conf_id for i, p in enumerate(live.info.home.formation.players) if p.info.conf_id}
        self.pid = {c: i for i, c in self.conf.items()}

    def choose(self, kind: str, offered, front, setter: int, spikes: int) -> list[tuple[int, int]]:
        """kind "spike" / "defense"; offered [(player, skill)]; spikes = own spikes of this rally so far."""
        b = self.live.battle
        best: dict[int, int] = {}  # player -> his skill, the ultimate before the plain action
        for p, sid in offered:
            best[p] = max(sid, best.get(p, 0))
        if kind == "spike":
            cands = {p: s for p, s in best.items() if p != setter}
            p = self._spiker(cands, spikes)
            return [(p, cands[p])] if p is not None else []
        out = []
        fr = {p: s for p, s in best.items() if p in front}
        if fr:
            ready = [p for p in fr if fr[p] >= ULT]
            plan = [self.pid.get(c) for c in PLAN["block"]]
            carry = self.pid.get(PLAN["carry"])
            lead = next((p for p in plan if p in ready), None)
            if lead is None and ready:
                lead = max(ready, key=lambda p: b.attr(p, 3))
            if lead is None and carry in fr and any(p is not None for p in plan):
                lead = carry
            if lead is None:
                lead = next((p for p in plan if p in fr), None)
            if lead is None:
                lead = max(fr, key=lambda p: b.attr(p, 3))
            out.append((lead, fr[lead]))
        back = [p for p, s in best.items() if p not in front and s >= ULT]
        if back:
            p = max(back, key=lambda q: b.attr(q, 4))
            out.append((p, best[p]))
        return out

    def _spiker(self, cands, spikes):
        if not cands:
            return None
        opening, scorer, carry = (self.pid.get(PLAN[k]) for k in ("opening", "scorer", "carry"))
        no = self.live.rally_no
        if no == 1 and spikes == 0 and opening in cands:
            return opening
        if no == 2 and spikes >= 1 and scorer in cands:  # the boss digs the first spike back (engine.CC_*)
            return scorer
        if carry in cands:
            return carry
        b = self.live.battle
        return max(cands, key=lambda p: (max(b.attr(p, 0), b.attr(p, 1)) * (1.5 if cands[p] >= ULT else 1), -p))

    def substitutions(self) -> list[tuple[int, int]]:
        """[(on, off)] for the rally that starts now (live.rally_no is already its number)."""
        court, out = set(self.live.stance[0]), []
        for after, off, on in PLAN["subs"]:
            on_, off_ = self.pid.get(on), self.pid.get(off)
            if (after == self.live.rally_no - 1 and on_ is not None and off_ in court and on_ not in court
                    and on_ != self.live.libero[0] and len(out) < self.live.subs_left[0]):
                court = (court - {off_}) | {on_}
                out.append((on_, off_))
        return out


def attach(live) -> bool:
    """Gives a new club boss match the AI if it is switched on."""
    if not (live.cc and live.battle and enabled()):
        return False
    live.policy = Policy(live)
    live.show_windows = False  # nothing to choose for the client, the rally runs through
    return True
