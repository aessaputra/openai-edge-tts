import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_yaml(path):
    return yaml.safe_load((ROOT / path).read_text())


def test_dependabot_updates_python_docker_and_github_actions_weekly():
    config = load_yaml(".github/dependabot.yml")

    ecosystems = {item["package-ecosystem"]: item for item in config["updates"]}

    assert set(ecosystems) == {"pip", "docker", "github-actions"}
    assert all(item["schedule"]["interval"] == "weekly" for item in ecosystems.values())
    assert ecosystems["docker"]["directory"] == "/"


def test_dependabot_auto_merge_is_limited_to_minor_and_patch_updates():
    workflow = load_yaml(".github/workflows/auto-merge.yml")
    job = workflow["jobs"]["enable-auto-merge"]
    metadata, merge = job["steps"]

    assert job["if"] == "github.actor == 'dependabot[bot]'"
    assert metadata["uses"] == "dependabot/fetch-metadata@v2"
    assert metadata["id"] == "metadata"
    assert merge["if"] == (
        "steps.metadata.outputs.update-type == 'version-update:semver-minor'"
        " || steps.metadata.outputs.update-type == 'version-update:semver-patch'"
    )
    assert merge["run"] == 'gh pr merge --auto --squash "$PR_URL"'
    assert merge["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert workflow["permissions"] == {"pull-requests": "write"}


def test_validate_workflow_lints_tests_too():
    workflow = load_yaml(".github/workflows/validate.yml")
    validate = next(
        step for step in workflow["jobs"]["validate"]["steps"]
        if step.get("name") == "Validate"
    )

    assert "ruff check app/ tests/" in validate["run"]


def test_coolify_compose_passes_request_and_ffmpeg_limits():
    compose = load_yaml("docker-compose.coolify.yml")
    environment = compose["services"]["app"]["environment"]

    assert "MAX_CONTENT_LENGTH=${MAX_CONTENT_LENGTH:-1048576}" in environment
    assert "FFMPEG_TIMEOUT_SECONDS=${FFMPEG_TIMEOUT_SECONDS:-60}" in environment


def test_pull_request_gate_runs_tests_and_builds_image_without_publishing():
    workflow = load_yaml(".github/workflows/ci-cd.yml")
    validate_workflow = load_yaml(".github/workflows/validate.yml")

    triggers = workflow.get("on", workflow.get(True, {}))
    assert "main" in triggers["pull_request"]["branches"]
    assert workflow["jobs"]["build-pr"]["if"] == "github.event_name == 'pull_request'"
    assert workflow["jobs"]["build-pr"]["needs"] == "validate"
    assert workflow["jobs"]["validate"]["uses"] == "./.github/workflows/validate.yml"

    validate = next(
        step for step in validate_workflow["jobs"]["validate"]["steps"]
        if step.get("name") == "Validate"
    )
    assert "pytest -q --cov=app" in validate["run"]
    coverage = next(
        step for step in validate_workflow["jobs"]["validate"]["steps"]
        if step.get("name") == "Upload coverage"
    )
    assert "${{ github.run_id }}-${{ github.run_attempt }}" in coverage["with"]["name"]
    build = next(
        step for step in workflow["jobs"]["build-pr"]["steps"]
        if step.get("name") == "Build"
    )
    assert build["uses"] == "docker/build-push-action@v7"
    assert build["with"]["push"] is False


def test_container_smoke_test_checks_docs_and_openapi():
    workflow = load_yaml(".github/workflows/ci-cd.yml")
    smoke = next(
        step for step in workflow["jobs"]["build-pr"]["steps"]
        if step.get("name") == "Smoke test"
    )

    assert "/health" in smoke["run"]
    assert "/openapi.json" in smoke["run"]
    assert "grep -qi swagger" in smoke["run"]


def test_health_check_runs_only_where_deploy_runs():
    workflow = load_yaml(".github/workflows/ci-cd.yml")
    steps = {step.get("name"): step for step in workflow["jobs"]["publish"]["steps"]}

    health = steps["Verify deployment health"]
    assert "scripts/verify_health.sh" in health["run"]
    assert health["if"] == steps["Trigger Coolify deploy"]["if"]


def test_health_script_retries_then_fails_on_bad_response(tmp_path):
    result = _run_health(tmp_path, "not json", attempts="2")

    assert result.returncode == 1
    assert "attempt 1/2" in result.stdout
    assert "attempt 2/2" in result.stdout


def _stub_curl(tmp_path, response):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    curl = stub_dir / "curl"
    curl.write_text('#!/usr/bin/env bash\nprintf \'%s\' "$STUB_RESPONSE"\n')
    curl.chmod(0o755)
    return stub_dir


def _run_health(tmp_path, response, attempts="1"):
    stub_dir = _stub_curl(tmp_path, response)
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_RESPONSE": response,
    }
    return subprocess.run(
        [str(ROOT / "scripts/verify_health.sh"), "http://example.test/health", attempts, "0"],
        capture_output=True,
        text=True,
        env=env,
    )


def test_health_script_passes_on_ok_status(tmp_path):
    result = _run_health(tmp_path, '{"status": "ok"}')

    assert result.returncode == 0
    assert "healthy" in result.stdout


def test_health_script_fails_on_unexpected_status(tmp_path):
    result = _run_health(tmp_path, '{"status": "booting"}')

    assert result.returncode == 1
    assert "health check failed" in result.stderr


def test_health_script_default_retry_count_is_60(tmp_path):
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    curl = stub_dir / "curl"
    curl.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$STUB_RESPONSE"\n')
    curl.chmod(0o755)
    sleep = stub_dir / "sleep"
    sleep.write_text('#!/usr/bin/env bash\necho sleep >> "$SLEEP_LOG"\n')
    sleep.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_RESPONSE": '{"status": "booting"}',
        "SLEEP_LOG": str(tmp_path / "sleep.log"),
    }

    result = subprocess.run(
        [str(ROOT / "scripts/verify_health.sh"), "http://example.test/health"],
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    assert result.stdout.count("waiting for healthy response") == 60
    assert len((tmp_path / "sleep.log").read_text().splitlines()) == 60
