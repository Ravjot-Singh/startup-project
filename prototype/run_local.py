"""Run the app on your own computer to try it out. One command, from this prototype/ folder:

    python run_local.py              start it (the first run installs everything and adds sample data)
    python run_local.py --fresh      start over: new sample data (deletes demo.db after asking)
    python run_local.py --port 8001  use another port

It always uses its own database file, demo.db in this folder, and never the DATABASE_URL in .env, so it
can't touch the live data. Everything else comes from .env (made from .env.example on the first run):
the login, business name, TELEGRAM_BOT_TOKEN and WAWEB_ENABLED (the WhatsApp demo number).

While it runs, the scheduler checks every minute, so reminders set for a time go out within a minute.
Stop it with Ctrl+C.
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import venv
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = HERE / "requirements.txt"
DB_FILE = HERE / "demo.db"


def say(text: str) -> None:
    print(f"[run_local] {text}", flush=True)


def ensure_venv() -> None:
    """Create .venv and install the requirements when they changed, then re-run this script inside it."""
    if Path(sys.prefix).resolve() == VENV.resolve():
        return
    if sys.version_info < (3, 11):
        sys.exit("Python 3.11 or newer is needed (python.org/downloads).")
    if not VENV_PYTHON.exists():
        say("Creating .venv (first run only)...")
        venv.create(VENV, with_pip=True)
    stamp = VENV / ".requirements-hash"
    want = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    if not stamp.exists() or stamp.read_text().strip() != want:
        say("Installing the Python packages (first run, or requirements.txt changed)...")
        subprocess.check_call([str(VENV_PYTHON), "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", str(REQUIREMENTS)])
        stamp.write_text(want)
    child = subprocess.Popen([str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]])
    try:
        sys.exit(child.wait())
    except KeyboardInterrupt:  # Ctrl+C reaches both; let the app shut down (and stop the WhatsApp sender) first
        try:
            sys.exit(child.wait(timeout=15))
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            child.kill()
            sys.exit(1)


def ensure_env_file() -> None:
    env_file = HERE / ".env"
    if not env_file.exists():
        shutil.copyfile(HERE / ".env.example", env_file)
        say("Made .env from .env.example. Log in with admin / change-me, or change them in .env.")


def ensure_whatsapp_sender() -> bool:
    """The WhatsApp demo sender needs Node.js and its packages. Returns False (sender off) if Node is missing."""
    node = shutil.which("node")
    if node is None:
        say("WAWEB_ENABLED is on in .env but Node.js isn't installed (nodejs.org, version 20+): "
            "the WhatsApp demo number stays off this time.")
        return False
    if not (HERE / "waweb" / "node_modules").exists():
        say("Installing the WhatsApp demo sender's packages (first run only)...")
        subprocess.check_call("npm ci --no-audit --no-fund", cwd=HERE / "waweb", shell=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the payment reminder app on this computer, with its own demo database.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fresh", action="store_true", help="delete demo.db and start with new sample data")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    args = parser.parse_args()

    ensure_venv()
    ensure_env_file()

    if args.fresh and DB_FILE.exists():
        if input(f"Delete {DB_FILE.name} (all data entered while testing) and start over? [y/N] ").strip().lower() != "y":
            sys.exit("Nothing deleted.")
        DB_FILE.unlink()

    # Set before the app reads its settings: these win over .env (python-dotenv never overrides them).
    url = f"http://127.0.0.1:{args.port}"
    os.environ |= {
        "APP_ENV": "development",
        "DATABASE_URL": f"sqlite:///{DB_FILE.as_posix()}",  # never the live database
        "LOCAL_SCHEDULER": "true",
        "LOCAL_TICK_SECONDS": "60",
        "APP_URL": url,
        "TELEGRAM_MODE": "polling",  # no public address needed
    }
    from dotenv import load_dotenv

    load_dotenv(HERE / ".env")
    if os.getenv("WAWEB_ENABLED", "").strip().lower() in ("1", "true", "yes", "on") and not ensure_whatsapp_sender():
        os.environ["WAWEB_ENABLED"] = "false"

    sys.path.insert(0, str(HERE))
    os.chdir(HERE)
    from app import config
    from app.db import SessionLocal, migrate
    from app.seed import seed_demo, seed_rules

    migrate()
    with SessionLocal() as db:
        seed_rules(db)
        seed_demo(db)  # only adds sample customers and bills to an empty database

    on = [name for name, enabled in (("Telegram", bool(config.TELEGRAM_BOT_TOKEN)),
                                     ("WhatsApp demo number", config.WAWEB_ENABLED),
                                     ("WhatsApp Business (Meta)", config.meta_enabled())) if enabled]
    say(f"Open {url}  (log in as '{config.ADMIN_USERNAME}', password from .env)")
    say(f"Database: {DB_FILE.name}   Sending by: {', '.join(on) if on else 'nothing (test mode: messages are only shown)'}")
    say("Stop with Ctrl+C.")
    if not args.no_browser:
        threading.Timer(2.5, webbrowser.open, [url]).start()

    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
