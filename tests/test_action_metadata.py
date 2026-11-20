"""`action.yml`, the composite action of ADR 0012 D3, against the module it runs.

Durable spec: docs/specs/pull-request-comment.md. The metadata and `auto_bi/github_action.py`
name the same inputs, defaults and outputs; an input reaches the module as an environment
variable and is never expanded into the script; the action it uses is pinned to the commit
the project's own CI pins.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from auto_bi.github_action import (
    DEFAULTS,
    FLAG_INPUTS,
    OUTPUTS,
    OWN_INPUTS,
    PYTHON_FLAGS,
    REQUIRED_INPUTS,
    env_name,
)

REPO = Path(__file__).resolve().parents[1]
ACTION: dict[str, Any] = yaml.safe_load((REPO / "action.yml").read_text(encoding="utf-8"))
CI = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
INPUTS = [name for name, _ in FLAG_INPUTS] + list(OWN_INPUTS)


def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = ACTION["runs"]["steps"]
    return steps


def _gate() -> dict[str, Any]:
    return next(step for step in _steps() if step.get("id") == "gate")


def test_the_action_is_composite_and_each_script_names_its_shell() -> None:
    assert ACTION["runs"]["using"] == "composite"
    assert [step["shell"] for step in _steps() if "run" in step] == ["bash", "bash"]


def test_uv_pin_comes_from_action_and_is_exercised_against_its_lock() -> None:
    version = (REPO / ".uv-version").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+\.\d+\.\d+", version)
    assert (REPO / ".uv-version").read_bytes() == f"{version}\n".encode()
    source = next(step for step in _steps() if step.get("id") == "uv-version")
    assert source["env"] == {"ACTION_PATH": "${{ github.action_path }}"}
    assert source["run"] == (
        'read -r version < "$ACTION_PATH/.uv-version"\n'
        'printf \'version=%s\\n\' "$version" >> "$GITHUB_OUTPUT"\n'
    )
    setup = next(step for step in _steps() if "setup-uv@" in step.get("uses", ""))
    assert setup["with"]["version"] == "${{ steps.uv-version.outputs.version }}"
    ci = yaml.safe_load(CI)["jobs"]["dependency-resolution"]
    assert "locked" in ci["strategy"]["matrix"]["mode"]
    ci_source = next(step for step in ci["steps"] if step.get("id") == "uv-version")
    assert ci_source["run"] == (
        "read -r version < .uv-version\n"
        'printf \'version=%s\\n\' "$version" >> "$GITHUB_OUTPUT"\n'
    )
    ci_setup = next(step for step in ci["steps"] if "setup-uv@" in step.get("uses", ""))
    assert ci_setup["with"]["version"] == setup["with"]["version"]
    commands = "\n".join(step.get("run", "") for step in ci["steps"])
    assert "uv lock --check" in commands
    assert "uv sync --frozen --no-dev" in commands
    assert "required-version" not in (REPO / "pyproject.toml").read_text(encoding="utf-8")


def test_no_expression_is_expanded_into_a_script() -> None:
    for step in _steps():
        assert "${{" not in step.get("run", "")


def test_the_action_it_uses_is_pinned_to_the_commit_ci_pins() -> None:
    used = [step["uses"] for step in _steps() if "uses" in step]
    assert used
    for uses in used:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", uses), uses
        assert f"uses: {uses} " in CI


def test_each_input_reaches_the_module_under_its_variable() -> None:
    env = _gate()["env"]

    assert set(ACTION["inputs"]) == {*INPUTS, "python-version"}
    for name in INPUTS:
        assert env[env_name(name)] == f"${{{{ inputs.{name} }}}}"
    assert {key for key in env if key.startswith("DECISION_GATE_")} == set(map(env_name, INPUTS))
    assert env["UV_PYTHON"] == "${{ inputs.python-version }}"
    assert not [key for key in env if key.startswith("AUTO_BI_")]


def test_the_defaults_and_the_required_inputs_are_the_module_ones() -> None:
    inputs = ACTION["inputs"]

    for name, value in DEFAULTS.items():
        assert inputs[name]["default"] == value
    assert inputs["github-token"]["default"] == "${{ github.token }}"
    assert {name for name, spec in inputs.items() if spec["required"]} == {
        "contracts",
        *REQUIRED_INPUTS,
    }
    for name, spec in inputs.items():
        assert spec["description"].strip(), name
        assert spec["required"] or "default" in spec, name


def test_the_outputs_are_the_module_ones_in_its_order() -> None:
    outputs = ACTION["outputs"]

    assert list(outputs) == list(OUTPUTS)
    for name in OUTPUTS:
        assert outputs[name]["value"] == f"${{{{ steps.gate.outputs.{name} }}}}"


def test_the_gate_runs_the_module_from_the_lock_of_the_action() -> None:
    run = _gate()["run"]

    assert 'export UV_PROJECT_ENVIRONMENT="$RUNNER_TEMP/' in run
    # Isolated, as the module starts the gate: the checkout is the working directory.
    assert PYTHON_FLAGS == ("-I", "-X", "utf8")
    assert run.rstrip("\n").endswith(
        'uv run --no-env-file --frozen --no-dev --project "$GITHUB_ACTION_PATH" '
        "python -I -X utf8 -m auto_bi.github_action"
    )


def test_outer_uv_run_disables_dotenv_even_if_the_workflow_sets_uv_env_file() -> None:
    """The outer installer must not turn checkout dotenv values into child environment."""
    command = next(line for line in _gate()["run"].splitlines() if line.startswith("uv run "))
    uv_options = command.split(" python ", 1)[0].split()
    assert "--no-env-file" in uv_options
    assert "--env-file" not in uv_options


def test_the_gate_step_is_given_the_inputs_and_nothing_else() -> None:
    assert set(_gate()["env"]) == {*map(env_name, INPUTS), "UV_PYTHON"}
    others = [step for step in _steps() if step.get("id") != "gate"]
    assert "inputs.github-token" not in yaml.safe_dump(others)


def test_the_run_report_is_attached_after_the_gate_whatever_the_gate_answered() -> None:
    """The gate step fails on BLOCK, and the report is wanted then too; an upload that fails
    does not change the gate's answer, and a second call with one bundle replaces the artifact:
    the artifact is named by the run id and the bundle's digest (`artifact_name`)."""
    steps = _steps()
    index = steps.index(_gate())
    upload = steps[index + 1]

    assert index + 2 == len(steps)
    assert upload == {
        "name": "Attach the run report",
        "if": "${{ !cancelled() && steps.gate.outputs.html-report != '' }}",
        "continue-on-error": True,
        "uses": upload["uses"],
        "with": {
            "name": "${{ steps.gate.outputs.html-report-artifact }}",
            "path": "${{ steps.gate.outputs.html-report }}",
            "if-no-files-found": "error",
            "overwrite": True,
        },
    }
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert f"uses: {upload['uses']} " in CI
    assert OUTPUTS[-2:] == ("html-report", "html-report-artifact")


def test_the_run_report_is_off_by_default_and_says_who_reads_it() -> None:
    spec = ACTION["inputs"]["html-report"]

    assert spec["default"] == DEFAULTS["html-report"] == "false"
    for word in ("internal", "confidential", "public"):
        assert word in spec["description"]
    assert "an artifact is read by everyone who can read the repository" in spec["description"]
