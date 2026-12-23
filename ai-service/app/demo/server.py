"""Static HTTP server for the P08 recommendation and admin fraud demo."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.parse import unquote, urlsplit

DEMO_DIR: Path = Path(__file__).resolve().parents[2] / "demo"


class DemoRequestHandler(SimpleHTTPRequestHandler):
    """Serve static demo assets safely without exposing tests or parent paths."""

    extensions_map: dict[str, str] = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
    }

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _safe_target_path(self) -> Path | None:
        raw_path = urlsplit(self.path).path
        decoded = unquote(raw_path).replace("\\", "/")
        if "\x00" in decoded:
            return None

        segments = [seg for seg in decoded.split("/") if seg]
        if any(seg in {".", ".."} or seg.startswith(".") for seg in segments):
            return None

        rel = PurePosixPath("index.html") if not segments else PurePosixPath(*segments)
        if rel.parts[0] == "tests":
            return None

        root = Path(self.directory).resolve()
        candidate = (root / rel).resolve()
        if not candidate.is_relative_to(root):
            return None
        if candidate.is_dir():
            index_file = (candidate / "index.html").resolve()
            if not index_file.is_relative_to(root) or not index_file.is_file():
                return None
            return index_file
        if not candidate.is_file():
            return None
        return candidate

    def send_head(self) -> BinaryIO | None:
        target = self._safe_target_path()
        if target is None:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None
        return super().send_head()

    def translate_path(self, path: str) -> str:
        target = self._safe_target_path()
        if target is not None:
            return str(target)
        return str(Path(self.directory).resolve() / "__not_found__")

    def log_message(self, format: str, *args: object) -> None:
        """Silence per-request stderr noise when running under tests or CLI."""
        return None


def create_demo_server(
    host: str = "127.0.0.1",
    port: int = 3000,
    demo_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer serving the static demo UI."""
    resolved_dir = (demo_dir or DEMO_DIR).resolve()
    handler = partial(DemoRequestHandler, directory=str(resolved_dir))
    return ThreadingHTTPServer((host, port), handler)


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for the static demo server."""
    parser = argparse.ArgumentParser(
        prog="python -m app.demo",
        description="Serve the standalone P08 recommendation and fraud review demo UI.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=3000,
        help="TCP port to listen on (default: 3000)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the static demo HTTP server until interrupted."""
    args = build_parser().parse_args(argv)
    server = create_demo_server(host=args.host, port=args.port)
    bound_host, bound_port = server.server_address[:2]
    host_display = bound_host.decode("utf-8") if isinstance(bound_host, bytes) else str(bound_host)
    print(f"Serving AI demo UI at http://{host_display}:{bound_port} (dir={DEMO_DIR})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
