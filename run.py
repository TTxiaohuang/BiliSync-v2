"""One-command launcher for BiliSync v2 (localhost only)."""
from __future__ import annotations

import threading
import time
import webbrowser

import uvicorn

from app.config import HOST, PORT


def _open_browser_soon() -> None:
    time.sleep(1.0)
    webbrowser.open(f"http://{HOST}:{PORT}")


def main() -> None:
    threading.Thread(target=_open_browser_soon, daemon=True).start()
    uvicorn.run("app.main:app", host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
