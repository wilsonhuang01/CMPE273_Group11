"""Local releases (`./project release local`): the release gates without GitHub Actions."""

import base64
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"tools/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = load("release")
REGISTRY = "123456789012.dkr.ecr.us-west-2.amazonaws.com"
REVISION = "0123456789abcdef0123456789abcdef01234567"


class NotFound(Exception):
    pass


class FakeRun:
    """subprocess.run stand-in: records commands and answers the few that print."""

    def __init__(self, architecture="aarch64", fail=None):
        self.commands, self.envs, self.architecture, self.fail = [], [], architecture, fail

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        self.envs.append(kwargs.get("env"))
        text = " ".join(command)
        stdout = ""
        if text.startswith("docker info"):
            stdout = self.architecture + "\n"
        elif text.startswith("docker context inspect"):
            stdout = "unix:///tmp/docker.sock\n"
        elif "clang-18" in command:
            stdout = "Ubuntu clang version 18.1.3\n"
        elif text.startswith("docker image inspect"):
            repository = command[-1].rsplit(":", 1)[0]
            image = repository.rsplit("/", 1)[-1]
            letter = "b" if image == "app" else "c"
            stdout = json.dumps([f"{repository}@sha256:{letter * 64}"])
        failed = self.fail is not None and self.fail in text
        return subprocess.CompletedProcess(command, 1 if failed else 0, stdout, "")


class FakeSSM:
    class exceptions:
        ParameterNotFound = NotFound

    def __init__(self, versions=()):
        self.versions = list(versions)

    def put_parameter(self, **request):
        self.versions.append(request["Value"])

    def get_parameter(self, Name):
        raise NotFound(Name)

    def get_paginator(self, name):
        outer = self

        class Paginator:
            def paginate(self, Name):
                if not outer.versions:
                    raise NotFound(Name)
                yield {
                    "Parameters": [
                        {"Version": i + 1, "Value": v} for i, v in enumerate(outer.versions)
                    ]
                }

        return Paginator()


class FakeECR:
    class exceptions:
        ImageNotFoundException = NotFound
        ScanNotFoundException = type("ScanNotFound", (Exception,), {})

    def __init__(self, tags=(), findings=()):
        self.tags, self.findings = set(tags), list(findings)

    def describe_images(self, repositoryName, imageIds):
        tag = imageIds[0].get("imageTag")
        if tag is not None and f"{repositoryName}:{tag}" not in self.tags:
            raise NotFound(repositoryName)
        return {"imageDetails": [{}]}

    def describe_image_scan_findings(self, **request):
        return {
            "imageScanStatus": {"status": "COMPLETE"},
            "imageScanFindings": {"findings": self.findings},
        }

    def get_authorization_token(self):
        token = base64.b64encode(b"AWS:secret-password").decode()
        return {
            "authorizationData": [
                {"authorizationToken": token, "proxyEndpoint": f"https://{REGISTRY}"}
            ]
        }


class FakeSTS:
    def get_caller_identity(self):
        return {"Arn": "arn:aws:iam::123456789012:user/operator"}


def test_local_builds_must_be_native_for_the_workers():
    assert release.local_platform({"worker_architecture": "arm64"}, run=FakeRun()) == "linux/arm64"
    with pytest.raises(release.ReleaseError, match="never built under emulation"):
        release.local_platform({"worker_architecture": "arm64"}, run=FakeRun("x86_64"))


def test_a_one_platform_manifest_is_promotable_for_that_architecture():
    records = [
        release.platform_record(
            image=image,
            platform="linux/arm64",
            reference=f"{REGISTRY}/cmpe273-optimizer/{image}@sha256:{'b' * 64}",
            tag="v0.1.0-arm64",
            build_mode="native",
            native_validation="passed",
        )
        for image in release.IMAGES
    ]
    indexes = {r["image"]: r["reference"] for r in records}
    manifest = release.assemble_manifest(
        version="0.1.0", revision=REVISION, records=records, indexes=indexes,
        platforms=["linux/arm64"],
    )  # fmt: skip
    manifest["scans"] = {f"{n} linux/arm64": {"passed": True} for n in release.IMAGES}
    assert release.promotion_problems(manifest, {"worker_architecture": "arm64"}) == []
    assert release.promotion_problems(manifest, {"worker_architecture": "x86_64"})
    # Without the narrowing, both platforms are still required (the GitHub workflow).
    with pytest.raises(release.ReleaseError, match="exactly one build"):
        release.assemble_manifest(
            version="0.1.0", revision=REVISION, records=records, indexes=indexes
        )


@pytest.fixture
def checkout(tmp_path):
    def git(*arguments):
        subprocess.run(
            ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *arguments],
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    (tmp_path / "file.txt").write_text("one\n")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "one")
    return tmp_path


def test_preflight_needs_a_committed_tree(checkout):
    revision = release.local_preflight(FakeSSM(), FakeECR(), "staging", "0.1.0", root=checkout)
    assert len(revision) == 40
    (checkout / "file.txt").write_text("changed\n")
    with pytest.raises(release.ReleaseError, match="commit or stash"):
        release.local_preflight(FakeSSM(), FakeECR(), "staging", "0.1.0", root=checkout)


def test_preflight_refuses_a_version_that_already_exists(checkout):
    ecr = FakeECR(tags={"cmpe273-optimizer/app:v0.1.0"})
    with pytest.raises(release.ReleaseError, match="immutable"):
        release.local_preflight(FakeSSM(), ecr, "staging", "0.1.0", root=checkout)
    ssm = FakeSSM([json.dumps({"version": "0.1.0", "source_revision": REVISION})])
    with pytest.raises(release.ReleaseError, match="already released"):
        release.local_preflight(ssm, FakeECR(), "staging", "0.1.0", root=checkout)


def test_preflight_needs_the_deployed_revision_to_check_migrations(checkout):
    ssm = FakeSSM([json.dumps({"version": "0.0.9", "source_revision": "f" * 40})])
    with pytest.raises(release.ReleaseError, match="not in this clone"):
        release.local_preflight(ssm, FakeECR(), "staging", "0.1.0", root=checkout)


def clients(ecr=None, ssm=None):
    return (ssm or FakeSSM(), ecr or FakeECR(), None, None, None, FakeSTS())


def test_local_release_validates_pushes_scans_and_promotes(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "LOCAL_RELEASES", tmp_path)
    monkeypatch.setattr(release, "local_preflight", lambda *args, **kwargs: REVISION)
    run, ssm, log = FakeRun(), FakeSSM(), []
    pointer, outcome = release.local_release(
        clients(ssm=ssm), "staging", unit_tests=False, run=run, log=log.append
    )
    assert outcome == "promoted"  # no infrastructure yet: `infra up` starts the services
    assert any("infra up" in line for line in log)
    commands = [" ".join(c) for c in run.commands]
    # Validation runs against the candidates before anything is pushed.
    first_push = next(i for i, c in enumerate(commands) if c.startswith("docker push"))
    validation = next(i for i, c in enumerate(commands) if "-m docker" in c)
    assert validation < first_push
    env = run.envs[validation]
    assert env["COMPILER_IMAGE"] == "release/compiler:candidate"
    assert env["COMPILER_TARGET"] == "linux-aarch64" and env["BASELINE_DOCKER_TESTS"] == "1"
    builds = [c for c in commands if c.startswith("docker build")]
    assert all("--platform linux/arm64" in c and "--provenance=false" in c for c in builds)
    assert "secret-password" not in " ".join(commands)  # the ECR password goes via stdin
    # Login and pushes use a throwaway client config, never the operator's credential store.
    assert not any(c.startswith("docker login") for c in commands)
    registry_calls = [run.envs[i] for i, c in enumerate(commands) if c.startswith("docker push")]
    assert registry_calls and all(
        e["DOCKER_HOST"] == "unix:///tmp/docker.sock" and "release-docker-" in e["DOCKER_CONFIG"]
        for e in registry_calls
    )
    assert not Path(registry_calls[0]["DOCKER_CONFIG"]).exists()
    for image in release.IMAGES:
        for tag in ("v{v}-arm64", "v{v}"):
            name = tag.format(v=release.project_version())
            assert (
                f"docker push --quiet --platform linux/arm64 "
                f"{REGISTRY}/cmpe273-optimizer/{image}:{name}"
            ) in commands
    assert pointer["promoted_by"] == "local:operator"
    assert pointer["images"]["app"].endswith("b" * 64)
    manifest = json.loads(
        (tmp_path / f"v{pointer['version']}" / "release-manifest.json").read_text()
    )
    assert manifest["images"]["compiler"]["platforms"]["linux/arm64"]["compiler_version"]
    assert all(scan["passed"] for scan in manifest["scans"].values())


def test_failed_validation_pushes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "LOCAL_RELEASES", tmp_path)
    monkeypatch.setattr(release, "local_preflight", lambda *args, **kwargs: REVISION)
    run, ssm = FakeRun(fail="-m docker"), FakeSSM()
    with pytest.raises(release.ReleaseError):
        release.local_release(clients(ssm=ssm), "staging", unit_tests=False, run=run, log=print)
    assert not any(c[:2] == ["docker", "push"] for c in run.commands)
    assert ssm.versions == []


def test_critical_findings_stop_before_promotion(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "LOCAL_RELEASES", tmp_path)
    monkeypatch.setattr(release, "local_preflight", lambda *args, **kwargs: REVISION)
    ecr = FakeECR(findings=[{"name": "CVE-2099-0001", "severity": "CRITICAL"}])
    ssm = FakeSSM()
    with pytest.raises(release.ReleaseError, match="promotion blocked"):
        release.local_release(
            clients(ecr=ecr, ssm=ssm), "staging", unit_tests=False, run=FakeRun(), log=print
        )
    assert ssm.versions == []


def test_intermittent_push_failures_are_retried():
    failures = iter([True, True, False])

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1 if next(failures) else 0, "", "")

    log = []
    release.push_with_retries("r/app:v1", run=run, log=log.append, sleep=lambda _: None)
    assert len(log) == 2
    with pytest.raises(release.ReleaseError):
        release.push_with_retries(
            "r/app:v1", run=FakeRun(fail="docker push"), log=print, sleep=lambda _: None
        )
