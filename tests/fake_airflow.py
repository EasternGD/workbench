"""A made-up Airflow, version 2 or 3, answering on this computer."""
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

USER, PASSWORD = "reader", "example-pass-123"


class Airflow:
    def __init__(self, version: int = 3, basic: bool = True):
        self.version, self.basic = version, basic
        self.runs: list[dict] = []
        self.logs: dict[tuple[str, str], str] = {}
        self.seen: list[tuple[str, str]] = []  # (method, path) of every request
        self.forbidden = False
        self.redirect = ""
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def run(self, dag: str, state: str, end: datetime, log: str = "ValueError: bad row") -> str:
        run_id = f"scheduled__{end.isoformat()}"
        self.runs.append({"dag_id": dag, "dag_run_id": run_id, "state": state, "end_date": end.isoformat()})
        self.logs[dag, run_id] = log
        return run_id

    def _handler(airflow):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, body="", kind="application/json", headers=()):
                data = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def allowed(self):
                given = self.headers.get("Authorization", "")
                if airflow.version == 3:
                    return given == "Bearer good-token"
                import base64
                basic = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
                return airflow.basic and given == basic or "session=in" in self.headers.get("Cookie", "")

            def do_POST(self):
                airflow.seen.append(("POST", self.path))
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                if airflow.version == 3 and self.path == "/auth/token":
                    if json.loads(body) == {"username": USER, "password": PASSWORD}:
                        return self.send(201, {"access_token": "good-token"})
                    return self.send(401, {"detail": "Invalid credentials"})
                if airflow.version == 2 and self.path == "/login/":
                    form = {k: v[0] for k, v in parse_qs(body).items()}
                    good = form == {"username": USER, "password": PASSWORD, "csrf_token": "c1"}
                    return self.send(302, headers=[("Location", "/home" if good else "/login/"),
                                                   ("Set-Cookie", f"session={'in' if good else 'out'}; Path=/")])
                self.send(404)

            def do_GET(self):
                airflow.seen.append(("GET", self.path))
                url = urlsplit(self.path)
                path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
                if airflow.redirect:
                    return self.send(302, headers=[("Location", airflow.redirect + self.path)])
                if airflow.version == 2 and path == "/login/":
                    return self.send(200, '<input id="csrf_token" name="csrf_token" type="hidden" value="c1">', "text/html")
                if airflow.version == 2 and path == "/home":
                    return self.send(200, "home", "text/html")
                prefix = f"/api/v{1 if airflow.version == 2 else 2}"
                if not path.startswith(prefix + "/"):
                    return self.send(404, {"detail": "Not Found"})
                path = path[len(prefix):]
                if path == "/version":
                    return self.send(200, {"version": f"{airflow.version}.0.0"})
                if not self.allowed():
                    return self.send(401, {"detail": "Unauthorized"})
                if airflow.forbidden:
                    return self.send(403, {"detail": "Forbidden"})
                parts = [unquote(p) for p in path.strip("/").split("/")]
                if parts == ["dags"]:
                    return self.send(200, {"dags": [], "total_entries": 0})
                if len(parts) == 3 and parts[2] == "dagRuns":
                    found = [r for r in airflow.runs if parts[1] in ("~", r["dag_id"]) and r["state"] == query.get("state")
                             and datetime.fromisoformat(r["end_date"]) >= datetime.fromisoformat(query["end_date_gte"])]
                    found.sort(key=lambda r: r["end_date"], reverse=True)
                    start, size = int(query.get("offset", 0)), int(query.get("limit", 100))
                    return self.send(200, {"dag_runs": found[start:start + size], "total_entries": len(found)})
                if len(parts) == 5 and parts[4] == "taskInstances":
                    return self.send(200, {"task_instances": [
                        {"task_id": "load", "state": "failed", "try_number": 2, "map_index": -1},
                        {"task_id": "report", "state": "upstream_failed", "try_number": 0, "map_index": -1}]})
                if len(parts) == 8 and parts[6] == "logs":
                    text = airflow.logs[parts[1], parts[3]]
                    if airflow.version == 2:
                        return self.send(200, text, "text/plain")
                    return self.send(200, {"content": [{"event": line, "level": "error"} for line in text.split("\n")]})
                self.send(404)

        return Handler
