"""The gate in front of a trial version: cookies of the real workbench stay out, and cannot be changed."""
import http.client
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.gate import inward, make_server, outward


def test_cookies():
    assert inward("wb=real; trial-wb=mine; other=1") == "wb=mine" and inward("wb=real") == ""
    assert outward("wb=x; HttpOnly; SameSite=strict") == "trial-wb=x; HttpOnly; SameSite=strict"
    assert outward("nonsense") is None


@pytest.fixture
def gate():
    seen = {}

    class Trial(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.update(headers=dict(self.headers), body=self.rfile.read(int(self.headers["Content-Length"])), path=self.path)
            self.send_response(303)
            for name, value in (("Set-Cookie", "wb=stolen"), ("Clear-Site-Data", '"cookies"'), ("Location", "/x"),
                                ("Content-Length", "2"), ("Content-Security-Policy", "default-src *")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass
    trial = HTTPServer(("127.0.0.1", 0), Trial)
    front = make_server(f"127.0.0.1:{trial.server_port}", ("127.0.0.1", 0))
    for server in (trial, front):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield front.server_port, seen, trial
    front.shutdown()
    trial.shutdown()


def test_passes_a_request_on_without_our_cookies(gate):
    port, seen, trial = gate
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("POST", "/login?x=1", b"a=b", {"Cookie": "wb=real; trial-wb=t", "Authorization": "Bearer x",
                                                      "Origin": "http://h:8781", "Host": "h:8781"})
    answer = connection.getresponse()
    assert (answer.status, answer.read(), answer.getheader("Location")) == (303, b"ok", "/x")
    assert answer.getheader("Set-Cookie") == "trial-wb=stolen" and answer.getheader("Clear-Site-Data") is None
    # two policies: a browser obeys both, so the trial cannot loosen ours
    assert "form-action 'self'" in answer.getheader("Content-Security-Policy")
    assert (seen["path"], seen["body"], seen["headers"]["Cookie"], seen["headers"]["Host"]) == (
        "/login?x=1", b"a=b", "wb=t", "h:8781")
    assert "Authorization" not in seen["headers"]
    trial.shutdown()
    trial.server_close()
    connection.request("GET", "/")
    assert connection.getresponse().status == 502


def test_reaches_a_trial_without_a_network_through_a_socket_file(tmp_path):
    class Hello(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"hello")

        def address_string(self):
            return "socket"

        def log_message(self, *args):
            pass
    path = str(tmp_path / "s")
    trial, front = socketserver.UnixStreamServer(path, Hello), make_server(path, ("127.0.0.1", 0))
    for server in (trial, front):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    connection = http.client.HTTPConnection("127.0.0.1", front.server_port, timeout=5)
    connection.request("GET", "/")
    assert connection.getresponse().read() == b"hello"
    for server in (trial, front):
        server.shutdown()
