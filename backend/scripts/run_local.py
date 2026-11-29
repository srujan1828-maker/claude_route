"""Single-command local runner for WebChat Bridge (mock, ChatGPT, or Gemini)."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
FRONTEND_DIR = REPO_ROOT / "frontend"


def _wait_http_ok(url: str, timeout_s: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if 200 <= resp.status < 500:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    return False


def _ensure_frontend_env() -> None:
    env_local = FRONTEND_DIR / ".env.local"
    env_example = FRONTEND_DIR / ".env.example"
    if not env_local.exists() and env_example.exists():
        shutil.copyfile(env_example, env_local)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run WebChat Bridge locally against mock, ChatGPT, or Gemini."
    )
    parser.add_argument(
        "--site",
        choices=["mock", "chatgpt", "gemini"],
        default="mock",
        help="Target webchat profile (default: mock).",
    )
    parser.add_argument(
        "--driver",
        choices=["playwright", "extension"],
        default="playwright",
        help="Browser driver mode: playwright (bundled Chromium) or extension (Chrome extension).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Backend uvicorn port (default: 8000).",
    )
    parser.add_argument(
        "--mock-port",
        type=int,
        default=8099,
        help="Mock chat server port when --site mock (default: 8099).",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=BACKEND_DIR / "data",
        help="Local persistent data directory (default: backend/data).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium headless (default: headless for mock, headed for chatgpt/gemini).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Force Chromium visible window (useful for manual login).",
    )
    parser.add_argument(
        "--with-frontend",
        action="store_true",
        help="Also start the Next.js dashboard on http://localhost:3000.",
    )
    args = parser.parse_args()

    headless = args.headless or (args.site == "mock" and not args.headed)
    if args.headed:
        headless = False

    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env["DATA_DIR"] = str(data_dir)
    env["HOST"] = "127.0.0.1"
    env["PORT"] = str(args.port)
    env["PUBLIC_BASE_URL"] = f"http://localhost:{args.port}"
    env["HEADLESS"] = "true" if headless else "false"
    env["DRIVER_MODE"] = args.driver
    env["TARGET_SITE"] = args.site
    env["MOCK_MODE"] = "true" if args.site == "mock" else "false"
    env["MOCK_SITE_URL"] = f"http://127.0.0.1:{args.mock_port}"

    procs: list[subprocess.Popen[bytes]] = []
    try:
        if args.site == "mock":
            mock_cmd = [
                sys.executable,
                str(BACKEND_DIR / "scripts" / "mock_chat_site.py"),
                "--host",
                "127.0.0.1",
                "--port",
                str(args.mock_port),
            ]
            procs.append(subprocess.Popen(mock_cmd, cwd=str(BACKEND_DIR), env=env))
            if not _wait_http_ok(f"http://127.0.0.1:{args.mock_port}/healthz", timeout_s=15.0):
                raise RuntimeError("Mock chat site failed to start on time.")

        backend_cmd = [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
        ]
        procs.append(subprocess.Popen(backend_cmd, cwd=str(BACKEND_DIR), env=env))
        if not _wait_http_ok(f"http://127.0.0.1:{args.port}/healthz", timeout_s=20.0):
            raise RuntimeError("Backend server failed to become healthy.")

        if args.with_frontend:
            _ensure_frontend_env()
            npm_bin = shutil.which("npm") or "npm"
            fe_env = os.environ.copy()
            fe_env.setdefault("BACKEND_URL", f"http://127.0.0.1:{args.port}")
            procs.append(
                subprocess.Popen(
                    [npm_bin, "run", "dev"],
                    cwd=str(FRONTEND_DIR),
                    env=fe_env,
                )
            )

        print(
            f"WebChat Bridge running locally on http://127.0.0.1:{args.port} "
            f"(site={args.site}, driver={args.driver})"
        )
        if args.driver == "extension":
            print(
                "Load the Chrome extension from extension/ in chrome://extensions "
                "and click Connect in the extension popup."
            )
        if args.with_frontend:
            print("Frontend dashboard starting on http://localhost:3000")
        print("Press Ctrl+C to stop.")

        while True:
            for proc in procs:
                code = proc.poll()
                if code is not None:
                    return code
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        for proc in reversed(procs):
            if proc.poll() is None:
                try:
                    if os.name == "nt":
                        proc.terminate()
                    else:
                        proc.send_signal(signal.SIGTERM)
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
