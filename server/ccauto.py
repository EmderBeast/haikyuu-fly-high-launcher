"""
CC-Auto (launcher "CC-Auto: Start/Stop"): plays club contest rounds on its own and starts the next one, until the
launcher switches accounts/cc_auto.json off.

The rounds are run by the CC-Bot of the HFH-Bot (Downloads/HFH-Bot/CC-Bot/ccmatch.py): it starts the round in the
contest screen, keeps Auto Play on and starts the next round after each match (rounds: unlimited). Here it runs
without questions (--geraet, --einstellung) and is stopped as soon as the switch goes off. The choices inside the
match come from the CC-KI in the relay (server/garena_relay.py).

Usage (the launcher runs it in the HFH-Bot's Python):
    ccauto.py --serial emulator-5556 --bot <HFH-Bot dir> [--einstellung "Dizzy 2.0"]
"""
import argparse
import os
import json
import subprocess
import sys
import time
from pathlib import Path

ACCOUNTS = Path(__file__).resolve().parent / "accounts"
SWITCH = ACCOUNTS / "cc_auto.json"  # server/ccai.py AUTO_SWITCH
PRESETS = {"emulator-5556": "Dizzy 2.0"}  # CC-Bot settings (ccmatch_gespeichert.ini) per device


def on() -> bool:
    try:
        return json.loads(SWITCH.read_text(encoding="utf-8")).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


def off():
    try:
        SWITCH.write_text(json.dumps({"on": False}), encoding="utf-8")
    except OSError:
        pass


# Home -> Club -> Club Activities -> "Go" of the contest card -> contest screen (HFH-Bot reference coordinates
# 1600x900, read on Dizzy 06.12.2026). The CC-Bot only starts rounds from the contest screen.
NAV = (("Club", (1394, 632)), ("Club Activities", (106, 575)), ("Go", (1233, 702)))


def to_contest(serial: str, bot: Path, tries: int = 3) -> bool:
    """Walks from the home screen into the club contest; True when the contest screen ("Difficulty") shows."""
    sys.path.insert(0, str(bot))
    from device import Device, find_adb  # HFH-Bot
    from vision import Reader, REF_W, REF_H
    dev = Device(find_adb(None), serial, lambda *a: None)
    dev.connect()
    reader = Reader()

    def texts():  # the box texts without spaces (OCR reads "ClubActivities" as well as "Club Activities")
        return {b.text.replace(" ", "") for b in reader.read(dev.screenshot(), (0, 0, REF_W, REF_H))}

    def contest(seen):
        return "Difficulty" in seen and "Contest" in seen

    for _ in range(tries):
        seen = texts()
        if contest(seen):
            return True
        for label, (x, y) in NAV:
            if label.replace(" ", "") in seen:
                px, py = dev._px(x, y)
                dev._run(["shell", "input", "tap", str(px), str(py)])
                time.sleep(4)
                seen = texts()
        if contest(seen):
            return True
        time.sleep(3)
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--serial", required=True)
    ap.add_argument("--bot", type=Path, required=True)
    ap.add_argument("--einstellung")
    a = ap.parse_args(argv)
    ccbot = a.bot.parent / "CC-Bot"
    script = ccbot / "ccmatch.py"
    if not script.exists():
        print(f"CC-Bot nicht gefunden: {script}", flush=True)
        off()
        return 1
    preset = a.einstellung or PRESETS.get(a.serial)
    cmd = [sys.executable, str(script), "--geraet", a.serial]
    if preset:
        cmd += ["--einstellung", preset]
    print(f"CC-Auto: {a.serial}, Einstellung {preset or '(gespeicherte)'}", flush=True)
    env = {**os.environ, "PYTHONUTF8": "1", "CCAUTO": "1"}  # CCAUTO: the CC-Bot hands its self-restarts to us
    extra, proc = [], None
    try:
        while on():
            if not extra:  # "--nach-neustart": the CC-Bot finds the way itself
                try:
                    print("CC-Auto: Weg zum Club Contest " + ("gefunden." if to_contest(a.serial, a.bot)
                                                              else "nicht gefunden, der CC-Bot sucht weiter."),
                          flush=True)
                except Exception as e:  # screen reading failed: the CC-Bot still waits in its own loop
                    print(f"CC-Auto: Navigation fehlgeschlagen: {e}", flush=True)
            # stdin closed: the CC-Bot must not wait for an answer (a missing setting ends it instead of hanging)
            proc = subprocess.Popen(cmd + extra, cwd=str(ccbot), stdin=subprocess.DEVNULL, env=env)
            while proc.poll() is None and on():
                time.sleep(1)
            if proc.poll() is None:
                print("CC-Auto: gestoppt.", flush=True)
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
            if proc.returncode == 75:  # every 3 hours: fresh process between two rounds
                extra = []
            elif proc.returncode == 76:  # after a game restart: find the way back to the contest
                extra = ["--nach-neustart"]
            else:
                break
            print("CC-Auto: CC-Bot startet neu.", flush=True)
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        off()
    print(f"CC-Auto beendet (CC-Bot Exit {proc.returncode if proc else '-'}).", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
