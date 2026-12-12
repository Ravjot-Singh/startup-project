"""Starts the unofficial WhatsApp program (prototype/waweb) together with the app, on a computer.

Online it runs as its own service instead (render.yaml), and WAWEB_AUTOSTART is off.
"""

import logging
import os
import shutil
import subprocess
import threading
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


class Sidecar:
    def __init__(self):
        self.proc: subprocess.Popen | None = None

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
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP") else 0
        # PORT is this app's own port (set by hosts and dev tools); the sender must use WAWEB_URL's port instead
        env = {k: v for k, v in os.environ.items() if k != "PORT"}
        env |= {"WAWEB_URL": config.WAWEB_URL, "APP_URL": config.APP_URL, "WAWEB_SECRET": config.WAWEB_SECRET}
        self.proc = subprocess.Popen([node, "index.js"], cwd=WAWEB_DIR, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, creationflags=flags, env=env)
        threading.Thread(target=_pipe_logs, args=(self.proc,), name="waweb-logs", daemon=True).start()
        log.info("WhatsApp demo sender started (pid %s)", self.proc.pid)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
