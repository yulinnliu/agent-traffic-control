"""The files that reach outside the workspace: the plugin manifests, the issue form and the workflows' triggers."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHECKOUT = Path(__file__).resolve().parents[3]
PLUGIN = CHECKOUT / ".claude-plugin"


def manifest(name: str) -> dict:
    return json.loads((PLUGIN / name).read_text(encoding="utf-8"))


def workflow(name: str) -> tuple[dict, dict]:
    """The workflow's document and its triggers: PyYAML reads the bare key ``on`` as the boolean True."""
    document = yaml.safe_load((CHECKOUT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    return document, document[True]


def test_the_plugin_lists_exactly_the_hami_skills():
    names = sorted(path.name for path in (CHECKOUT / "shared" / "skills").iterdir()
                   if path.is_dir() and path.name.startswith("hami-"))
    assert names
    assert manifest("plugin.json")["skills"] == [f"./.claude/skills/{name}" for name in names]
    for name in names:
        assert (CHECKOUT / ".claude" / "skills" / name / "SKILL.md").is_file(), name


def test_the_marketplace_names_the_one_plugin_at_the_root():
    marketplace, plugin = manifest("marketplace.json"), manifest("plugin.json")
    [entry] = marketplace["plugins"]
    assert entry["source"] == "./"
    assert entry["name"] == plugin["name"]
    for document in (marketplace, entry, plugin):
        assert "version" not in document


def test_the_root_holds_no_default_plugin_directory():
    for name in ("skills", "commands", "agents", "hooks"):
        assert not (CHECKOUT / name).exists(), name


def test_the_issue_form_and_chooser_parse():
    templates = CHECKOUT / ".github" / "ISSUE_TEMPLATE"
    form = yaml.safe_load((templates / "failure.yml").read_text(encoding="utf-8"))
    assert form["name"] and form["description"]
    required = [field["id"] for field in form["body"] if field.get("validations", {}).get("required")]
    assert required == ["observed", "expected", "versions"]
    chooser = yaml.safe_load((templates / "config.yml").read_text(encoding="utf-8"))
    assert chooser["blank_issues_enabled"] is False


def test_a_pull_request_run_validates_and_never_releases():
    document, triggers = workflow("validate.yml")
    assert "pull_request" in triggers
    assert document["permissions"] == {"contents": "read"}
    assert "github.ref_type == 'tag'" in document["jobs"]["release-build"]["if"]
    assert document["jobs"]["release-draft"]["needs"] == "release-build"
