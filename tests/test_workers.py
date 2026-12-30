"""How many tests run side by side (tests/workers.py)."""
import subprocess
import sys
from pathlib import Path

import pytest

from tests import workers

GB = 1024 ** 3


@pytest.mark.parametrize("cores, wanted", [(1, 1), (4, 2), (8, 5), (24, 14), (64, 14)])
def test_about_six_tenths_of_the_cores_and_at_most_14(cores, wanted):
    assert workers.wanted(cores, 32 * GB) == wanted


def test_fewer_when_memory_is_short():
    assert workers.wanted(24, 4 * GB) == 14
    assert workers.wanted(24, 3 * GB) == 7
    assert workers.wanted(24, GB // 10) == 1


def test_all_runs_together_stay_within_eight_tenths(tmp_path):
    held = []
    assert workers.take(14, 24, tmp_path, held) == 14
    assert workers.take(14, 24, tmp_path, held) == 5  # 19 in all
    assert workers.take(14, 24, tmp_path, held) == 1  # never none: a run does not wait
    for file in held:
        file.close()
    assert workers.take(14, 24, tmp_path, held := []) == 14  # given back when the run ends


def test_places_that_cannot_be_written_still_count(tmp_path):
    workers.make_places(tmp_path, 8)
    for path in tmp_path.iterdir():
        path.chmod(0o444)
    tmp_path.chmod(0o555)
    try:
        code = ("import sys, time; from tests import workers; held = []; "
                "print(workers.take(14, 8, sys.argv[1], held), flush=True); sys.stdin.read()")
        other = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True, cwd=Path(__file__).parent.parent)
        assert other.stdout.readline() == "6\n"  # another run holds them all
        assert workers.take(14, 8, tmp_path, []) == 1
        other.communicate("")
    finally:
        tmp_path.chmod(0o755)
