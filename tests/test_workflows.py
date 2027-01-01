from pathlib import Path

import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def _load(name):
    return yaml.safe_load((WORKFLOWS_DIR / name).read_text())


def _find_step(workflow, predicate):
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if predicate(step):
                return step
    raise AssertionError(f"no matching step found in {workflow.get('name')}")


def test_collector_workflow_is_valid_yaml_with_expected_schedule():
    wf = _load("sebi-collector.yml")
    assert wf["on"]["schedule"] == [{"cron": "30 3 * * 1,3,5"}]
    assert "workflow_dispatch" in wf["on"]


def test_collector_workflow_has_queue_max_concurrency():
    wf = _load("sebi-collector.yml")
    assert wf["concurrency"]["group"] == "ipo-watcher-db-write"
    assert wf["concurrency"]["queue"] == "max"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_collector_workflow_checkout_uses_ref_main():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: s.get("uses", "").startswith("actions/checkout"))
    assert step["with"]["ref"] == "main"


def test_collector_workflow_runs_with_skip_pdf_download_flag():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.run" in s.get("run", ""))
    assert "--skip-pdf-download" in step["run"]


def test_collector_workflow_secret_names_match_config():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.run" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "BREVO_API_KEY", "ALERT_FROM", "ALERT_TO",
        "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")


def test_poller_workflow_is_valid_yaml_with_expected_schedule():
    wf = _load("gmp-poller.yml")
    expected_crons = [
        "30 3 * * 1-5", "15 4 * * 1-5", "1 5 * * 1-5", "45 5 * * 1-5",
        "30 6 * * 1-5", "15 7 * * 1-5", "1 8 * * 1-5", "45 8 * * 1-5",
        "30 9 * * 1-5", "15 10 * * 1-5",
    ]
    assert [c["cron"] for c in wf["on"]["schedule"]] == expected_crons
    assert "workflow_dispatch" in wf["on"]


def test_poller_workflow_has_queue_max_concurrency():
    wf = _load("gmp-poller.yml")
    assert wf["concurrency"]["group"] == "ipo-watcher-db-write"
    assert wf["concurrency"]["queue"] == "max"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_poller_workflow_checkout_uses_ref_main():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: s.get("uses", "").startswith("actions/checkout"))
    assert step["with"]["ref"] == "main"


def test_poller_workflow_does_not_pass_skip_pdf_download_flag():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.gmp_source" in s.get("run", ""))
    assert "--skip-pdf-download" not in step["run"]


def test_poller_workflow_secret_names_match_config():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.gmp_source" in s.get("run", ""))
    env = step.get("env", {})
    assert set(env.keys()) == {
        "BREVO_API_KEY", "ALERT_FROM", "ALERT_TO", "IPO_GURU_API_KEY",
        "WATCH_LINK_SECRET", "WATCH_WORKER_URL",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")


def test_both_workflows_share_the_same_concurrency_group():
    collector = _load("sebi-collector.yml")
    poller = _load("gmp-poller.yml")
    assert collector["concurrency"]["group"] == poller["concurrency"]["group"]


def test_collector_workflow_installs_without_dev_dependencies():
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "uv sync" in s.get("run", ""))
    assert step["run"] == "uv sync --no-dev"


def test_poller_workflow_installs_without_dev_dependencies():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "uv sync" in s.get("run", ""))
    assert step["run"] == "uv sync --no-dev"


def test_collector_workflow_run_step_also_skips_dev_dependencies():
    # `uv run` performs its own implicit sync (including the dev group)
    # regardless of an earlier separate `uv sync --no-dev` step — confirmed
    # live on 2026-11-01, when a manually-triggered run still downloaded
    # scipy/matplotlib/jupyterlab at the "Run the SEBI collector" step.
    wf = _load("sebi-collector.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.run" in s.get("run", ""))
    assert "uv run --no-dev" in step["run"]


def test_poller_workflow_run_step_also_skips_dev_dependencies():
    wf = _load("gmp-poller.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.gmp_source" in s.get("run", ""))
    assert "uv run --no-dev" in step["run"]


def test_collector_workflow_no_longer_commits_a_database_file():
    wf = _load("sebi-collector.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")


def test_poller_workflow_no_longer_commits_a_database_file():
    wf = _load("gmp-poller.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")


def test_watch_requests_workflow_triggers_on_repository_dispatch():
    wf = _load("watch-requests.yml")
    assert wf["on"]["repository_dispatch"]["types"] == ["watch-ipo", "unwatch-ipo", "unsubscribe"]


def test_watch_requests_workflow_triggers_on_unsubscribe():
    wf = _load("watch-requests.yml")
    assert "unsubscribe" in wf["on"]["repository_dispatch"]["types"]


def test_watch_requests_workflow_shares_db_write_concurrency_group():
    wf = _load("watch-requests.yml")
    assert wf["concurrency"]["group"] == "ipo-watcher-db-write"
    assert wf["concurrency"]["queue"] == "max"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_watch_requests_workflow_runs_watch_handler_with_event_args():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.watch_handler" in s.get("run", ""))
    assert '"$EVENT_ACTION"' in step["run"]
    assert '"$COMPANY_ID"' in step["run"]
    assert '"$SUBSCRIBER_ID"' in step["run"]


def test_watch_requests_workflow_passes_payload_via_env_not_inline():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.watch_handler" in s.get("run", ""))
    assert "${{" not in step["run"]
    assert step["env"]["EVENT_ACTION"] == "${{ github.event.action }}"
    assert step["env"]["COMPANY_ID"] == "${{ github.event.client_payload.company_id }}"
    assert step["env"]["SUBSCRIBER_ID"] == "${{ github.event.client_payload.subscriber_id }}"


def test_watch_requests_workflow_no_longer_commits_a_database_file():
    wf = _load("watch-requests.yml")
    for job in wf["jobs"].values():
        for step in job["steps"]:
            assert "Commit and push" not in step.get("name", "")


def test_watch_requests_workflow_secret_names_match_config():
    wf = _load("watch-requests.yml")
    step = _find_step(wf, lambda s: "ipo_watcher.watch_handler" in s.get("run", ""))
    payload_vars = {"EVENT_ACTION", "COMPANY_ID", "SUBSCRIBER_ID"}
    env = {k: v for k, v in step.get("env", {}).items() if k not in payload_vars}
    assert set(env.keys()) == {
        "BREVO_API_KEY", "ALERT_FROM", "ALERT_TO",
        "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_D1_DATABASE_ID", "CLOUDFLARE_API_TOKEN",
    }
    for value in env.values():
        assert value.startswith("${{ secrets.")


def test_no_workflow_env_mentions_resend():
    for name in ("sebi-collector.yml", "gmp-poller.yml", "watch-requests.yml"):
        assert "RESEND_API_KEY" not in (Path(__file__).parent.parent / ".github" / "workflows" / name).read_text()
