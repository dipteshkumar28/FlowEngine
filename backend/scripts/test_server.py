import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

COMMANDS = [
    (
        "uvicorn",
        "app.main:app",
        "--port",
        os.getenv("FLOWENGINE_TEST_API_PORT", "8100"),
        "--no-access-log",
    ),
    ("app.outbox",),
    ("app.scheduler",),
    ("app.recovery",),
    ("app.workers",),
    ("app.workers",),
]


def main():
    stopping = False
    children = []

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        for command in COMMANDS:
            children.append(subprocess.Popen([sys.executable, "-m", *command], cwd=BACKEND))
        while not stopping:
            for child in children:
                result = child.poll()
                if result is not None:
                    return result or 1
            time.sleep(0.2)
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=6)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
