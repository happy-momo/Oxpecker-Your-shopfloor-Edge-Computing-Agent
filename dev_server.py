"""Development entry: uvicorn with auto-reload for the Oxpecker backend.

Usage (from the repo root, venv activated):
    .venv\\Scripts\\python.exe dev_server.py

- watches oxpecker/** for changes and restarts the app on save
- uses config.dev.json (demo mode + PIN 1234 + workspace-dev)
- binds 127.0.0.1:8000; the Vite dev server (hmi/, port 5173) proxies
  /api and /stream here
"""

import os
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent


def _create_dev_app():
    """Zero-arg factory so uvicorn can import the app target as a string."""
    # demo=None keeps the run-demo flag off; the config file itself is demo=true
    return __import__("oxpecker.server.app", fromlist=["create_app"]).create_app(
        ROOT / "config.dev.json", demo=None)


if __name__ == "__main__":
    os.environ.setdefault("OXPECKER_DEV", "1")
    uvicorn.run(
        "dev_server:_create_dev_app",
        factory=True,
        host="127.0.0.1",
        port=8000,
        reload=True,
        reload_dirs=[str(ROOT / "oxpecker")],
        reload_delay=0.5,
    )
