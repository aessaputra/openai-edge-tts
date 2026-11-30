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


def test_pull_request_gate_runs_tests_and_builds_image_without_publishing():
    workflow = load_yaml(".github/workflows/ci-cd.yml")

    triggers = workflow.get("on", workflow.get(True, {}))
    assert "main" in triggers["pull_request"]["branches"]
    assert workflow["jobs"]["build-pr"]["if"] == "github.event_name == 'pull_request'"
    validate = next(
        step for step in workflow["jobs"]["build-pr"]["steps"]
        if step.get("name") == "Validate"
    )
    assert "pytest -q --cov=app" in validate["run"]
    build = next(
        step for step in workflow["jobs"]["build-pr"]["steps"]
        if step.get("name") == "Build"
    )
    assert build["uses"] == "docker/build-push-action@v7"
    assert build["with"]["push"] is False
