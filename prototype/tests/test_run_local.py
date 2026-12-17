"""run_local.py: the settings a local run starts with."""

import run_local


def test_whatsapp_demo_number_is_on_by_default():
    env = run_local.local_env("http://127.0.0.1:8000")
    assert env["WAWEB_ENABLED"] == "true"


def test_no_whatsapp_turns_it_off():
    env = run_local.local_env("http://127.0.0.1:8000", whatsapp=False)
    assert env["WAWEB_ENABLED"] == "false"


def test_local_run_always_uses_the_demo_database():
    for whatsapp in (True, False):
        env = run_local.local_env("http://127.0.0.1:8001", whatsapp=whatsapp)
        assert env["DATABASE_URL"] == f"sqlite:///{run_local.DB_FILE.as_posix()}"
        assert env["APP_ENV"] == "development"
        assert env["APP_URL"] == "http://127.0.0.1:8001"
