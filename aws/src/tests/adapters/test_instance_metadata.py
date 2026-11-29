"""Instance metadata reads: IMDSv2 flow and best-effort failures (stubbed and local server)."""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from calculator_aws.adapters.outbound.instance_metadata import InstanceMetadata


def test_reads_use_a_session_token() -> None:
    calls: list[tuple[str, str, dict[str, str]]] = []

    def fetch(method: str, url: str, headers: dict[str, str]) -> str:
        calls.append((method, url, headers))
        return "TOKEN" if method == "PUT" else "Terminated"

    metadata = InstanceMetadata(fetch, base_url="http://meta")

    assert metadata.target_lifecycle_state() == "Terminated"
    assert calls[0][0:2] == ("PUT", "http://meta/api/token")
    assert calls[1] == (
        "GET",
        "http://meta/meta-data/autoscaling/target-lifecycle-state",
        {"X-aws-ec2-metadata-token": "TOKEN"},
    )


def test_failures_return_none() -> None:
    def fetch(method: str, url: str, headers: dict[str, str]) -> str:
        raise TimeoutError

    metadata = InstanceMetadata(fetch)

    assert metadata.instance_id() is None
    assert metadata.target_lifecycle_state() is None


def test_default_fetcher_against_a_local_server() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self) -> None:
            self._answer("TOKEN" if self.path == "/latest/api/token" else "")

        def do_GET(self) -> None:
            ok = self.headers.get("X-aws-ec2-metadata-token") == "TOKEN"
            self._answer("i-abc\n" if ok else "")

        def _answer(self, text: str) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}/latest"
        assert InstanceMetadata(base_url=base).instance_id() == "i-abc"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
