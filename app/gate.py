"""Stands in front of a version that is only being tried, and runs from the version in use.

Browsers send the cookies of a host to every port of it. The trial must neither see nor change those of the real
workbench, so cookies get a prefix on the way out, and only those with it are let in.

The trial has no network at all: the two talk through a socket file in a folder they share.

    python -m app.gate <socket file>
"""
import http.client
import socket
import sys
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PREFIX = "trial-"
MAX_BODY = 64_000_000
CSP = ("default-src 'self'; img-src 'self' data: blob:; form-action 'self'; frame-ancestors 'none'; frame-src 'self';"
       " base-uri 'none'")
DROP = {"connection", "keep-alive", "transfer-encoding", "content-length", "upgrade", "proxy-authorization", "te", "trailer"}


def inward(header: str) -> str:
    pairs = (part.strip() for part in header.split(";"))
    return "; ".join(p[len(PREFIX):] for p in pairs if p.startswith(PREFIX))


def outward(header: str) -> str | None:
    name, equals, rest = header.partition("=")
    try:
        SimpleCookie(header)
    except CookieError:
        return None
    return f"{PREFIX}{name.strip()}={rest}" if equals and name.strip() else None


class Inside(http.client.HTTPConnection):
    """A connection to the trial. target: a socket file, or host:port."""

    def connect(self) -> None:
        if not self.target.startswith("/"):
            return super().connect()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.target)

    def __init__(self, target: str, timeout: float):
        super().__init__("localhost" if target.startswith("/") else target, timeout=timeout)
        self.target = target


def make_server(target: str, address: tuple[str, int]) -> ThreadingHTTPServer:
    class Gate(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 60

        def _pass(self) -> None:
            # a page in sight asks for news by itself: somebody is using this trial. runner/change.py reads this
            if not self.headers.get("X-Hidden"):
                print("used", flush=True)
            length = self.headers.get("Content-Length") or "0"
            if self.headers.get("Transfer-Encoding") or not length.isdigit() or int(length) > MAX_BODY:
                self.close_connection = True
                return self.send_error(413)
            body = self.rfile.read(int(length))
            headers = {k: v for k, v in self.headers.items() if k.lower() not in DROP | {"cookie", "authorization"}}
            if cookies := inward("; ".join(self.headers.get_all("Cookie") or [])):
                headers["Cookie"] = cookies
            try:
                connection = Inside(target, timeout=60)
                connection.request(self.command, self.path, body or None, headers)
                answer = connection.getresponse()
                data = answer.read()
            except (OSError, http.client.HTTPException):
                return self.send_error(502)
            self.send_response(answer.status)
            for name, value in answer.getheaders():
                key = name.lower()
                if key == "set-cookie":
                    value = outward(value)
                # frames for reports bring a stricter policy of their own; both then apply
                if value is not None and key not in DROP | {"date", "server", "clear-site-data"}:
                    self.send_header(name, value)
            if not answer.getheader("Content-Security-Policy", "").startswith("sandbox"):
                self.send_header("Content-Security-Policy", CSP)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            connection.close()

        do_GET = do_POST = do_HEAD = _pass

        def log_message(self, *args) -> None:
            pass

    return ThreadingHTTPServer(address, Gate)


if __name__ == "__main__":
    make_server(sys.argv[1], ("0.0.0.0", 8000)).serve_forever()
