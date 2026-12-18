"""Stdlib-only HTTP server for the runnable Meta-Lens demo platform.

Run:
    python -m serve.platform.app --port 8765
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from semantic.compiler import CompileError
from serve.platform import core
from serve.platform.page import PAGE


class Handler(BaseHTTPRequestHandler):
    db_path: Path = core.SAMPLE_DB
    ledger_path: Path = core.DEFAULT_LEDGER
    page: str = PAGE
    verbose: bool = False
    server_version = "MetaLensPlatform/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self, "verbose", False):
            super().log_message(fmt, *args)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length", "0")
        try:
            length = int(length_raw)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length > core.MAX_BODY_BYTES:
            raise OverflowError("request body too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON body must be an object")
        return payload

    def _error(self, status: int, message: str, kind: str = "bad_request") -> None:
        self._send_json(status, {"ok": False, "error": message, "kind": kind})

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send_html(200, self.page)
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        try:
            if path == "/api/health":
                self._send_json(200, {
                    "ok": True,
                    "database": str(self.db_path),
                    "database_exists": self.db_path.exists(),
                })
            elif path == "/api/meta":
                self._send_json(200, core.collect_meta(self.db_path))
            elif path == "/api/evidence":
                self._send_json(200, {"evidence": core.collect_evidence()})
            elif path == "/api/reconcile":
                self._send_json(200, core.run_reconcile(self.db_path))
            elif path == "/api/performance":
                self._send_json(200, {"performance": core._performance()})
            else:
                self._error(404, f"route not found: {path}", "not_found")
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"{type(exc).__name__}: {exc}", "server_error")

    def do_POST(self) -> None:  # noqa: N802
        path = urllib.parse.urlsplit(self.path).path
        routes = {"/api/query", "/api/contract", "/api/workflow"}
        if path not in routes:
            self._error(404, f"route not found: {path}", "not_found")
            return
        try:
            payload = self._read_json()
        except OverflowError as exc:
            self._error(413, str(exc), "payload_too_large")
            return
        except ValueError as exc:
            self._error(400, str(exc), "invalid_request")
            return
        try:
            if path == "/api/query":
                result = core.run_query(
                    self.db_path,
                    str(payload.get("domain", "")),
                    payload.get("query"),
                    dialect=str(payload.get("dialect", "duckdb")),
                    ledger_path=self.ledger_path,
                )
            elif path == "/api/contract":
                result = core.run_contract_scenario(str(payload.get("scenario", "")))
            else:
                result = core.run_workflow(
                    self.db_path,
                    str(payload.get("preset", "")),
                    ledger_path=self.ledger_path,
                )
            self._send_json(200, result)
        except (ValueError, KeyError, CompileError) as exc:
            self._error(400, f"{type(exc).__name__}: {exc}", "invalid_request")
        except Exception as exc:  # noqa: BLE001
            self._error(500, f"{type(exc).__name__}: {exc}", "server_error")


class PlatformServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
    page: str | None = None,
    verbose: bool = False,
) -> PlatformServer:
    configured = type("ConfiguredHandler", (Handler,), {
        "db_path": Path(db_path or core.SAMPLE_DB),
        "ledger_path": Path(ledger_path or core.DEFAULT_LEDGER),
        "page": page if page is not None else PAGE,
        "verbose": verbose,
    })
    return PlatformServer((host, port), configured)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=core.SAMPLE_DB)
    parser.add_argument("--ledger", type=Path, default=core.DEFAULT_LEDGER)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if not args.db.exists():
        print(f"sample database not found: {args.db}\nRun: python scripts/build_metricflow_sample.py", file=sys.stderr)
        raise SystemExit(2)
    server = make_server(args.host, args.port, args.db, args.ledger, verbose=args.verbose)
    print(f"Meta-Lens platform: http://{args.host}:{args.port}  (db={args.db})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
