"""Whether a command may run, by the rules in the user's own Claude Code settings. The center and the user's computer both ask here;
what the computer finds is what counts. Only the standard library: the background program uses it too."""
import re
import shlex

KINDS = ("allow", "ask", "deny")
LONGEST = 1000
# what a shell reads as more than one plain command, there or on the machine that ssh hands it to
SHELL = re.compile(r"[;|&<>`\n\r\0]|\$\(|\$\{")
RULE = re.compile(r"Bash(?:\((.*)\))?", re.S)


def rules_of(settings) -> dict[str, list[str]]:
    """The rules about commands, as they are written."""
    found = settings.get("permissions") if isinstance(settings, dict) else None
    found = found if isinstance(found, dict) else {}
    return {kind: [x[:500] for x in found.get(kind) or [] if isinstance(x, str) and RULE.fullmatch(x)][:300]
            if isinstance(found.get(kind), list) else [] for kind in KINDS}


def grantable(rule: str) -> bool:
    """A rule that may be added to allow on the user's yes: shown on the card exactly as it is, and not every command."""
    if len(rule) > 500 or not rule.isprintable() or rule != " ".join(rule.split()) or not (found := RULE.fullmatch(rule)):
        return False
    head = (found[1] or "").removesuffix(":*").split()
    return bool(head) and "*" not in head[0]


def split(command: str) -> list[str]:
    """The words of one plain command. None if it is not one."""
    if len(command) > LONGEST or SHELL.search(command):
        return []
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    return words if words and words[0] and not re.match(r"\w+=", words[0]) else []


def _fits(rule: str, command: str) -> bool:
    pattern = RULE.fullmatch(rule)[1]
    if pattern is None or pattern.strip() in ("", "*"):
        return True
    if pattern.endswith(":*") or pattern.endswith(" *") and "*" not in pattern[:-2]:
        start = pattern[:-2]
        return command == start or command.startswith(start + " ")
    return bool(re.fullmatch(".*".join(re.escape(x) for x in pattern.split("*")), command, re.S))


def decide(command: str, rules: dict) -> str:
    """allow, ask, deny, or "bad" for what is not one plain command. What no rule covers is asked."""
    if not (words := split(command)):
        return "bad"
    # quotes do not hide a command from a rule against it, nor make one look like what is allowed
    written = {" ".join(command.split()), " ".join(words), shlex.join(words)}
    for kind in ("deny", "ask"):
        if any(_fits(rule, form) for rule in rules.get(kind) or [] for form in written):
            return kind
    return "allow" if any(_fits(rule, shlex.join(words)) for rule in rules.get("allow") or []) else "ask"
