from unittest.mock import MagicMock

import pytest

from ipo_watcher import config, db, notifier, subscribers, watch_links


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "ALERT_TO", "owner@x.com")
    sent = []
    monkeypatch.setattr(
        notifier, "send_welcome_email", lambda *a, **k: sent.append((a, k)) or notifier.SENT
    )
    return path, sent


def _rename_owner(name="Monson"):
    assert subscribers.main(["--local", "add", name, "owner@x.com"]) == 0


def _rows(path):
    conn = db.connect(path)
    try:
        return db.list_subscribers(conn)
    finally:
        conn.close()


def test_add_creates_subscriber_and_sends_welcome(env, capsys, monkeypatch):
    path, sent = env
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    _rename_owner()
    assert subscribers.main(["--local", "add", "Priya", "f@x.com"]) == 0
    assert "added #" in capsys.readouterr().out
    (args, kw) = sent[0]
    assert args[0] == "f@x.com"
    conn = db.connect(path)
    owner_name = db.get_owner(conn)["name"]
    conn.close()
    assert (args[2] if len(args) > 2 else kw["owner_name"]) == owner_name
    new_id = [r["id"] for r in _rows(path) if r["email"] == "f@x.com"][0]
    unsub = args[3] if len(args) > 3 else kw["unsubscribe_url"]
    assert unsub is not None
    assert unsub == watch_links.build_unsubscribe_url(new_id)


def test_add_refuses_while_owner_name_is_placeholder(env, capsys):
    path, sent = env
    assert subscribers.main(["--local", "add", "P", "f@x.com"]) == 2
    assert "Set your name first" in capsys.readouterr().err
    assert sent == []
    assert [r["email"] for r in _rows(path)] == ["owner@x.com"]


def test_refuses_without_d1_config(env, monkeypatch, capsys):
    for n in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN"):
        monkeypatch.setattr(config, n, "")
    assert subscribers.main(["list"]) == 2
    err = capsys.readouterr().err
    assert "CLOUDFLARE_ACCOUNT_ID" in err and "CLOUDFLARE_D1_DATABASE_ID" in err and "CLOUDFLARE_API_TOKEN" in err


def test_add_rejects_invalid_email(env):
    _, sent = env
    assert subscribers.main(["--local", "add", "P", "not-an-email"]) == 2
    assert sent == []


def test_add_refuses_without_alert_to(env, monkeypatch, capsys):
    _, sent = env
    monkeypatch.setattr(config, "ALERT_TO", "")
    assert subscribers.main(["--local", "add", "P", "f@x.com"]) == 2
    assert "ALERT_TO" in capsys.readouterr().err
    assert sent == []


def test_add_existing_active_updates_name_without_welcome(env, capsys):
    _, sent = env
    assert subscribers.main(["--local", "add", "Monson", "owner@x.com"]) == 0
    assert "updated #" in capsys.readouterr().out
    assert sent == []


def test_add_reactivates_and_sends_welcome(env, capsys):
    _rename_owner()
    subscribers.main(["--local", "add", "P", "f@x.com"])
    subscribers.main(["--local", "remove", "f@x.com"])
    capsys.readouterr()
    _, sent = env
    sent.clear()
    assert subscribers.main(["--local", "add", "P", "f@x.com"]) == 0
    assert "reactivated #" in capsys.readouterr().out
    assert len(sent) == 1


def test_add_reports_welcome_failure_but_keeps_subscriber(env, monkeypatch, capsys):
    path, _ = env
    _rename_owner()
    monkeypatch.setattr(notifier, "send_welcome_email", lambda *a, **k: notifier.TRANSIENT)
    assert subscribers.main(["--local", "add", "P", "f@x.com"]) == 0
    assert "(welcome email failed: transient)" in capsys.readouterr().out
    assert "f@x.com" in [r["email"] for r in _rows(path)]


def test_remove_deactivates(env, capsys):
    path, _ = env
    _rename_owner()
    subscribers.main(["--local", "add", "P", "f@x.com"])
    capsys.readouterr()
    assert subscribers.main(["--local", "remove", "f@x.com"]) == 0
    assert "removed #" in capsys.readouterr().out
    assert [r["active"] for r in _rows(path) if r["email"] == "f@x.com"] == [0]
    assert subscribers.main(["--local", "remove", "f@x.com"]) == 0  # idempotent
    assert subscribers.main(["--local", "remove", "nobody@x.com"]) == 1


def test_list_prints_id_name_email_active(env, capsys):
    _rename_owner()
    subscribers.main(["--local", "add", "Priya", "f@x.com"])
    capsys.readouterr()
    assert subscribers.main(["--local", "list"]) == 0
    out = capsys.readouterr().out
    assert "Priya" in out and "f@x.com" in out and "owner@x.com" in out


def test_invalid_email_never_opens_db(env, monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(subscribers.db, "connect", connect)
    assert subscribers.main(["--local", "add", "P", "not-an-email"]) == 2
    connect.assert_not_called()


@pytest.mark.parametrize("name", ["", "   "])
def test_add_rejects_blank_name(env, monkeypatch, capsys, name):
    connect = MagicMock()
    monkeypatch.setattr(subscribers.db, "connect", connect)
    assert subscribers.main(["--local", "add", name, "f@x.com"]) == 2
    assert "name" in capsys.readouterr().err
    connect.assert_not_called()


def test_remove_owner_warns_and_deactivates(env, capsys):
    path, _ = env
    _rename_owner()
    capsys.readouterr()
    assert subscribers.main(["--local", "remove", "owner@x.com"]) == 0
    err = capsys.readouterr().err
    assert "owner" in err and "runs will report failure" in err and 'add "Your Name"' in err
    assert [r["active"] for r in _rows(path) if r["email"] == "owner@x.com"] == [0]
