"""The command to change the workbench, given on the user's computer."""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest


@pytest.mark.parametrize("status,answer,out,err", [
    (200, {"card": 7}, "/cards/7", ""), (400, {"detail": "要寫要做什麼"}, "", "要寫要做什麼"), (404, {}, "", "工作台回了 404")])
def test_sends_what_was_said_and_never_shows_the_token(tmp_path, status, answer, out, err):
    seen = []

    class Center(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *_):
            pass
    server = HTTPServer(("127.0.0.1", 0), Center)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "workbench").mkdir()
    (tmp_path / "workbench/worker.env").write_text("WORKER_TOKEN=t0ken\n")
    (tmp_path / "settings.env").write_text(f'WORKBENCH_URL="http://127.0.0.1:{server.server_port}"\n')
    done = subprocess.run([sys.executable, str(Path(__file__).parent.parent / "tools/order.py")], input='3 改 "這裡" $HOME', text=True,
                          capture_output=True, env={"CFG": str(tmp_path), "SECRETS_DIR": str(tmp_path), "HOME": str(tmp_path)})
    server.shutdown()
    assert seen == [("/worker/change/order", "Bearer t0ken", {"said": '3 改 "這裡" $HOME'})]
    assert done.stdout.strip().endswith(out) and err in done.stderr and "t0ken" not in done.stdout + done.stderr
    assert (done.returncode == 0) is (status == 200)
