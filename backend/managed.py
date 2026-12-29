"""Local Uvicorn lifecycle tied to the VS Code extension host's input pipe."""
import os
import sys
import threading
from pathlib import Path

import uvicorn


def run():
    # Isolated mode omits cwd. Only load the backend installed with this entry point.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    server = uvicorn.Server(uvicorn.Config(
        "backend.main:app", host="127.0.0.1", port=8765, access_log=False,
    ))

    def watch_parent():
        try:
            while os.read(0, 1):
                pass
        finally:
            server.should_exit = True

    threading.Thread(target=watch_parent, daemon=True).start()
    server.run()


if __name__ == "__main__":
    run()
