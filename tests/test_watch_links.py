from ipo_watcher import watch_links


def test_build_watch_url_includes_company_id_and_signature(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    url = watch_links.build_watch_url(42, 7)
    assert url.startswith("https://example.workers.dev/watch?company_id=42&subscriber_id=7&sig=")


def test_build_unwatch_url_uses_unwatch_path(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    url = watch_links.build_unwatch_url(42, 7)
    assert url.startswith("https://example.workers.dev/unwatch?company_id=42&subscriber_id=7&sig=")


def test_watch_and_unwatch_signatures_differ_for_the_same_company(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    watch_sig = watch_links.build_watch_url(42, 7).split("sig=")[1]
    unwatch_sig = watch_links.build_unwatch_url(42, 7).split("sig=")[1]
    assert watch_sig != unwatch_sig


def test_different_secrets_produce_different_signatures(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "secret-a")
    sig_a = watch_links.build_watch_url(42, 7).split("sig=")[1]
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "secret-b")
    sig_b = watch_links.build_watch_url(42, 7).split("sig=")[1]
    assert sig_a != sig_b


def test_build_watch_url_returns_none_when_secret_missing(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    assert watch_links.build_watch_url(42, 7) is None


def test_build_watch_url_returns_none_when_worker_url_missing(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "")
    assert watch_links.build_watch_url(42, 7) is None


def test_build_unwatch_url_returns_none_when_config_missing(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "")
    assert watch_links.build_unwatch_url(42, 7) is None


def test_build_watch_url_strips_trailing_slash_from_worker_url(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev/")
    url = watch_links.build_watch_url(42, 7)
    assert url.startswith("https://example.workers.dev/watch?company_id=42&subscriber_id=7&sig=")
    assert "//watch" not in url


def test_watch_signature_matches_pinned_vector(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    assert watch_links.build_watch_url(42, 7).endswith("company_id=42&subscriber_id=7&sig=6f93b0a5214a3abf")


def test_unsubscribe_url_matches_pinned_vector(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev/")
    url = watch_links.build_unsubscribe_url(7)
    assert url == "https://example.workers.dev/unsubscribe?subscriber_id=7&sig=abcfe65238ceb9d2"


def test_unsubscribe_url_none_when_config_missing(monkeypatch):
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "https://example.workers.dev")
    assert watch_links.build_unsubscribe_url(7) is None
    monkeypatch.setattr(watch_links.config, "WATCH_LINK_SECRET", "test-secret")
    monkeypatch.setattr(watch_links.config, "WATCH_WORKER_URL", "")
    assert watch_links.build_unsubscribe_url(7) is None
