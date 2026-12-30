"""Finds the credential files the agent must not see, by name. Also filters what comes from other machines."""
import fnmatch
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

SECRET_NAMES = (
    ".env*", "*.env", "*.env.*", "*.pfx", "*.p12", "*.pem", "*.key", "*.ppk", "*.jks", "*.keystore",
    "*.token", "*.password", "*.secret", "token.json", "*cookies*.json", "client_secret*.json", "service_account*.json",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", "_netrc", ".pgpass", ".git-credentials",
    ".npmrc", ".pypirc", "_secret.py", *(f"{name}{end}" for name in ("credentials", "secrets")
                                         for end in ("", ".json", ".y*ml", ".toml", ".ini", ".csv", ".txt")),
)
SAFE_NAMES = ("*.env.example", "*.env.sample")
# .git keeps old versions and remote URLs, either of which may hold a token
FOLDERS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".ipynb_checkpoints",
           "secrets", ".secrets", ".ssh", ".aws", ".gnupg", ".docker"}

# what gitleaks leaves out because it looks too simple
# (a name in the central store, "bank/login.password", is not a password)
QUOTED = rb"""["'](?![^"']*[{}$<>*])(?![\w-]+/[\w.-]+\.(?:key|token|secret|password)["'])[^"'\s]"""
PLAIN = re.compile(
    rb"""://[^\s:/@"']*:(?![^\s@/]*[{}$<>*])[^\s@/"']{3,}@"""
    rb"""|(?i:passw(?:or)?d|passwd|pwd)["']?\s*[:=]\s*""" + QUOTED + rb"""{4,}["']"""
    rb"""|(?i:login)\(\s*""" + QUOTED + rb"""+["']\s*,\s*""" + QUOTED + rb"""+["']""")
SECRET_FIELD = re.compile(r"key|token|secret|pass|pwd|url|dsn", re.I)
NOT_SECRET = (".chat_id", ".query_id")  # stored with the secrets, useless on their own
SIGN_IN = re.compile(r'"(?:accessToken|refreshToken|token)"\s*:\s*"([^"]+)"')  # of the Claude accounts
COMMON = {"postgres", "password", "changeme", "localhost"}
MIN_VALUE = 6  # shorter values would match everywhere
# written into every copy: a copy the scanner does not report was not scanned
CANARY_RULE, CANARY = "aws-access-token", b"\nk = '" + b"AKIA" + b"Z7QK3M5N2P4R6T2W" + b"'\n"


def is_secret(name: str) -> bool:
    name = name.lower()
    return not any(fnmatch.fnmatchcase(name, p) for p in SAFE_NAMES) and any(
        fnmatch.fnmatchcase(name, p) for p in SECRET_NAMES)


def _passwords(value: str) -> set[str]:
    """The value itself, or only the password if it is a URL."""
    try:
        url = urlsplit(value)
        if url.scheme and url.netloc:
            return {url.password, unquote(url.password)} if url.password else set()
    except ValueError:
        pass
    return {value}


def _values(stores: list[Path], env_files: list[Path]) -> list[bytes]:
    """The user's real passwords. Kept in memory only."""
    found = set()
    for path in stores:
        try:
            text = path.read_bytes().decode(errors="ignore").strip()
        except FileNotFoundError:  # a sign-in was renewed or removed just now
            continue
        if path.suffix == ".json":
            found |= set(SIGN_IN.findall(text))
        elif "\n" not in text and "\0" not in text:
            found |= _passwords(text)
    for path in env_files:
        for line in path.read_bytes().decode(errors="ignore").splitlines():
            name, _, value = line.partition("=")
            if SECRET_FIELD.search(name) and not name.lstrip().startswith("#"):
                found |= _passwords(value.strip().strip("\"'"))
    return [v.encode() for v in found if len(v) >= MIN_VALUE and v.lower() not in COMMON]


class Hidden:
    """Covers by name. Passwords written in other files are the user's to keep out; only what comes from other
    machines is looked through, with leaky()."""

    def __init__(self, gitleaks: str, stores: list[Path] = ()):
        self._gitleaks, self._stores = gitleaks, stores
        self._sources: tuple[list[Path], list[Path]] = [], []  # where the last find() saw passwords

    def find(self, repos: list[Path]) -> tuple[list[Path], list[Path]]:
        """Files and folders under the repos to cover up."""
        hide, folders = self._walk(repos)
        stores = sorted(p for store in self._stores for p in store.rglob("*")
                        if p.is_file() and "backup" not in p.relative_to(store).parts
                        and not p.name.endswith((*NOT_SECRET, ".pfx", ".txt", ".md")))
        env_files = sorted({p for p in [*stores, *hide] if ".env" in p.name.lower() and os.access(p, os.R_OK)})
        self._sources = [p for p in stores if p not in env_files], env_files
        return sorted(hide), sorted(folders)

    @staticmethod
    def _walk(repos: list[Path]) -> tuple[set[Path], set[Path]]:
        hide, folders = set(), set()
        for repo in repos:
            for root, dirs, names in os.walk(repo):
                for name in [d for d in dirs if d.lower() in FOLDERS]:
                    dirs.remove(name)
                    if not Path(root, name).is_symlink():
                        folders.add(Path(root, name))
                for path in (Path(root, name) for name in names if is_secret(name) or name == ".git"):
                    try:
                        real = path.resolve() if path.is_symlink() else path  # a link called .env: what it points to
                        if real.is_file() and any(real.is_relative_to(r) for r in repos):
                            hide.add(real)
                    except (OSError, RuntimeError):  # just deleted; links in a circle
                        continue
        return hide, folders

    def obvious(self):
        """A quick test for one line, without the scanner: a written-in password, or one already known."""
        values = _values(*self._sources)
        return lambda data: bool(PLAIN.search(data) or any(v in data for v in values))

    def leaky(self, contents: dict[Path, bytes]) -> set[Path]:
        """Which of these contents hold a credential. Compares with the passwords the last find() knew."""
        values = _values(*self._sources)
        leaks, rest = set(), {}
        for path, raw in contents.items():
            # UTF-16 becomes readable, and quotes inside notebooks look like ordinary quotes
            data = raw.replace(b"\0", b"").replace(b'\\"', b'"')
            if PLAIN.search(data) or any(v in data for v in values):
                leaks.add(path)
            elif data.strip():
                rest[path] = data
        return leaks | (self._scan(rest) if rest else set())

    def _scan(self, contents: dict[Path, bytes]) -> set[Path]:
        paths = list(contents)
        memory = "/dev/shm" if os.path.isdir("/dev/shm") else None
        with tempfile.TemporaryDirectory(dir=memory) as folder:
            # gitleaks skips many file types by name, and a repo's own config could excuse its leaks
            for i, path in enumerate(paths):
                Path(folder, f"{i}.txt").write_bytes(contents[path] + CANARY)
            report = Path(folder, "report.json")
            subprocess.run(
                [self._gitleaks, "dir", folder, "--report-format", "json", "--report-path", str(report),
                 "--exit-code", "0", "--no-banner", "--ignore-gitleaks-allow", "--redact"],
                check=True, capture_output=True, timeout=900, cwd=folder,
                env={k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_CONFIG")},
            )
            found = json.loads(report.read_text() or "[]") if report.exists() else []
        rules: dict[int, list[str]] = {}
        for finding in found:
            rules.setdefault(int(Path(finding["File"]).stem), []).append(finding["RuleID"])
        # only the canary: clean. More: a leak. Nothing: not scanned
        return {path for i, path in enumerate(paths) if rules.get(i) != [CANARY_RULE]}
