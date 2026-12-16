import gzip
import hashlib
import json
import os
import shlex
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts.refresh_rnmca_snapshot import complete
from tests.test_build_rnmca_preview import network, reading, snapshot, station, time

ROOT = Path(__file__).resolve().parents[1]
STUB = """
import gzip
import io
import json
import os
import urllib.request
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError

mode = os.environ.get("RNMCA_STUB")


class Response(io.BytesIO):
    headers = {"Content-Encoding": "gzip"}


class Opener:
    def open(self, request, timeout):
        catalog = "/config/all" in request.full_url
        with open(os.environ["RNMCA_STUB_CALLS"], "a") as calls:
            calls.write(("catalog" if catalog else mode) + "\\n")
        if not request.get_header("Authorization").startswith("Basic "):
            raise AssertionError("missing credentials")
        if mode != "measured":
            raise HTTPError(request.full_url, int(mode), "stub", {}, None)
        if catalog:
            return Response(gzip.compress(os.environ["RNMCA_STUB_CATALOG"].encode()))
        hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        values = [json.loads(os.environ["RNMCA_STUB_READING"])]
        row = {"dateTime": (hour - timedelta(hours=1)).isoformat()}
        row["measurementValuesData"] = values
        location = {"locationId": 1, "locationCode": "S-1"}
        location["locationDataForTimestamps"] = [row]
        locations = [location]
        if os.environ.get("RNMCA_STUB_EXTRA"):
            locations.append({**location, "locationId": 9, "locationCode": "S-9"})
        return Response(gzip.compress(json.dumps({"locationsData": locations}).encode()))


if mode:
    urllib.request.build_opener = lambda *handlers: Opener()
"""


class Site:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.store = tmp_path / "remote.git"
        self.git("init", "-q", "--bare", "--initial-branch=main", str(self.store))
        self.remote = f"file://{self.store}"
        self.catalog = tmp_path / "catalog"
        self.catalog.mkdir()
        raw = json.dumps(network(1)).encode()
        with gzip.open(self.catalog / "catalog.json.gz", "wb") as archive:
            archive.write(raw)
        manifest = {
            "catalog": {"status": 200, "sha256": hashlib.sha256(raw).hexdigest()}
        }
        (self.catalog / "manifest.json").write_text(json.dumps(manifest))
        stub = tmp_path / "stub"
        stub.mkdir()
        (stub / "sitecustomize.py").write_text(STUB)
        self.calls = tmp_path / "calls"
        self.calls.touch()
        self.runs = 0

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", *args], cwd=cwd or self.root, text=True
        ).strip()

    def runner(self, name):
        work = self.root / name
        self.git("init", "-q", str(work))
        return work

    def environment(self, work, **settings):
        self.runs += 1
        output = self.root / f"output-{self.runs}"
        output.touch()
        return {
            **os.environ,
            "PYTHONPATH": f"{self.root / 'stub'}{os.pathsep}{ROOT}",
            "RNMCA_STATE_REMOTE": self.remote,
            "RNMCA_STATE_DIR": str(work / "state"),
            "RNMCA_CATALOG_DIR": str(self.catalog),
            "RNMCA_RETRY_SECONDS": "0",
            "RNMCA_STUB_CALLS": str(self.calls),
            "RNMCA_STUB_READING": json.dumps(reading(5)),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_RUN_ID": work.name,
            "GITHUB_RUN_ATTEMPT": "1",
            "HAS_CREDENTIALS": "true",
            **settings,
        }

    def run(self, script, *args, work, **settings):
        environment = self.environment(work, **settings)
        result = subprocess.run(
            ["bash", str(ROOT / "scripts" / script), *args],
            cwd=work,
            env=environment,
            capture_output=True,
            text=True,
        )
        return result, self.outputs(environment["GITHUB_OUTPUT"])

    @staticmethod
    def outputs(path):
        lines = Path(path).read_text().splitlines()
        return dict(line.split("=", 1) for line in lines if line)

    def prepare(self, name, **settings):
        work = self.runner(name)
        return work, *self.run("refresh_rnmca.sh", "prepare", work=work, **settings)

    def initialize(self, hours_ago):
        seed = (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
        _, result, outputs = self.prepare(
            f"init-{self.runs}", OPERATION="initialize", LAST_ATTEMPT=seed
        )
        return result, outputs

    def cycle(self, name, mode, **settings):
        work, result, outputs = self.prepare(name)
        assert (result.returncode, outputs) == (0, {"action": "reserved"})
        called, _ = self.run(
            "refresh_rnmca.sh",
            "call",
            work=work,
            RNMCA_STUB=mode,
            RNMCA_USERNAME="user#name",
            RNMCA_PASSWORD="secret",
            **settings,
        )
        assert called.returncode == 0
        assert "secret" not in called.stdout + called.stderr
        return work, *self.run("refresh_rnmca.sh", "finish", work=work)

    def rewind(self, hours):
        work = self.runner(f"rewind-{self.runs}")
        self.run("rnmca_state.sh", "load", str(work / "state"), work=work)
        path = work / "state/state.json"
        state = json.loads(path.read_text())
        state["lastAttempt"] = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
        if "notBefore" in state:
            state["notBefore"] = state["lastAttempt"]
        path.write_text(json.dumps(state))
        result, _ = self.run(
            "rnmca_state.sh", "push", str(work / "state"), "rewind", work=work
        )
        assert result.returncode == 0

    def head(self):
        return self.git("rev-parse", "--verify", "-q", "rnmca-state", cwd=self.store)

    def stored(self, name="state.json"):
        return json.loads(self.git("show", f"rnmca-state:{name}", cwd=self.store))

    def requests(self):
        return self.calls.read_text().split()

    def reject_pushes(self, failures):
        count = self.root / "push-count"
        hook = self.store / "hooks/pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            f"count=$(($(cat {shlex.quote(str(count))} 2>/dev/null || echo 0) + 1))\n"
            f"echo $count > {shlex.quote(str(count))}\n"
            f'[ "$count" -gt {failures} ]\n'
        )
        hook.chmod(0o700)


def test_uninitialized_tick_is_clean_and_initialization_refuses_an_existing_branch(
    tmp_path,
):
    site = Site(tmp_path)
    _, result, outputs = site.prepare("tick")
    assert (result.returncode, outputs) == (0, {"action": "uninitialized"})
    assert site.git("for-each-ref", cwd=site.store) == ""
    result, outputs = site.initialize(7)
    assert (result.returncode, outputs) == (0, {"action": "initialized"})
    assert site.stored()["status"] == "ready"
    head = site.head()
    result, outputs = site.initialize(7)
    assert result.returncode == 1 and outputs == {}
    assert "already exists" in result.stdout
    assert site.head() == head
    assert site.requests() == []


def test_missing_credentials_stop_before_any_reservation(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    head = site.head()
    _, result, outputs = site.prepare("tick", HAS_CREDENTIALS="false")
    assert result.returncode == 1 and outputs == {}
    assert site.head() == head


def test_budget_skipped_tick_changes_nothing_and_requests_no_deploy(tmp_path):
    site = Site(tmp_path)
    site.initialize(0)
    head = site.head()
    _, result, outputs = site.prepare("tick")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert site.head() == head


def test_rejected_reservation_push_never_reports_a_reservation(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    head = site.head()
    site.reject_pushes(99)
    _, result, outputs = site.prepare("tick")
    assert result.returncode == 1 and outputs == {}
    assert site.head() == head


def test_concurrent_runs_cannot_both_reserve(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    first = site.runner("first")
    winner = site.environment(first)
    real_git = shutil.which("git")
    launcher = tmp_path / "bin"
    launcher.mkdir()
    marker = tmp_path / "raced"
    exports = " ".join(
        f"{key}={shlex.quote(winner[key])}"
        for key in ("RNMCA_STATE_DIR", "GITHUB_OUTPUT", "GITHUB_RUN_ID", "PATH")
    )
    script = shlex.quote(str(ROOT / "scripts/refresh_rnmca.sh"))
    wrapper = launcher / "git"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = push ] && [ ! -e {shlex.quote(str(marker))} ]; then\n'
        f"  touch {shlex.quote(str(marker))}\n"
        f"  (cd {shlex.quote(str(first))} && env {exports} bash {script} prepare) || exit 1\n"
        "fi\n"
        f'exec {shlex.quote(real_git)} "$@"\n'
    )
    wrapper.chmod(0o700)
    _, result, outputs = site.prepare(
        "second", PATH=f"{launcher}{os.pathsep}{os.environ['PATH']}"
    )
    assert marker.exists()
    assert result.returncode == 1 and outputs == {}
    assert site.outputs(winner["GITHUB_OUTPUT"]) == {"action": "reserved"}
    assert site.stored()["reservation"] == "first-1"


def test_success_persists_the_snapshot_and_requests_one_deploy(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    _, result, outputs = site.cycle("tick", "measured")
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert site.stored()["status"] == "succeeded"
    assert site.stored("snapshot.json")["stations"][0]["code"] == "S-1"
    assert "drift" not in site.stored() and "::warning::" not in result.stdout
    _, result, outputs = site.prepare("next")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert site.requests() == ["measured"]


def test_unknown_station_is_recorded_without_blocking_the_capture(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    _, result, outputs = site.cycle("tick", "measured", RNMCA_STUB_EXTRA="1")
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert "::warning::RNMCA returned a station inventory" in result.stdout
    unexpected = [{"code": "S-9", "id": 9}]
    assert site.stored()["drift"] == {"missing": [], "unexpected": unexpected}
    assert [s["code"] for s in site.stored("snapshot.json")["stations"]] == ["S-1"]


def test_unknown_station_is_added_from_the_catalog_within_the_same_budget(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    site.cycle("first", "measured", RNMCA_STUB_EXTRA="1")
    _, result, outputs = site.prepare("early")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    site.rewind(7)
    offered = network(1, 9)
    offered["userConfiguration"]["networks"][0]["locations"][1]["altitude"] = 300
    _, result, outputs = site.cycle(
        "second", "measured", RNMCA_STUB_CATALOG=json.dumps(offered)
    )
    assert (result.returncode, outputs) == (0, {})
    assert "::notice::The RNMCA catalog gained stations" in result.stdout
    state = site.stored()
    assert (state["status"], state["kind"]) == ("succeeded", "catalog")
    assert state["catalogRefresh"]["adopted"] == ["S-9"]
    added = site.stored("catalog-additions.json")
    assert [row["code"] for row in added] == ["S-9"] and "altitude" not in added[0]
    assert [s["code"] for s in site.stored("snapshot.json")["stations"]] == ["S-1"]
    _, result, outputs = site.prepare("soon")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    site.rewind(7)
    _, result, outputs = site.cycle("third", "measured", RNMCA_STUB_EXTRA="1")
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert "drift" not in site.stored() and site.stored()["kind"] == "data"
    assert [s["code"] for s in site.stored("snapshot.json")["stations"]] == [
        "S-1",
        "S-9",
    ]
    assert site.stored("catalog-additions.json") == added
    assert site.requests() == ["measured", "catalog", "measured"]


def test_catalog_without_the_station_fails_loudly_and_yields_to_data(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    site.cycle("first", "measured", RNMCA_STUB_EXTRA="1")
    site.rewind(7)
    _, result, outputs = site.cycle(
        "second", "measured", RNMCA_STUB_CATALOG=json.dumps(network(1))
    )
    assert result.returncode == 1 and outputs == {}
    assert (site.stored()["status"], site.stored()["kind"]) == ("failed", "catalog")
    assert "catalog-additions.json" not in site.git(
        "ls-tree", "--name-only", "rnmca-state", cwd=site.store
    )
    site.rewind(7)
    _, result, outputs = site.cycle("third", "measured", RNMCA_STUB_EXTRA="1")
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert site.stored()["kind"] == "data"
    assert site.requests() == ["measured", "catalog", "measured"]


def test_rate_limit_falls_back_to_six_hours_and_pauses_the_second_time(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    _, result, outputs = site.cycle("limited", "429")
    assert result.returncode == 1 and outputs == {}
    state = site.stored()
    assert (state["status"], state["reason"]) == ("failed", "http-429")
    hold = datetime.fromisoformat(state["notBefore"]) - datetime.fromisoformat(
        state["lastAttempt"]
    )
    assert state["reduced"] is True and hold == timedelta(hours=6)
    site.rewind(5)
    _, result, outputs = site.prepare("early")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert "::warning::RNMCA limited the request rate" in result.stdout
    site.rewind(7)
    _, result, outputs = site.cycle("slow", "measured")
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert site.stored()["reduced"] is True
    site.rewind(7)
    _, result, outputs = site.cycle("again", "429")
    assert result.returncode == 1 and outputs == {}
    assert site.stored()["status"] == "operator-paused"
    _, result, outputs = site.prepare("resume", OPERATION="resume")
    assert (result.returncode, outputs) == (0, {"action": "resumed"})
    resumed = site.stored()
    assert resumed["status"] == "ready" and "reduced" not in resumed
    assert site.requests() == ["429", "measured", "429"]


def test_resume_after_one_rate_limit_succeeds_and_restores_the_hourly_rate(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    site.cycle("limited", "429")
    assert site.stored()["reduced"] is True
    _, result, outputs = site.prepare("resume", OPERATION="resume")
    assert (result.returncode, outputs) == (0, {"action": "resumed"})
    resumed = site.stored()
    assert resumed["status"] == "ready" and resumed["reason"] is None
    assert "reduced" not in resumed and "notBefore" not in resumed
    _, result, outputs = site.prepare("after")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert "::warning::RNMCA limited" not in result.stdout
    assert site.requests() == ["429"]


def test_resume_is_refused_without_a_pause_and_without_a_state(tmp_path):
    site = Site(tmp_path)
    _, result, outputs = site.prepare("no-state", OPERATION="resume")
    assert result.returncode != 0 and outputs == {}
    assert subprocess.run(
        ["git", "rev-parse", "--verify", "-q", "rnmca-state"], cwd=site.store
    ).returncode
    site.initialize(7)
    head = site.head()
    _, result, outputs = site.prepare("not-paused", OPERATION="resume")
    assert result.returncode != 0 and outputs == {}
    assert "Only a paused or rate-limited worker" in result.stderr
    assert site.head() == head
    assert site.requests() == []


def test_blank_reservation_on_the_command_line_makes_no_request(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    work = site.runner("blank")
    site.run("rnmca_state.sh", "load", str(work / "state"), work=work)
    for mode in ("--complete", "--reserve"):
        environment = site.environment(
            work, RNMCA_STUB="measured", RNMCA_USERNAME="user", RNMCA_PASSWORD="secret"
        )
        command = [
            "python3",
            "-m",
            "scripts.refresh_rnmca_snapshot",
            "--catalog-dir",
            str(site.catalog),
            "--manifest",
            str(site.catalog / "manifest.json"),
            "--state",
            str(work / "state/state.json"),
            "--output",
            str(work / "state/snapshot.json"),
            mode,
            "",
        ]
        result = subprocess.run(
            command, cwd=work, env=environment, capture_output=True, text=True
        )
        assert result.returncode != 0
        assert "reservation identifier" in result.stderr
    assert json.loads((work / "state/state.json").read_text())["status"] == "ready"
    assert site.requests() == []


@pytest.mark.parametrize("code", ["401", "403"])
def test_pause_reaches_the_branch_and_resume_keeps_the_budget(tmp_path, code):
    site = Site(tmp_path)
    site.initialize(7)
    _, result, outputs = site.cycle("tick", code)
    assert result.returncode == 1 and outputs == {}
    assert site.stored()["status"] == "operator-paused"
    assert site.stored()["reason"] == f"http-{code}"
    head = site.head()
    _, result, outputs = site.prepare("later")
    assert (result.returncode, outputs) == (0, {"action": "paused"})
    assert site.head() == head
    _, result, outputs = site.prepare("resume", OPERATION="resume")
    assert (result.returncode, outputs) == (0, {"action": "resumed"})
    assert site.stored()["status"] == "ready"
    _, result, outputs = site.prepare("after")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert site.requests() == [code]


def test_ordinary_failure_keeps_the_snapshot_and_consumes_the_attempt(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    site.cycle("tick", "measured")
    served = site.git("show", "rnmca-state:snapshot.json", cwd=site.store)
    state = site.stored()
    state["lastAttempt"] = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    work = site.runner("rewind")
    site.run("rnmca_state.sh", "load", str(work / "state"), work=work)
    (work / "state/state.json").write_text(json.dumps(state))
    site.run("rnmca_state.sh", "push", str(work / "state"), "rewind", work=work)
    _, result, outputs = site.cycle("failing", "503")
    assert result.returncode == 1 and outputs == {}
    assert (site.stored()["status"], site.stored()["reason"]) == ("failed", "http-503")
    assert site.git("show", "rnmca-state:snapshot.json", cwd=site.store) == served
    _, result, outputs = site.prepare("next")
    assert (result.returncode, outputs) == (0, {"action": "skipped"})
    assert site.requests() == ["measured", "503"]


def test_result_push_is_retried_without_repeating_the_request(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    work, result, outputs = site.prepare("tick")
    assert outputs == {"action": "reserved"}
    site.run(
        "refresh_rnmca.sh",
        "call",
        work=work,
        RNMCA_STUB="measured",
        RNMCA_USERNAME="user",
        RNMCA_PASSWORD="secret",
    )
    site.reject_pushes(2)
    result, outputs = site.run("refresh_rnmca.sh", "finish", work=work)
    assert (result.returncode, outputs) == (0, {"updated": "true"})
    assert site.stored()["status"] == "succeeded"
    assert site.requests() == ["measured"]


def test_unrecorded_result_pauses_the_next_run_without_a_request(tmp_path):
    site = Site(tmp_path)
    site.initialize(7)
    work, result, outputs = site.prepare("tick")
    site.run(
        "refresh_rnmca.sh",
        "call",
        work=work,
        RNMCA_STUB="measured",
        RNMCA_USERNAME="user",
        RNMCA_PASSWORD="secret",
    )
    site.reject_pushes(3)
    result, outputs = site.run("refresh_rnmca.sh", "finish", work=work)
    assert result.returncode == 1 and outputs == {}
    assert site.stored()["status"] == "attempted"
    _, result, outputs = site.prepare("next")
    assert result.returncode == 1 and outputs == {"action": "pause-entered"}
    assert site.stored()["reason"] == "unresolved-reservation"
    _, result, outputs = site.prepare("third")
    assert (result.returncode, outputs) == (0, {"action": "paused"})
    assert site.requests() == ["measured"]


@pytest.mark.parametrize(
    "scenario", ["absent", "initialized", "stale", "invalid", "unreadable", "broken"]
)
def test_deploy_composition_keeps_valid_snapshots_and_never_publishes_bad_ones(
    tmp_path, scenario
):
    site = Site(tmp_path)
    settings = {}
    if scenario != "absent":
        site.initialize(7)
    if scenario in ("stale", "invalid", "broken"):
        work, _, _ = site.prepare("tick")
        state = work / "state"
        complete(
            state / "state.json",
            state / "snapshot.json",
            network(1),
            "tick-1",
            lambda: (snapshot(station(1, (9, [reading(5)]))), time(9, 6), "first"),
        )
        if scenario == "invalid":
            (state / "snapshot.json").write_text('{"capturedAt": NaN, "stations": []}')
        site.run("refresh_rnmca.sh", "finish", work=work)
    if scenario == "unreadable":
        settings["RNMCA_STATE_REMOTE"] = f"file://{tmp_path / 'missing.git'}"
    if scenario == "broken":
        settings["PYTHONPATH"] = str(tmp_path / "nowhere")
    deploy = site.runner("deploy")
    dist = deploy / "dist"
    dist.mkdir()
    (dist / "observations.json").write_text("eea")
    (dist / "rnmca-preview.json").write_text("left over")
    script = tmp_path / "scripts"
    if scenario == "broken":
        shutil.copytree(ROOT / "scripts", script, ignore=shutil.ignore_patterns("*.py"))
        result = subprocess.run(
            ["bash", str(script / "compose_rnmca_snapshot.sh"), str(dist)],
            cwd=deploy,
            env=site.environment(deploy, **settings),
            capture_output=True,
            text=True,
        )
    else:
        result, _ = site.run(
            "compose_rnmca_snapshot.sh", str(dist), work=deploy, **settings
        )
    failed = scenario in ("unreadable", "broken")
    assert (result.returncode != 0) == failed
    assert (dist / "observations.json").read_text() == "eea"
    served = dist / "rnmca-preview.json"
    if scenario == "stale":
        document = json.loads(served.read_text())
        age = datetime.now(UTC) - datetime.fromisoformat(document["capturedAt"])
        assert age > timedelta(hours=9)
        stored = site.git("show", "rnmca-state:snapshot.json", cwd=site.store)
        assert served.read_text() == stored
    else:
        assert not served.exists()
        assert ("invalid" in result.stdout) == (scenario == "invalid")


def test_workflows_keep_secrets_in_one_step_and_data_out_of_the_approved_site():
    collect = (ROOT / ".github/workflows/refresh-rnmca.yml").read_text()
    assert collect.count("secrets.RNMCA_USERNAME") == 2
    assert collect.count("secrets.RNMCA_PASSWORD") == 2
    request = collect.split("      - name: Request the national RNMCA window\n")[1]
    request = request.split("      - name: ")[0]
    assert "RNMCA_USERNAME: ${{ secrets.RNMCA_USERNAME }}\n" in request
    assert "RNMCA_PASSWORD: ${{ secrets.RNMCA_PASSWORD }}\n" in request
    assert "if: steps.prepare.outputs.action == 'reserved'\n" in request
    assert "if: always() && steps.prepare.outputs.action == 'reserved'\n" in collect
    assert "if: needs.collect.outputs.updated == 'true'\n" in collect
    assert "      name: rnmca\n      deployment: false\n" in collect
    assert "  group: refresh-rnmca\n  cancel-in-progress: false\n" in collect
    assert collect.count("if: github.ref == 'refs/heads/main'\n") == 1
    assert (
        "  workflow_run:\n    workflows: [Refresh EEA observations]\n"
        "    types: [requested]\n    branches: [main]\n"
    ) in collect
    eea = (ROOT / ".github/workflows/refresh-eea.yml").read_text()
    assert eea.startswith("name: Refresh EEA observations\n")
    deploy = (ROOT / ".github/workflows/deploy-pages.yml").read_text()
    build, data = deploy.split("\n  data:\n")
    for job, artifact in (
        (build, "name: approved-site-"),
        (data, "name: ${{ steps.approved.outputs.artifact-name }}"),
    ):
        composed = job.index("compose_rnmca_snapshot.sh")
        assert job.index(artifact) < composed < job.index("upload-pages-artifact")
    assert "inputs.mode != 'data'" in build.split("steps:")[0]
    assert "inputs.mode == 'data'" in data.split("steps:")[0]
    assert (
        "  group: github-pages\n  cancel-in-progress: false\n  queue: max\n" in deploy
    )
