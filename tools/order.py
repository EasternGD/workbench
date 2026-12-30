"""Has the workbench change itself, as "/do N <task>" does on its page. The order comes on stdin: "3 make the button blue".

For the user's own commands, for example a skill of Claude Code. Prints the address of the card.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


def settings(path: Path) -> dict[str, str]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return {m[1]: m[2].strip("\"'") for line in lines if (m := re.fullmatch(r"\s*(\w+)=(.*?)\s*", line))}


def main() -> None:
    home = Path.home() / ".config"
    store = Path(os.environ.get("SECRETS_DIR") or home / "secrets") / "workbench" / "worker.env"
    known = settings(Path(os.environ.get("CFG") or home / "workbench") / "settings.env") | settings(store)
    url = known["WORKBENCH_URL"].rstrip("/")
    ask = urllib.request.Request(f"{url}/worker/change/order", json.dumps({"said": sys.stdin.read()}).encode(),
                                 {"Authorization": f"Bearer {known['WORKER_TOKEN']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(ask, timeout=20) as answer:
            print(f"{url}/cards/{json.load(answer)['card']}")
    except urllib.error.HTTPError as exc:
        try:
            said = json.load(exc)["detail"]
        except (ValueError, KeyError, TypeError):
            said = f"工作台回了 {exc.code}"
        sys.exit(str(said))
    except OSError as exc:
        sys.exit(f"連不上工作台：{exc}")


if __name__ == "__main__":
    main()
