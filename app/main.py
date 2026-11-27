"""Desktop & web entry point for JM Lens."""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

from app.jm.client import ensure_ascii_ca_bundle
from app.paths import get_data_dir, get_web_dir
from app.server import create_app

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_STDIO_HANDLE = None


def _ensure_stdio() -> None:
    """Ensure sys.stdout / sys.stderr are writable even under PyInstaller --windowed."""
    global _STDIO_HANDLE
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        log_path = get_data_dir() / "app.log"
        _STDIO_HANDLE = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        _STDIO_HANDLE = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = _STDIO_HANDLE
    if sys.stderr is None:
        sys.stderr = _STDIO_HANDLE


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(base_url: str, timeout_sec: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with _NO_PROXY_OPENER.open(f"{base_url}/api/health", timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.08)
    return False


def _start_uvicorn_thread(port: int) -> tuple[uvicorn.Server, threading.Thread]:
    app = create_app()
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="jm-lens-uvicorn", daemon=True)
    thread.start()
    return server, thread


def run_startup_check(port: int = 0, marker_file: str | None = None) -> int:
    """Start backend briefly, verify /api/health and /, ensure data/ dir exists, and exit."""
    _ensure_stdio()
    data_dir = get_data_dir()
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    try:
        ensure_ascii_ca_bundle()
        chosen_port = port or _find_free_port()
        base_url = f"http://127.0.0.1:{chosen_port}"
        server, thread = _start_uvicorn_thread(chosen_port)
        if not _wait_for_server(base_url, timeout_sec=10.0):
            raise RuntimeError("server did not become healthy within 10s")
        with _NO_PROXY_OPENER.open(f"{base_url}/api/health", timeout=3.0) as hresp:
            health_body = hresp.read().decode("utf-8", errors="replace")
        with _NO_PROXY_OPENER.open(f"{base_url}/", timeout=3.0) as wresp:
            html_ok = wresp.status == 200 and "JM Lens" in wresp.read().decode("utf-8", errors="replace")
        if not html_ok or not data_dir.is_dir():
            raise RuntimeError("static index or data dir check failed")
        from rapidocr_onnxruntime import RapidOCR

        RapidOCR()
        if marker_file:
            Path(marker_file).write_text(
                f"OK\nport={chosen_port}\ndata={data_dir}\n{health_body}\n",
                encoding="utf-8",
            )
        print("OK")
        return 0
    except Exception:
        tb = traceback.format_exc()
        try:
            with open(data_dir / "app.log", "a", encoding="utf-8") as logf:
                logf.write(f"[check-startup error]\n{tb}\n")
        except OSError:
            pass
        if marker_file:
            try:
                Path(marker_file).write_text(f"FAILED\n{tb}\n", encoding="utf-8")
            except OSError:
                pass
        print(f"FAILED:\n{tb}", file=sys.stderr)
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=3.0)


def main(argv: list[str] | None = None) -> int:
    _ensure_stdio()
    parser = argparse.ArgumentParser(description="JM Lens — 禁漫识图搜本工具")
    parser.add_argument("--web", action="store_true", help="在系统默认浏览器中打开而不是桌面窗口")
    parser.add_argument("--port", type=int, default=0, help="指定本地 HTTP 端口 (0 为自动分配)")
    parser.add_argument("--check-startup", action="store_true", help="启动自检并退出")
    parser.add_argument("--check-startup-file", type=str, default=None, help="将自检结果写入指定文件")
    args = parser.parse_args(argv)

    if args.check_startup:
        return run_startup_check(port=args.port, marker_file=args.check_startup_file)

    ensure_ascii_ca_bundle()
    get_data_dir()
    _ = get_web_dir()

    port = args.port or _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    server, thread = _start_uvicorn_thread(port)

    if not _wait_for_server(base_url, timeout_sec=12.0):
        server.should_exit = True
        thread.join(timeout=2.0)
        return 1

    if args.web:
        webbrowser.open(base_url)
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
            thread.join(timeout=3.0)
        return 0

    try:
        import webview  # type: ignore

        window = webview.create_window(
            title="JM Lens — 禁漫识图搜本",
            url=base_url,
            width=1380,
            height=880,
            min_size=(1040, 680),
            background_color="#090a0f",
            text_select=True,
        )
        if window is not None:
            def _on_closed() -> None:
                server.should_exit = True

            window.events.closed += _on_closed
        webview.start(gui="edgechromium")
    except Exception:
        # Graceful fallback if WebView2 runtime is unavailable
        webbrowser.open(base_url)
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
