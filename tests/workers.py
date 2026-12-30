"""How many tests run side by side: by the size of this computer, and by what other runs on it have already taken."""
import fcntl
import os
from pathlib import Path

MOST = 14
ENOUGH = 4 * 1024 ** 3  # bytes free: less, and fewer run
EACH = 4 * 1024 ** 3 // 10  # what one takes, with its browser
PLACES = "/tmp/workbench-test-slots"  # when not told: runs on the same computer outside a container


def cores() -> int:
    return len(os.sched_getaffinity(0))


def available() -> int:
    """Bytes that can still be used: of the computer, or of the container when that is less."""
    free = ENOUGH
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                free = int(line.split()[1]) * 1024
        group = Path("/sys/fs/cgroup")
        limit = (group / "memory.max").read_text().strip()
        if limit != "max":
            stats = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
            used = int((group / "memory.current").read_text()) - int(stats.get("inactive_file", 0))
            free = min(free, int(limit) - used)
    except (OSError, ValueError):
        pass
    return free


def wanted(cores: int, free: int) -> int:
    count = min(MOST, max(1, round(cores * 0.6)))
    return count if free >= ENOUGH else max(1, min(count, free // EACH))


def total(cores: int) -> int:
    """For all runs together."""
    return max(1, int(cores * 0.8))


def make_places(folder: Path | str, count: int) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(count):
        (folder / str(number)).touch()


def take(count: int, cores: int, folder: Path | str, held: list) -> int:
    """Up to `count` of the places no other run holds, at least one. A place is a locked file: it is free again when
    the run ends, however it ends. Reading is enough to lock one, so a container gets them read-only."""
    try:
        make_places(folder, total(cores))
    except OSError:
        pass  # there already, or none: then nothing is shared
    got = 0
    for number in range(total(cores)):
        if got == count:
            break
        try:
            file = open(Path(folder) / str(number), "rb")
        except OSError:
            return count
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            continue
        held.append(file)
        got += 1
    return max(1, got)
