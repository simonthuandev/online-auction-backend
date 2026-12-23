"""Unit tests for the P08 static recommendation & admin demo server."""

from __future__ import annotations

import http.client
import threading
import urllib.error
import urllib.request

from app.demo import DEMO_DIR, create_demo_server
from app.demo.server import build_parser


def _start_server() -> tuple[str, int, object, threading.Thread]:
    server = create_demo_server(host="127.0.0.1", port=0)
    host, port = server.server_address[:2]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return str(host), int(port), server, thread


def test_demo_static_assets_exist() -> None:
    expected = (
        "index.html",
        "styles.css",
        "js/api.js",
        "js/fallback.js",
        "js/app.js",
        "tests/fallback.test.js",
    )
    for rel in expected:
        assert (DEMO_DIR / rel).is_file(), f"Missing demo asset: {rel}"


def test_demo_server_serves_assets_and_security_headers() -> None:
    host, port, server, thread = _start_server()
    try:
        base_url = f"http://{host}:{port}"

        with urllib.request.urlopen(f"{base_url}/") as resp:
            body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "text/html" in resp.headers.get("Content-Type", "")
            assert resp.headers.get("Cache-Control") == "no-store"
            assert resp.headers.get("X-Content-Type-Options") == "nosniff"
            assert "Dành cho bạn" in body

        with urllib.request.urlopen(f"{base_url}/styles.css") as resp:
            assert resp.status == 200
            assert "text/css" in resp.headers.get("Content-Type", "")
            assert resp.headers.get("Cache-Control") == "no-store"

        with urllib.request.urlopen(f"{base_url}/js/fallback.js") as resp:
            js_body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "javascript" in resp.headers.get("Content-Type", "")
            assert "loadForMeRecommendations" in js_body
    finally:
        server.shutdown()  # type: ignore[attr-defined]
        server.server_close()  # type: ignore[attr-defined]
        thread.join(timeout=5)


def test_demo_server_blocks_tests_dotfiles_and_traversal() -> None:
    host, port, server, thread = _start_server()
    try:
        for raw_path in (
            "/tests/fallback.test.js",
            "/.env",
            "/js/../../pyproject.toml",
            "/../app/main.py",
            "/%2e%2e/pyproject.toml",
        ):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            try:
                conn.request("GET", raw_path)
                resp = conn.getresponse()
                assert resp.status == 404, f"Expected 404 for {raw_path}, got {resp.status}"
            finally:
                conn.close()
    finally:
        server.shutdown()  # type: ignore[attr-defined]
        server.server_close()  # type: ignore[attr-defined]
        thread.join(timeout=5)


def test_demo_cli_parser_defaults() -> None:
    args = build_parser().parse_args([])
    assert args.host == "127.0.0.1"
    assert args.port == 3000
