"""CI tiering (scripts/ci_gate.py and its wiring in .github/workflows/ci.yml): a pull request into develop may skip the
release-only jobs; a release pull request into main and every push must run and pass all of them."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ci_gate.py"
_spec = importlib.util.spec_from_file_location("ci_gate", SCRIPT)
ci_gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci_gate)
JOBS = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())["jobs"]


def _needs(**results):
    return {job.replace("_", "-"): {"result": r, "outputs": {}} for job, r in results.items()}


RELEASE_SKIPPED = _needs(changes="success", backend="success", e2e_push="skipped", e2e_full="skipped")


@pytest.mark.parametrize("base", ["develop", "feature/biz-1-x"])
def test_a_develop_pull_request_passes_with_the_release_jobs_skipped(base):
    assert ci_gate.failures(RELEASE_SKIPPED, "pull_request", base) == {}


@pytest.mark.parametrize("event,base", [("pull_request", "main"), ("push", ""), ("workflow_dispatch", "")])
def test_a_release_pull_request_a_push_or_a_manual_run_fails_on_a_skipped_job(event, base):
    assert ci_gate.failures(RELEASE_SKIPPED, event, base) == {"e2e-push": "skipped", "e2e-full": "skipped"}


@pytest.mark.parametrize("base", ["develop", "main"])
@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_a_failed_or_cancelled_job_always_fails(base, result):
    assert ci_gate.failures(_needs(changes="success", backend=result), "pull_request", base) == {"backend": result}


def test_the_path_filter_may_never_be_skipped():
    assert ci_gate.failures(_needs(changes="skipped", backend="skipped"), "pull_request", "develop") == {"changes": "skipped"}


@pytest.mark.parametrize("base,code", [("develop", 0), ("main", 1)])
def test_the_script_exit_code_follows_the_tier(base, code):
    env = {"RESULTS": json.dumps(RELEASE_SKIPPED), "EVENT": "pull_request", "BASE_REF": base}
    assert subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True).returncode == code


def test_the_gate_needs_every_job_but_publish():
    assert sorted(JOBS["gate"]["needs"]) == sorted(job for job in JOBS if job not in ("gate", "publish"))


def test_the_gate_always_runs_and_reports_a_release_specific_name():
    assert JOBS["gate"]["if"] == "always()"
    assert JOBS["gate"]["name"] == "${{ github.event.pull_request.base.ref == 'main' && 'release-gate' || 'gate' }}"


@pytest.mark.parametrize("job", ["e2e-push", "e2e-full"])
def test_the_release_jobs_run_on_every_push_manual_run_and_release_pull_request(job):
    """Each trigger is its own top-level `||` alternative, so any one of them alone runs the job."""
    alternatives = [part.strip() for part in JOBS[job]["if"].split("||")]
    assert "&&" not in JOBS[job]["if"].replace("(github.event_name == 'pull_request' && ", "(")
    for clause in ("github.event_name == 'push'", "github.event_name == 'workflow_dispatch'"):
        assert clause in alternatives
    assert any(alt.endswith("github.event.pull_request.base.ref == 'main')") or
               alt == "github.event.pull_request.base.ref == 'main'" for alt in alternatives)


def test_the_backend_suite_runs_as_three_shards_and_the_floor_is_enforced_on_their_combined_coverage():
    shards = JOBS["backend-tests"]
    assert shards["strategy"]["matrix"]["shard"] == [1, 2, 3]
    run = next(step for step in shards["steps"] if "pytest" in str(step.get("run", "")))
    assert run["env"]["THEMIS_TEST_SHARD"] == "${{ matrix.shard }}/3"
    combine = next(step for step in JOBS["backend"]["steps"] if "coverage combine" in str(step.get("run", "")))
    assert "test \"$(ls .coverage.shard* | wc -l)\" -eq 3" in combine["run"] and "coverage report" in combine["run"]
    assert sorted(JOBS["backend"]["needs"]) == ["backend-lint", "backend-tests"]


def test_publish_needs_every_test_job_to_have_succeeded():
    """Every job but the filter, the gate and the two the combining `backend` job already needs (a failure there skips
    `backend`, which is not success)."""
    publish = JOBS["publish"]
    expected = sorted(set(JOBS) - {"changes", "gate", "publish", "backend-lint", "backend-tests"})
    assert sorted(publish["needs"]) == expected
    for job in expected:
        key = f"needs.{job}" if "-" not in job else f"needs['{job}']"
        assert f"{key}.result == 'success'" in publish["if"]
