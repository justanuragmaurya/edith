"""Start EDITH Core (port 8000) and Web Dashboard (port 5173) together for local development."""

from __future__ import annotations

import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    procs: list[subprocess.Popen[bytes]] = []
    try:
        core_proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "core.app:app", "--host", "127.0.0.1", "--port", "8000", "--reload"],
            cwd=str(ROOT),
        )
        procs.append(core_proc)

        web_dir = ROOT / "web"
        if (web_dir / "node_modules").exists():
            web_proc = subprocess.Popen(["npm", "run", "dev"], cwd=str(web_dir))
            procs.append(web_proc)
        else:
            print("Note: run `npm install` inside web/ to start the React dashboard.")

        print("EDITH MVP running -> Core: http://127.0.0.1:8000  |  Web: http://127.0.0.1:5173")
        for p in procs:
            p.wait()
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)


if __name__ == "__main__":
    main()
