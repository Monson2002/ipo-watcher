from ipo_watcher import config


def test_env_treats_empty_string_as_unset(monkeypatch):
    monkeypatch.setenv("TEST_ENV_VAR_EMPTY", "")
    assert config._env("TEST_ENV_VAR_EMPTY", "fallback") == "fallback"


def test_env_returns_real_value_when_set(monkeypatch):
    monkeypatch.setenv("TEST_ENV_VAR_REAL", "value")
    assert config._env("TEST_ENV_VAR_REAL", "fallback") == "value"


def test_env_returns_default_when_truly_unset(monkeypatch):
    monkeypatch.delenv("TEST_ENV_VAR_UNSET", raising=False)
    assert config._env("TEST_ENV_VAR_UNSET") == ""


def test_alert_from_defaults_to_resend_onboarding_address(monkeypatch):
    # Set (not delete) to "": load_dotenv() never overrides an already-present
    # var, even an empty one, so this survives config.py's own load_dotenv()
    # call on reload — delenv alone would let a real local .env file's
    # ALERT_FROM get re-sourced right back in.
    monkeypatch.setenv("ALERT_FROM", "")
    import importlib
    importlib.reload(config)
    assert config.ALERT_FROM == "onboarding@resend.dev"


def test_gmp_movement_threshold_defaults_to_3_0(monkeypatch):
    monkeypatch.setenv("GMP_MOVEMENT_THRESHOLD", "")
    import importlib
    importlib.reload(config)
    assert config.GMP_MOVEMENT_THRESHOLD == 3.0


def test_gmp_movement_threshold_reads_real_override(monkeypatch):
    monkeypatch.setenv("GMP_MOVEMENT_THRESHOLD", "2.5")
    import importlib
    importlib.reload(config)
    assert config.GMP_MOVEMENT_THRESHOLD == 2.5


def test_watch_link_secret_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("WATCH_LINK_SECRET", "")
    import importlib
    importlib.reload(config)
    assert config.WATCH_LINK_SECRET == ""


def test_watch_link_secret_reads_real_value(monkeypatch):
    monkeypatch.setenv("WATCH_LINK_SECRET", "test-secret-value")
    import importlib
    importlib.reload(config)
    assert config.WATCH_LINK_SECRET == "test-secret-value"


def test_watch_worker_url_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("WATCH_WORKER_URL", "")
    import importlib
    importlib.reload(config)
    assert config.WATCH_WORKER_URL == ""


def test_cloudflare_account_id_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_ACCOUNT_ID == ""
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_cloudflare_account_id_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct-123")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_ACCOUNT_ID == "acct-123"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_cloudflare_d1_database_id_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_D1_DATABASE_ID", "")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_D1_DATABASE_ID == ""
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_cloudflare_d1_database_id_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_D1_DATABASE_ID", "db-456")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_D1_DATABASE_ID == "db-456"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_cloudflare_api_token_defaults_to_empty_string(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_API_TOKEN == ""
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_cloudflare_api_token_reads_real_value(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-789")
    import importlib
    importlib.reload(config)
    try:
        assert config.CLOUDFLARE_API_TOKEN == "tok-789"
    finally:
        monkeypatch.undo()
        importlib.reload(config)
