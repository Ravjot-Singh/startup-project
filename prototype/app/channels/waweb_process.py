"""Starts the unofficial WhatsApp program (prototype/waweb) together with the app, and stops it with the app.

On a computer and online alike: online it runs in the same container (prototype/Dockerfile) and keeps its login
in this app's database (config.WAWEB_STORE).
"""

import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx

from app import config

log = logging.getLogger("reminders.waweb")

WAWEB_DIR = Path(__file__).resolve().parent.parent.parent / "waweb"


def already_running() -> bool:
    try:
        return httpx.get(f"{config.WAWEB_URL}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _pipe_logs(proc: subprocess.Popen) -> None:
    for line in iter(proc.stdout.readline, b""):
        text = line.decode("utf-8", "replace").rstrip()
        if text:
            log.info("[waweb] %s", text)


# Only these reach the sender (not the bot token, the database URL or the payment keys). The rest are what
# Node itself needs to run on Windows, macOS and Linux.
SENDER_VARS = ("WAWEB_HARD_DAILY_CAP", "WAWEB_LOG_LEVEL", "WAWEB_BAILEYS_LOG_LEVEL", "TIMEZONE")
SYSTEM_VARS = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "HOME",
               "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS")
RESTARTS_PER_HOUR = 5


def sender_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in SYSTEM_VARS + SENDER_VARS}
    # WAWEB_SKIP_ENV_FILE: the sender doesn't read .env itself (it would find every secret there)
    return env | {"WAWEB_URL": config.WAWEB_URL, "APP_URL": config.WAWEB_CALLBACK_URL, "WAWEB_SECRET": config.WAWEB_SECRET,
                  "WAWEB_STORE": config.WAWEB_STORE, "WAWEB_SKIP_ENV_FILE": "1"}


class Sidecar:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._stopping = threading.Event()
        self._restarts: list[float] = []

    def start(self) -> None:
        if already_running():
            log.info("WhatsApp demo sender already running at %s", config.WAWEB_URL)
            return
        node = shutil.which("node")
        if not node:
            log.warning("WhatsApp demo sender not started: Node.js is not installed (https://nodejs.org)")
            return
        if not (WAWEB_DIR / "node_modules").exists():
            log.warning("WhatsApp demo sender not started: run  npm install  in %s first", WAWEB_DIR)
            return
        self._node = node
        self._launch()
        threading.Thread(target=self._watch, name="waweb-watch", daemon=True).start()

    def _launch(self) -> None:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0
        self.proc = subprocess.Popen([self._node, "index.js"], cwd=WAWEB_DIR, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, creationflags=flags, env=sender_env())
        threading.Thread(target=_pipe_logs, args=(self.proc,), name="waweb-logs", daemon=True).start()
        log.info("WhatsApp demo sender started (pid %s)", self.proc.pid)

    def _watch(self) -> None:
        """Start it again if it stops by itself (at most a few times an hour, so a crash loop can't spin)."""
        while not self._stopping.wait(5):
            proc = self.proc
            if proc is None or proc.poll() is None:
                continue
            now = time.monotonic()
            self._restarts = [t for t in self._restarts if now - t < 3600]
            if len(self._restarts) >= RESTARTS_PER_HOUR:
                log.error("WhatsApp demo sender keeps stopping (exit code %s): not restarting it again this hour", proc.returncode)
                self._stopping.wait(600)
                continue
            self._restarts.append(now)
            log.warning("WhatsApp demo sender stopped (exit code %s): starting it again", proc.returncode)
            self._launch()

    def stop(self) -> None:
        self._stopping.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
