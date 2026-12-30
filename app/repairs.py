"""How long what is wrong is put right without asking the user. Used on both sides: while a change is made
(runner/change.py), and after it was taken back from live (app/changes.py)."""
import re

MOST = 5  # rounds of putting right, of tests and of what a review finds
WHY = {"rounds": f"修滿 {MOST} 輪，測試還是沒過"}
OTHER_WAY = "有同樣的錯誤上一次沒有修好：這次換一種修法，不要照上次的做法再改一次。\n\n"


def errors(output: str) -> list[str]:
    """What is wrong, in a form that stays the same from run to run: numbers in the reasons do not count."""
    plain = lambda text: re.sub(r"0x[0-9a-f]+|\d+", "#", text)  # noqa: E731
    lines = re.findall(r"^(?:FAILED|ERROR) .+", output, re.M)
    if not lines:
        return [plain(output.strip()[-1500:])]
    return sorted({(name + dash + plain(why))[:300] for name, dash, why in (line.partition(" - ") for line in lines)})


def stop(state: dict, found: list[str]) -> str:
    """Asked each time tests did not pass. Empty: one more round, which is counted in state. Else why not: a key of WHY.

    state["again"]: one of these was seen before, so it is to be put right another way."""
    seen = set(state.get("seen", []))
    state["again"] = bool(seen & set(found))
    state["seen"] = sorted(seen | set(found))
    if state.get("made", 0) >= MOST:
        return "rounds"
    state["made"] = state.get("made", 0) + 1
    return ""
