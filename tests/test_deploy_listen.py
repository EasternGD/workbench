"""Which addresses the center and the trials listen on."""
import subprocess
from pathlib import Path

import pytest

COMMON = Path(__file__).parent.parent / "deploy/common.sh"


@pytest.mark.parametrize("also, wanted", [
    ("", "-p 192.0.2.1:8780:8000"),
    ("192.0.2.1", "-p 192.0.2.1:8780:8000"),
    ("127.0.0.1", "-p 192.0.2.1:8780:8000 -p 127.0.0.1:8780:8000")])
def test_a_second_address_only_when_asked_for(tmp_path, also, wanted):
    (tmp_path / "settings.env").write_text(f'SERVER_DIR=/x\nBIND_IP=192.0.2.1\nALSO_BIND_IP="{also}"\n')
    said = subprocess.run(["bash", "-c", f'CFG={tmp_path}; . "{COMMON}"; listen 8780'], capture_output=True, text=True)
    assert (said.stdout, said.stderr) == (wanted, "")
