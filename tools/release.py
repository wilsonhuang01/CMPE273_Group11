"""Releases: traceable images, promotion and deployment (actions S-U): `./project release`.

A release is one tagged source revision (vX.Y.Z matching pyproject.toml) built into an
`app` and a `compiler` image for linux/amd64 and linux/arm64, pushed to Amazon ECR
and referenced only by digest. The release manifest records the source revision,
dependency and contract hashes, base images, compiler versions, the database schema
version, scan results and, per platform, whether the build ran on native hardware
and passed native sandbox validation. Emulated builds are recorded as such and are
never promoted for an architecture they were not validated on.

Each environment has one deployed-release record, the SSM parameter
/<project>/<env>/release. Its parameter history is the rollback list. Schema
migrations run forward only at startup, so a rollback target must support the
highest schema any release in that environment has applied.
"""

import argparse
import ast
import datetime
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "infra" / "aws" / "config"
STORAGE = ROOT / "src" / "compiler_optimizer" / "storage"
ALLOWLIST = ROOT / "infra" / "aws" / "release" / "scan-allowlist.json"
PROJECT = "cmpe273-optimizer"
IMAGES = ("app", "compiler")
PLATFORMS = {
    "linux/amd64": {"arch": "amd64", "target": "linux-x86_64", "worker_architecture": "x86_64"},
    "linux/arm64": {"arch": "arm64", "target": "linux-aarch64", "worker_architecture": "arm64"},
}
MANIFEST_SCHEMA = 1
BLOCKING_SEVERITIES = ("CRITICAL",)
VERSION = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
DIGEST_REFERENCE = re.compile(r"^[a-z0-9.-]+(?::\d+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$")


class ReleaseError(Exception):
    pass


# --- Source facts --------------------------------------------------------------


def project_version(root=ROOT):
    match = re.search(r'^version\s*=\s*"([^"]+)"', (root / "pyproject.toml").read_text(), re.M)
    if not match:
        raise ReleaseError("pyproject.toml has no version")
    return match.group(1)


def release_version(ref, root=ROOT):
    """refs/tags/v1.2.3 (or v1.2.3) -> 1.2.3, which must equal pyproject's version."""
    tag = ref.removeprefix("refs/tags/")
    if not VERSION.match(tag):
        raise ReleaseError(f"{tag!r} is not a release tag; use vMAJOR.MINOR.PATCH")
    version = tag[1:]
    if version != project_version(root):
        raise ReleaseError(
            f"tag {tag} does not match pyproject.toml version {project_version(root)}; "
            "bump the version in the tagged commit"
        )
    return version


def _version_key(tag):
    return tuple(int(part) for part in VERSION.match(tag).groups())


def schema_version(storage=STORAGE):
    """The database schema a build migrates to, read from source without importing it.

    SQLite and PostgreSQL must agree, because both back the same repository code.
    """
    tree = ast.parse((storage / "postgres.py").read_text())
    migrations = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "MIGRATIONS" for t in node.targets
        ):
            migrations = ast.literal_eval(node.value)
    if not migrations:
        raise ReleaseError("could not read postgres MIGRATIONS")
    postgres = max(migrations)
    match = re.search(r"if version != (\d+):", (storage / "repository.py").read_text())
    if not match:
        raise ReleaseError("could not read the SQLite schema version")
    sqlite = int(match.group(1))
    if sqlite != postgres:
        raise ReleaseError(f"SQLite schema {sqlite} and PostgreSQL schema {postgres} differ")
    return postgres


def _sha256_files(paths, root=ROOT):
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(root)).encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


def contracts_sha256(root=ROOT):
    paths = [root / "src/compiler_optimizer/shared/v1/contracts.proto"]
    paths += [p for p in (root / "contracts").rglob("*") if p.is_file()]
    return _sha256_files(paths, root)


def base_images(root=ROOT):
    return sorted(
        {
            line.split()[1]
            for name in ("Dockerfile", "docker/compiler.Dockerfile")
            for line in (root / name).read_text().splitlines()
            if line.startswith("FROM ")
        }
    )


def git(*arguments, root=ROOT, check=True):
    result = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True)
    if check and result.returncode:
        raise ReleaseError(f"git {' '.join(arguments)} failed: {result.stderr.strip()}")
    return result


def previous_release_tag(version, root=ROOT):
    """The highest release tag below ``version`` (None for the first release)."""
    tags = [t for t in git("tag", "--list", "v*", root=root).stdout.split() if VERSION.match(t)]
    older = [t for t in tags if _version_key(t) < _version_key("v" + version)]
    return max(older, key=_version_key) if older else None


def migration_problems(previous, root=ROOT):
    """Released migrations are immutable: every SQL file a previous release shipped must
    be byte-identical now, and the schema version may only grow."""
    if previous is None:
        return []
    problems = []
    relative = STORAGE.relative_to(ROOT).as_posix()
    listed = git("ls-tree", "--name-only", f"{previous}:{relative}", root=root).stdout.split()
    for name in sorted(n for n in listed if n.endswith(".sql")):
        before = git("show", f"{previous}:{relative}/{name}", root=root).stdout
        path = root / relative / name
        if not path.exists():
            problems.append(f"{name} was released in {previous} and has been removed")
        elif path.read_text() != before:
            problems.append(f"{name} changed since {previous}; add a new migration instead")
    old_storage = {}
    for name in ("postgres.py", "repository.py"):
        old_storage[name] = git("show", f"{previous}:{relative}/{name}", root=root).stdout
    with _snapshot(old_storage) as old:
        old_schema = schema_version(old)
    if schema_version(root / relative) < old_schema:
        problems.append(f"schema version went down from {old_schema} ({previous})")
    return problems


class _snapshot:
    def __init__(self, files):
        self.files = files

    def __enter__(self):
        import tempfile

        self.directory = tempfile.TemporaryDirectory()
        path = Path(self.directory.name)
        for name, text in self.files.items():
            (path / name).write_text(text)
        return path

    def __exit__(self, *exc):
        self.directory.cleanup()


# --- Build records and the manifest ---------------------------------------------


def platform_record(
    *,
    image,
    platform,
    reference,
    tag,
    build_mode,
    native_validation,
    compiler_version=None,
):
    """What one build job produced for one image on one platform."""
    if image not in IMAGES:
        raise ReleaseError(f"unknown image {image!r}")
    if platform not in PLATFORMS:
        raise ReleaseError(f"unsupported platform {platform!r}")
    if not DIGEST_REFERENCE.match(reference):
        raise ReleaseError(f"{reference!r} is not a repository@sha256 digest reference")
    if build_mode not in ("native", "emulated"):
        raise ReleaseError("build_mode must be native or emulated")
    if native_validation not in ("passed", "not-run"):
        raise ReleaseError("native_validation must be passed or not-run")
    if build_mode == "emulated" and native_validation == "passed":
        raise ReleaseError("an emulated build cannot claim native validation")
    return {
        "image": image,
        "platform": platform,
        "target": PLATFORMS[platform]["target"],
        "reference": reference,
        "tag": tag,
        "build_mode": build_mode,
        "native_validation": native_validation,
        "compiler_version": compiler_version,
    }


def assemble_manifest(
    *, version, revision, records, indexes, run_url=None, root=ROOT, platforms=None
):
    """Combine per-platform records and the multi-arch indexes into one manifest.

    ``platforms`` narrows the required builds (a local release builds only the platform
    its machine runs natively); by default every platform in PLATFORMS is required.
    """
    required = set(platforms or PLATFORMS)
    if not required <= set(PLATFORMS):
        raise ReleaseError(f"unsupported platforms {sorted(required - set(PLATFORMS))}")
    images = {}
    for name in IMAGES:
        if not DIGEST_REFERENCE.match(indexes.get(name, "")):
            raise ReleaseError(f"missing digest reference for the {name} index")
        platforms = {r["platform"]: r for r in records if r["image"] == name}
        if set(platforms) != required:
            raise ReleaseError(f"{name} needs exactly one build for each of {sorted(required)}")
        images[name] = {
            "index": indexes[name],
            "platforms": {
                platform: {key: value for key, value in record.items() if key != "image"}
                for platform, record in platforms.items()
            },
        }
    if not re.fullmatch(r"[0-9a-f]{40}", revision or ""):
        raise ReleaseError("revision must be a full git commit hash")
    return {
        "manifest_schema": MANIFEST_SCHEMA,
        "version": version,
        "tag": "v" + version,
        "source_revision": revision,
        "created_at": datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat(),
        "workflow_run": run_url,
        "database_schema_version": schema_version(root / STORAGE.relative_to(ROOT)),
        "contracts_sha256": contracts_sha256(root),
        "constraints_sha256": hashlib.sha256((root / "constraints.txt").read_bytes()).hexdigest(),
        "pyproject_sha256": hashlib.sha256((root / "pyproject.toml").read_bytes()).hexdigest(),
        "base_images": base_images(root),
        "images": images,
        "scans": {},
    }


def all_platform_references(manifest):
    for name, image in manifest["images"].items():
        for platform, record in image["platforms"].items():
            yield name, platform, record["reference"]


def split_reference(reference):
    repository, digest = reference.split("@", 1)
    return repository.split("/", 1)[1], digest


# --- Image scanning --------------------------------------------------------------


def load_allowlist(path=ALLOWLIST, today=None):
    """Accepted findings: {"id", "reason", "expires"}; expired entries no longer apply."""
    if not path.exists():
        return set()
    today = today or datetime.date.today()
    accepted = set()
    for entry in json.loads(path.read_text()).get("findings", []):
        if not entry.get("reason") or not entry.get("expires"):
            raise ReleaseError(f"allowlist entry {entry.get('id')} needs a reason and expiry")
        if datetime.date.fromisoformat(entry["expires"]) >= today:
            accepted.add(entry["id"])
    return accepted


def scan_findings(ecr, repository, digest, *, timeout=900, poll=10, sleep=time.sleep):
    """Wait for the push-time scan, then return its findings."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = ecr.describe_image_scan_findings(
                repositoryName=repository, imageId={"imageDigest": digest}
            )
        except ecr.exceptions.ScanNotFoundException:
            response = {"imageScanStatus": {"status": "PENDING"}}
        status = response["imageScanStatus"]["status"]
        if status in ("COMPLETE", "ACTIVE"):
            break
        if status not in ("IN_PROGRESS", "PENDING"):
            description = response["imageScanStatus"].get("description", "")
            raise ReleaseError(f"scan of {repository}@{digest} is {status}: {description}")
        if time.monotonic() > deadline:
            raise ReleaseError(f"scan of {repository}@{digest} did not finish in {timeout}s")
        sleep(poll)
    findings = list(response.get("imageScanFindings", {}).get("findings", []))
    token = response.get("nextToken")
    while token:
        response = ecr.describe_image_scan_findings(
            repositoryName=repository, imageId={"imageDigest": digest}, nextToken=token
        )
        findings += response.get("imageScanFindings", {}).get("findings", [])
        token = response.get("nextToken")
    return findings


def scan_summary(findings, accepted, blocking=BLOCKING_SEVERITIES):
    counts = {}
    for finding in findings:
        counts[finding["severity"]] = counts.get(finding["severity"], 0) + 1
    blocked = sorted(
        {f["name"] for f in findings if f["severity"] in blocking and f["name"] not in accepted}
    )
    return {"counts": counts, "blocking": blocked, "passed": not blocked}


def scan_manifest(manifest, ecr, accepted, **wait):
    for name, platform, reference in all_platform_references(manifest):
        repository, digest = split_reference(reference)
        summary = scan_summary(scan_findings(ecr, repository, digest, **wait), accepted)
        manifest["scans"][f"{name} {platform}"] = summary
    return manifest


# --- Promotion and rollback --------------------------------------------------------


def environment_settings(environment, config=CONFIG):
    path = config / f"{environment}.tfvars.json"
    if not path.exists():
        raise ReleaseError(f"unknown environment {environment!r}")
    return json.loads(path.read_text())


def promotion_problems(manifest, settings):
    """Reasons a release may not run in an environment; empty means promotable."""
    problems = []
    if manifest.get("manifest_schema") != MANIFEST_SCHEMA:
        problems.append("unsupported manifest schema")
    architecture = settings["worker_architecture"]
    platform = next(p for p, v in PLATFORMS.items() if v["worker_architecture"] == architecture)
    for name, image in manifest["images"].items():
        record = image["platforms"].get(platform)
        if record is None:
            problems.append(f"{name} has no {platform} image for {architecture} workers")
            continue
        if record["build_mode"] != "native" or record["native_validation"] != "passed":
            problems.append(
                f"{name} {platform} was not built and validated on native {architecture} "
                f"hardware ({record['build_mode']}, validation {record['native_validation']})"
            )
    expected = {f"{n} {p}" for n, p, _ in all_platform_references(manifest)}
    missing = sorted(expected - set(manifest.get("scans", {})))
    if missing:
        problems.append(f"images not scanned: {missing}")
    for key, summary in sorted(manifest.get("scans", {}).items()):
        if not summary["passed"]:
            problems.append(f"{key} has unaccepted findings {summary['blocking']}")
    return problems


def release_pointer(manifest, *, environment, actor=None, rolled_back_from=None):
    """The compact deployed-release record (fits a 4 KB standard SSM parameter)."""
    pointer = {
        "manifest_schema": manifest["manifest_schema"],
        "environment": environment,
        "version": manifest["version"],
        "source_revision": manifest["source_revision"],
        "database_schema_version": manifest["database_schema_version"],
        "contracts_sha256": manifest["contracts_sha256"],
        "images": {name: image["index"] for name, image in manifest["images"].items()},
        "promoted_at": datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat(),
        "promoted_by": actor,
    }
    if rolled_back_from:
        pointer["rolled_back_from"] = rolled_back_from
    if len(json.dumps(pointer, separators=(",", ":"))) > 4096:
        raise ReleaseError("release pointer exceeds the SSM standard parameter size")
    return pointer


def parameter_name(environment):
    return f"/{PROJECT}/{environment}/release"


def history(ssm, environment):
    """Deployed releases in this environment, oldest first."""
    entries = []
    paginator = ssm.get_paginator("get_parameter_history")
    try:
        for page in paginator.paginate(Name=parameter_name(environment)):
            entries += page["Parameters"]
    except ssm.exceptions.ParameterNotFound:
        return []
    entries.sort(key=lambda entry: entry["Version"])
    return [json.loads(entry["Value"]) for entry in entries]


def rollback_target(deployed, version=None):
    """The newest earlier release that can run on the environment's database schema.

    Migrations apply forward at startup, so the database is at the highest schema any
    deployed release used; an older build refuses a schema it does not know.
    """
    if not deployed:
        raise ReleaseError("nothing has been deployed to this environment")
    current = deployed[-1]
    database_schema = max(entry["database_schema_version"] for entry in deployed)
    seen = set()
    for entry in reversed(deployed[:-1]):
        if entry["version"] == current["version"] or entry["version"] in seen:
            continue
        seen.add(entry["version"])
        if version is not None and entry["version"] != version:
            continue
        if entry["database_schema_version"] < database_schema:
            raise ReleaseError(
                f"{entry['version']} supports schema {entry['database_schema_version']}, "
                f"but the database is at schema {database_schema}; it cannot be restored. "
                "Fix forward with a new release instead."
            )
        return entry
    wanted = f" {version}" if version else ""
    raise ReleaseError(f"no earlier release{wanted} to roll back to")


def put_pointer(ssm, environment, pointer):
    ssm.put_parameter(
        Name=parameter_name(environment),
        Value=json.dumps(pointer, separators=(",", ":"), sort_keys=True),
        Type="String",
        Tier="Standard",
        Overwrite=True,
        Description=f"Deployed release for {environment} (action S); history is the rollback list",
    )


def check_images_exist(ecr, references):
    for reference in references:
        repository, digest = split_reference(reference)
        try:
            ecr.describe_images(repositoryName=repository, imageIds=[{"imageDigest": digest}])
        except ecr.exceptions.ImageNotFoundException as error:
            raise ReleaseError(f"{reference} is not in ECR") from error


def promote(ssm, ecr, environment, manifest, settings, actor=None):
    if problems := promotion_problems(manifest, settings):
        raise ReleaseError("promotion blocked:\n  " + "\n  ".join(problems))
    check_images_exist(ecr, [image["index"] for image in manifest["images"].values()])
    deployed = history(ssm, environment)
    if deployed:
        database_schema = max(entry["database_schema_version"] for entry in deployed)
        if manifest["database_schema_version"] < database_schema:
            raise ReleaseError(
                f"{manifest['version']} supports schema {manifest['database_schema_version']} "
                f"but {environment} is at schema {database_schema}"
            )
    pointer = release_pointer(manifest, environment=environment, actor=actor)
    put_pointer(ssm, environment, pointer)
    return pointer


def rollback(ssm, ecr, environment, version=None, actor=None):
    deployed = history(ssm, environment)
    target = rollback_target(deployed, version)
    check_images_exist(ecr, target["images"].values())
    pointer = {
        **target,
        "promoted_at": datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat(),
        "promoted_by": actor,
        "rolled_back_from": deployed[-1]["version"],
    }
    put_pointer(ssm, environment, pointer)
    return pointer


def verify_deployed(ssm, environment, manifest):
    deployed = history(ssm, environment)
    if not deployed:
        raise ReleaseError(f"{environment} has no deployed release")
    current = deployed[-1]
    expected = {name: image["index"] for name, image in manifest["images"].items()}
    if current["version"] != manifest["version"] or current["images"] != expected:
        raise ReleaseError(
            f"{environment} runs {current['version']} {current['images']}, not "
            f"{manifest['version']} {expected}"
        )
    return current


# --- Rolling the environment to the pointer (actions T and U) ------------------------

TASK_DEFINITION_FIELDS = (
    "family",
    "taskRoleArn",
    "executionRoleArn",
    "networkMode",
    "containerDefinitions",
    "volumes",
    "placementConstraints",
    "requiresCompatibilities",
    "cpu",
    "memory",
    "runtimePlatform",
    "ephemeralStorage",
    "pidMode",
    "ipcMode",
    "proxyConfiguration",
)


def environment_config(ssm, environment):
    """The non-secret references the environment stack publishes (infra/aws outputs)."""
    try:
        value = ssm.get_parameter(Name=f"/{PROJECT}/{environment}/environment")
    except ssm.exceptions.ParameterNotFound as error:
        raise ReleaseError(
            f"{environment} has no infrastructure; run ./project infra up"
        ) from error
    config = json.loads(value["Parameter"]["Value"])
    if config.get("schema_version", 0) < 3 or "control_plane" not in config:
        raise ReleaseError(
            f"{environment} infrastructure predates the ECS control plane; re-apply it"
        )
    return config


def revision_with_image(definition, image):
    """A register_task_definition request equal to ``definition`` except for the image."""
    request = {key: definition[key] for key in TASK_DEFINITION_FIELDS if definition.get(key)}
    containers = []
    for container in definition["containerDefinitions"]:
        containers.append({**container, "image": image})
    request["containerDefinitions"] = containers
    return request


def roll_services(ecs, cluster, services, image, log=print):
    """Register a revision with ``image`` for each service still on another image."""
    rolled = []
    described = ecs.describe_services(cluster=cluster, services=services)["services"]
    for service in described:
        current = ecs.describe_task_definition(taskDefinition=service["taskDefinition"])
        definition = current["taskDefinition"]
        if all(c["image"] == image for c in definition["containerDefinitions"]):
            log(f"ECS {service['serviceName']}: already on {image}")
            continue
        revision = ecs.register_task_definition(**revision_with_image(definition, image))
        arn = revision["taskDefinition"]["taskDefinitionArn"]
        ecs.update_service(cluster=cluster, service=service["serviceName"], taskDefinition=arn)
        rolled.append(service["serviceName"])
        log(f"ECS {service['serviceName']}: rolling to {arn.rsplit('/', 1)[-1]}")
    return rolled


def rollout_problems(services, image_of):
    """Reasons the services are not (yet) running the released image steadily."""
    problems = []
    for service in services:
        name = service["serviceName"]
        primary = [d for d in service["deployments"] if d["status"] == "PRIMARY"]
        if not primary:
            problems.append(f"{name}: no primary deployment")
            continue
        deployment = primary[0]
        if deployment.get("rolloutState") == "FAILED":
            raise ReleaseError(
                f"{name}: rollout failed and ECS rolled it back "
                f"({deployment.get('rolloutStateReason', 'no reason given')})"
            )
        if len(service["deployments"]) > 1 or deployment.get("rolloutState") != "COMPLETED":
            problems.append(f"{name}: rollout {deployment.get('rolloutState', 'unknown')}")
        if service["runningCount"] != service["desiredCount"]:
            problems.append(f"{name}: {service['runningCount']}/{service['desiredCount']} running")
        if image_of(deployment["taskDefinition"]) is False:
            problems.append(f"{name}: runs another image")
    return problems


def wait_rollout(ecs, cluster, services, image, *, timeout=1500, poll=15, sleep=time.sleep):
    cache = {}

    def image_of(arn):
        if arn not in cache:
            definition = ecs.describe_task_definition(taskDefinition=arn)["taskDefinition"]
            cache[arn] = all(c["image"] == image for c in definition["containerDefinitions"])
        return cache[arn]

    deadline = time.monotonic() + timeout
    while True:
        described = ecs.describe_services(cluster=cluster, services=services)["services"]
        problems = rollout_problems(described, image_of)
        if not problems:
            return described
        if time.monotonic() > deadline:
            raise ReleaseError("services did not become stable:\n  " + "\n  ".join(problems))
        sleep(poll)


def target_problems(elbv2, target_group_arn, expected):
    """With the client API enabled, every coordinator target must pass the gRPC check."""
    if not target_group_arn:
        return []
    states = [
        t["TargetHealth"]["State"]
        for t in elbv2.describe_target_health(TargetGroupArn=target_group_arn)[
            "TargetHealthDescriptions"
        ]
    ]
    healthy = states.count("healthy")
    if healthy < expected:
        return [f"load balancer: {healthy} healthy coordinator targets, expected {expected}"]
    return []


def refresh_workers(autoscaling, group, *, wait=True, timeout=3600, poll=30, sleep=time.sleep):
    """Replace worker hosts so they boot on the pointer's images, draining each first."""
    described = autoscaling.describe_auto_scaling_groups(AutoScalingGroupNames=[group])
    groups = described["AutoScalingGroups"]
    if not groups or groups[0]["DesiredCapacity"] == 0:
        return "skipped: no worker hosts"
    refresh = autoscaling.start_instance_refresh(
        AutoScalingGroupName=group,
        Strategy="Rolling",
        Preferences={
            "MinHealthyPercentage": 100,
            "MaxHealthyPercentage": 200,
            "InstanceWarmup": 300,
            "SkipMatching": False,
        },
    )["InstanceRefreshId"]
    if not wait:
        return f"started {refresh}"
    deadline = time.monotonic() + timeout
    while True:
        status = autoscaling.describe_instance_refreshes(
            AutoScalingGroupName=group, InstanceRefreshIds=[refresh]
        )["InstanceRefreshes"][0]
        if status["Status"] == "Successful":
            return f"refreshed ({refresh})"
        if status["Status"] in ("Failed", "Cancelled", "RollbackSuccessful", "RollbackFailed"):
            raise ReleaseError(
                f"worker refresh {status['Status']}: {status.get('StatusReason', '')}"
            )
        if time.monotonic() > deadline:
            raise ReleaseError(f"worker refresh {refresh} still {status['Status']}")
        sleep(poll)


def deploy(clients, environment, *, workers=True, log=print, **wait):
    """Roll the control plane and the workers to the release the pointer names."""
    ssm, ecs, elbv2, autoscaling = clients
    deployed = history(ssm, environment)
    if not deployed:
        raise ReleaseError(f"nothing promoted to {environment}")
    current = deployed[-1]
    config = environment_config(ssm, environment)
    plane = config["control_plane"]
    if not plane["release_ready"]:
        raise ReleaseError(
            f"{environment} was applied before its first release; run "
            f"./project infra up --env {environment} once so services get a desired count"
        )
    image = current["images"]["app"]
    roll_services(ecs, plane["cluster"], plane["services"], image, log=log)
    described = wait_rollout(ecs, plane["cluster"], plane["services"], image, **wait)
    coordinators = next(s for s in described if s["serviceName"] == "coordinator")
    if problems := target_problems(elbv2, plane["target_group_arn"], coordinators["desiredCount"]):
        raise ReleaseError("; ".join(problems))
    log(f"ECS: {len(described)} services on {current['version']}")
    if workers:
        log(f"workers: {refresh_workers(autoscaling, config['workers']['auto_scaling_group'])}")
    return current


def verify_rollout(clients, environment, manifest):
    """The pointer names the manifest, and every service runs it steadily and healthily."""
    ssm, ecs, elbv2, _ = clients
    current = verify_deployed(ssm, environment, manifest)
    plane = environment_config(ssm, environment)["control_plane"]
    image = current["images"]["app"]
    described = ecs.describe_services(cluster=plane["cluster"], services=plane["services"])
    cache = {}

    def image_of(arn):
        if arn not in cache:
            definition = ecs.describe_task_definition(taskDefinition=arn)["taskDefinition"]
            cache[arn] = all(c["image"] == image for c in definition["containerDefinitions"])
        return cache[arn]

    problems = rollout_problems(described["services"], image_of)
    coordinators = next(s for s in described["services"] if s["serviceName"] == "coordinator")
    problems += target_problems(elbv2, plane["target_group_arn"], coordinators["desiredCount"])
    if problems:
        raise ReleaseError("deployment not verified:\n  " + "\n  ".join(problems))
    return current


# --- Local release (no GitHub Actions) --------------------------------------------------
#
# The same gates as release.yml, run on the operator's machine with their own AWS
# credentials: a committed source tree, native builds for the platform the environment's
# workers run (never emulated), the native sandbox tests against the candidate images,
# the ECR scan gate, then promotion and deployment. Only that one platform is built.

LOCAL_RELEASES = ROOT / "var" / "releases"
DOCKER_PLATFORMS = {
    "aarch64": "linux/arm64",
    "arm64": "linux/arm64",
    "x86_64": "linux/amd64",
    "amd64": "linux/amd64",
}
VALIDATION_SUITES = (
    "tests/test_correctness_domains_docker.py",
    "tests/test_measurement_tools_docker.py",
)


def run_command(command, *, run=subprocess.run, capture=False, env=None, stdin=None, root=ROOT):
    result = run(
        command, cwd=root, check=False, text=True, capture_output=capture, env=env, input=stdin
    )
    if result.returncode:
        detail = f": {result.stderr.strip()[-500:]}" if capture and result.stderr else ""
        raise ReleaseError(f"{' '.join(command[:3])} exited with {result.returncode}{detail}")
    return result.stdout if capture else None


def local_platform(settings, *, run=subprocess.run):
    """The Docker platform this machine builds natively; it must be the workers' one."""
    machine = run_command(
        ["docker", "info", "--format", "{{.Architecture}}"], run=run, capture=True
    ).strip()
    platform = DOCKER_PLATFORMS.get(machine)
    wanted = next(
        p
        for p, v in PLATFORMS.items()
        if v["worker_architecture"] == settings["worker_architecture"]
    )
    if platform != wanted:
        raise ReleaseError(
            f"Docker here builds {platform or machine} natively, but the workers run {wanted}; "
            "a release is never built under emulation"
        )
    return platform


def local_preflight(ssm, ecr, environment, version, *, root=ROOT):
    """Refuse a dirty tree, a version already released and a changed released migration."""
    if git("status", "--porcelain", root=root).stdout.strip():
        raise ReleaseError("commit or stash your changes first: a release records one commit")
    revision = git("rev-parse", "HEAD", root=root).stdout.strip()
    deployed = history(ssm, environment)
    if any(entry["version"] == version for entry in deployed):
        raise ReleaseError(f"{version} is already released; bump version in pyproject.toml")
    for image in IMAGES:
        try:
            ecr.describe_images(
                repositoryName=f"{PROJECT}/{image}", imageIds=[{"imageTag": f"v{version}"}]
            )
        except ecr.exceptions.ImageNotFoundException:
            continue
        raise ReleaseError(
            f"{PROJECT}/{image}:v{version} already exists (tags are immutable); bump the version"
        )
    if deployed:
        previous = deployed[-1]["source_revision"]
        if git("cat-file", "-e", f"{previous}^{{commit}}", root=root, check=False).returncode:
            raise ReleaseError(
                f"the deployed revision {previous[:12]} is not in this clone; fetch it first "
                "so released migrations can be checked"
            )
        if problems := migration_problems(previous, root):
            raise ReleaseError("migration check failed:\n  " + "\n  ".join(problems))
    return revision


def build_candidates(version, revision, platform, *, run=subprocess.run, log=print):
    target = PLATFORMS[platform]["target"]
    arguments = [
        "--platform", platform,
        "--build-arg", f"RELEASE_VERSION={version}",
        "--build-arg", f"SOURCE_REVISION={revision}",
        "--build-arg", "BUILD_MODE=native",
        # No attestation manifests: the pushed image must be a plain single-platform
        # manifest, which ECR basic scanning (the scan gate) can scan.
        "--provenance=false", "--sbom=false",
    ]  # fmt: skip
    log(f"building app and compiler images for {platform} (the first build takes a while)")
    run_command(
        [
            "docker",
            "build",
            *arguments,
            "--file",
            "Dockerfile",
            "--tag",
            "release/app:candidate",
            ".",
        ],
        run=run,
    )
    run_command(
        [
            "docker", "build", *arguments, "--file", "docker/compiler.Dockerfile",
            "--build-arg", f"EXECUTION_TARGET={target}", "--tag", "release/compiler:candidate", ".",
        ],
        run=run,
    )  # fmt: skip


def validate_candidates(platform, *, unit_tests=True, run=subprocess.run, log=print, root=ROOT):
    """The release workflow's native validation, plus the unit tests when asked."""
    import os

    target = PLATFORMS[platform]["target"]
    run_command(
        [
            "docker", "run", "--rm", "--entrypoint", "python", "release/app:candidate", "-c",
            "import compiler_optimizer.runtime, compiler_optimizer.web.app, psycopg",
        ],
        run=run,
    )  # fmt: skip
    if unit_tests:
        log("running the unit tests")
        ignore = []
        if not (root / "build" / "bin" / "sum-array").exists():
            log("  (tests/test_example.py skipped: build the examples with CMake to include it)")
            ignore = ["--ignore=tests/test_example.py"]
        run_command(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:warnings",
                "-m",
                "not docker",
                *ignore,
            ],
            run=run,
        )
    suites = list(VALIDATION_SUITES)
    if target == "linux-x86_64":
        suites.append("tests/test_baseline_docker.py")
    log(f"validating the sandbox natively on {target}")
    env = {
        **os.environ,
        "BASELINE_DOCKER_TESTS": "1",
        "COMPILER_IMAGE": "release/compiler:candidate",
        "COMPILER_TARGET": target,
    }
    run_command(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:warnings", "-m", "docker", *suites],
        run=run,
        env=env,
    )


CREDENTIAL_HELPER = "cmpe273-release"
# Docker's credential-helper protocol: `get` reads a registry on stdin and prints its
# login as JSON; `store` and `erase` are accepted and ignored.
HELPER_SCRIPT = """#!/bin/sh
here=$(dirname "$0")
case "$1" in
  get)
    read -r server
    registry=$(cat "$here/registry")
    if [ "${server#https://}" = "$registry" ]; then
      cat "$here/credential.json"
    else
      echo "credentials not found in native keychain"
      exit 1
    fi ;;
  *) cat >/dev/null ;;
esac
"""


class registry_session:
    """A throwaway Docker client config for the pushes, without `docker login`.

    The operator's own config may keep logins in an OS credential store (the macOS
    Keychain) that refuses non-interactive use, and Docker for Mac falls back to it
    whenever no store is named. The temporary config names a credential helper in the
    same private directory that serves the 12-hour ECR token from a 0600 file; the whole
    directory is deleted after the push. The current Docker endpoint is pinned so the
    same engine (and its built images) is used.
    """

    def __init__(self, run=subprocess.run):
        self.run = run

    def __enter__(self):
        import os
        import tempfile

        host = run_command(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            run=self.run,
            capture=True,
        ).strip()
        self.directory = tempfile.TemporaryDirectory(prefix="release-docker-")
        path = Path(self.directory.name)
        os.chmod(path, 0o700)
        (path / "config.json").write_text(json.dumps({"credsStore": CREDENTIAL_HELPER}) + "\n")
        helper = path / f"docker-credential-{CREDENTIAL_HELPER}"
        helper.write_text(HELPER_SCRIPT)
        os.chmod(helper, 0o700)
        return {
            **os.environ,
            "DOCKER_CONFIG": str(path),
            "DOCKER_HOST": host,
            "PATH": f"{path}{os.pathsep}{os.environ.get('PATH', '')}",
        }

    def __exit__(self, *exc):
        self.directory.cleanup()


def ecr_login(ecr, env):
    """Give the session's credential helper the ECR login; returns the registry host."""
    import base64
    import os

    data = ecr.get_authorization_token()["authorizationData"][0]
    user, password = base64.b64decode(data["authorizationToken"]).decode().split(":", 1)
    registry = data["proxyEndpoint"].removeprefix("https://")
    directory = Path(env["DOCKER_CONFIG"])
    (directory / "registry").write_text(registry + "\n")
    descriptor = os.open(directory / "credential.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump({"ServerURL": registry, "Username": user, "Secret": password}, output)
    return registry


def push_with_retries(
    reference,
    *,
    platform=None,
    run=subprocess.run,
    env=None,
    log=print,
    attempts=4,
    sleep=time.sleep,
):
    """Layer uploads through Docker Desktop's proxy to ECR fail intermittently (dropped
    connections, "First byte of the layer part" errors); a push is idempotent, so retry."""
    for attempt in range(1, attempts + 1):
        try:
            # With the containerd image store a plain push sends a multi-platform index;
            # --platform sends that platform's image manifest alone.
            options = ["--platform", platform] if platform else []
            return run_command(["docker", "push", "--quiet", *options, reference], run=run, env=env)
        except ReleaseError as error:
            if attempt == attempts:
                raise
            log(f"push of {reference} failed ({error}); retrying ({attempt}/{attempts - 1})")
            sleep(5 * attempt)


def push_candidates(registry, version, platform, *, run=subprocess.run, log=print, env=None):
    """Push per-platform and version tags; return build records and index references."""
    arch = PLATFORMS[platform]["arch"]
    compiler_version = run_command(
        [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "clang-18",
            "release/compiler:candidate",
            "--version",
        ],
        run=run,
        capture=True,
    ).splitlines()[0]
    records, indexes = [], {}
    for image in IMAGES:
        repository = f"{registry}/{PROJECT}/{image}"
        tag = f"v{version}-{arch}"
        for name in (tag, f"v{version}"):
            run_command(
                ["docker", "tag", f"release/{image}:candidate", f"{repository}:{name}"], run=run
            )
            push_with_retries(f"{repository}:{name}", platform=platform, run=run, env=env, log=log)
        digests = run_command(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{json .RepoDigests}}",
                f"{repository}:{tag}",
            ],
            run=run,
            capture=True,
        )
        reference = next((d for d in json.loads(digests) if d.startswith(f"{repository}@")), None)
        if not reference:
            raise ReleaseError(f"no pushed digest for {repository}:{tag}")
        log(f"pushed {reference}")
        records.append(
            platform_record(
                image=image,
                platform=platform,
                reference=reference,
                tag=tag,
                build_mode="native",
                native_validation="passed",
                compiler_version=compiler_version if image == "compiler" else None,
            )
        )
        # One platform: the version tag names the same image, so it is the "index".
        indexes[image] = reference
    return records, indexes


def local_release(
    clients, environment, *, unit_tests=True, deploy_after=True, run=subprocess.run, log=print
):
    ssm, ecr, ecs, elbv2, autoscaling, sts = clients
    settings = environment_settings(environment)
    version = project_version()
    platform = local_platform(settings, run=run)
    revision = local_preflight(ssm, ecr, environment, version)
    actor = "local:" + sts.get_caller_identity()["Arn"].rsplit("/", 1)[-1]
    log(f"RELEASE {version} from {revision[:12]} for {environment} ({platform})")
    build_candidates(version, revision, platform, run=run, log=log)
    validate_candidates(platform, unit_tests=unit_tests, run=run, log=log)
    with registry_session(run) as env:
        registry = ecr_login(ecr, env)
        records, indexes = push_candidates(registry, version, platform, run=run, log=log, env=env)
    manifest = assemble_manifest(
        version=version, revision=revision, records=records, indexes=indexes, platforms=[platform]
    )
    manifest["build_source"] = actor
    path = LOCAL_RELEASES / f"v{version}" / "release-manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    log("waiting for the ECR vulnerability scans")
    scan_manifest(manifest, ecr, load_allowlist())
    _write(path, manifest)
    log(f"MANIFEST: {path}")
    pointer = promote(ssm, ecr, environment, manifest, settings, actor)
    log(f"PROMOTED: {pointer['version']} to {environment}")
    if not deploy_after:
        return pointer, "promoted"
    try:
        ready = environment_config(ssm, environment)["control_plane"]["release_ready"]
    except ReleaseError:
        ready = False
    if not ready:
        log(
            f"NEXT: ./project infra up --env {environment} starts the services on this release "
            "(they stay at zero until an environment is applied with a release)"
        )
        return pointer, "promoted"
    deploy((ssm, ecs, elbv2, autoscaling), environment, log=log)
    verify_rollout((ssm, ecs, elbv2, autoscaling), environment, manifest)
    return pointer, "deployed"


# --- Command line ----------------------------------------------------------------


def _region():
    return json.loads((CONFIG / "release.tfvars.json").read_text())["region"]


# --- Monitoring images ---------------------------------------------------------------------

MONITORING_IMAGES = ("prometheus", "grafana")
COMPOSE = ROOT / "compose.yaml"
# Grafana 13 downloads its data-source plugins at startup; the AWS task has no internet
# route, so these are built into the mirrored image (monitoring/aws/grafana.Dockerfile).
GRAFANA_PLUGINS = {"prometheus": "13.3.2"}
GRAFANA_DOCKERFILE = ROOT / "monitoring" / "aws" / "grafana.Dockerfile"


def grafana_tag(version, plugins=GRAFANA_PLUGINS):
    return version + "".join(f"-{name}-{plugins[name]}" for name in sorted(plugins))


def pinned_monitoring_images(compose=COMPOSE):
    """The upstream Prometheus and Grafana images compose.yaml pins: {name: (ref, tag)}.
    The ECR tag is the upstream version with a leading v (the environment's default
    monitoring_images)."""
    text = Path(compose).read_text()
    pinned = {}
    for name in MONITORING_IMAGES:
        match = re.search(rf"image:\s*(\S+/{name}):(v?[0-9][0-9.]*)@(sha256:[0-9a-f]{{64}})", text)
        if not match:
            raise ReleaseError(f"compose.yaml pins no {name} image by digest")
        repository, version, digest = match.groups()
        tag = "v" + version.removeprefix("v")
        pinned[name] = (f"{repository}@{digest}", grafana_tag(tag) if name == "grafana" else tag)
    return pinned


def mirror_monitoring(ecr, environment, *, run=subprocess.run, log=print, wait_scan=True):
    """Copy the pinned upstream images for the environment's CPU into ECR; the private
    subnets cannot reach Docker Hub. Existing tags are left alone (tags are immutable)."""
    settings = environment_settings(environment)
    platform = next(
        p
        for p, v in PLATFORMS.items()
        if v["worker_architecture"] == settings["worker_architecture"]
    )
    copied = {}
    with registry_session(run) as env:
        registry = ecr_login(ecr, env)
        for name, (upstream, tag) in pinned_monitoring_images().items():
            repository = f"{PROJECT}/{name}"
            try:
                found = ecr.describe_images(
                    repositoryName=repository, imageIds=[{"imageTag": tag}]
                )["imageDetails"][0]
                log(f"{repository}:{tag} already mirrored ({found['imageDigest']})")
                copied[name] = found["imageDigest"]
                continue
            except ecr.exceptions.ImageNotFoundException:
                pass
            target = f"{registry}/{repository}:{tag}"
            log(f"mirroring {upstream} ({platform}) to {target}")
            run_command(["docker", "pull", "--quiet", "--platform", platform, upstream], run=run)
            if name == "grafana":
                plugins = " ".join(f"{k}@{v}" for k, v in sorted(GRAFANA_PLUGINS.items()))
                run_command(
                    [
                        "docker",
                        "build",
                        "--quiet",
                        "--platform",
                        platform,
                        "--provenance=false",
                        "--sbom=false",
                        "--build-arg",
                        f"BASE={upstream}",
                        "--build-arg",
                        f"PLUGINS={plugins}",
                        "--file",
                        str(GRAFANA_DOCKERFILE),
                        "--tag",
                        target,
                        str(GRAFANA_DOCKERFILE.parent),
                    ],
                    run=run,
                )
            else:
                run_command(["docker", "tag", upstream, target], run=run)
            push_with_retries(target, platform=platform, run=run, env=env, log=log)
            copied[name] = ecr.describe_images(
                repositoryName=repository, imageIds=[{"imageTag": tag}]
            )["imageDetails"][0]["imageDigest"]
        if wait_scan:
            for name, digest in copied.items():
                findings = scan_findings(ecr, f"{PROJECT}/{name}", digest)
                summary = scan_summary(findings, accepted=set())
                log(f"scan {name}: {summary['counts'] or 'no findings'}")
    return copied


def _clients(names):
    try:
        import boto3
    except ImportError as error:
        raise ReleaseError("boto3 is required: pip install -e '.[aws]'") from error
    session = boto3.session.Session(region_name=_region())
    return [session.client(name) for name in names]


def _write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="./project release", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    tag = sub.add_parser("check-tag", help="tag matches pyproject version and migrations")
    tag.add_argument("--ref", required=True)

    record = sub.add_parser("record", help="write one image/platform build record")
    record.add_argument("--image", choices=IMAGES, required=True)
    record.add_argument("--platform", choices=sorted(PLATFORMS), required=True)
    record.add_argument("--reference", required=True)
    record.add_argument("--tag", required=True)
    record.add_argument("--build-mode", choices=("native", "emulated"), required=True)
    record.add_argument("--native-validation", choices=("passed", "not-run"), required=True)
    record.add_argument("--compiler-version")
    record.add_argument("--output", required=True)

    assemble = sub.add_parser("assemble", help="combine build records into a manifest")
    assemble.add_argument("--ref", required=True)
    assemble.add_argument("--revision", required=True)
    assemble.add_argument("--records", type=Path, required=True)
    assemble.add_argument("--index", action="append", default=[], metavar="IMAGE=REF")
    assemble.add_argument("--run-url")
    assemble.add_argument("--output", required=True)

    scan = sub.add_parser("scan", help="wait for ECR scans and record them in the manifest")
    scan.add_argument("--manifest", required=True)

    for name, text in (
        ("promote", "deploy a scanned, validated release to an environment"),
        ("verify", "confirm an environment runs this manifest's release"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("--env", required=True)
        command.add_argument("--manifest", required=True)
        command.add_argument("--actor")

    roll = sub.add_parser("deploy", help="roll ECS services and worker hosts to the pointer")
    roll.add_argument("--env", required=True)
    roll.add_argument("--skip-workers", action="store_true")

    back = sub.add_parser("rollback", help="restore the previous schema-compatible release")
    back.add_argument("--env", required=True)
    back.add_argument("--to", metavar="VERSION")
    back.add_argument("--actor")

    status = sub.add_parser("status", help="show an environment's release history")
    status.add_argument("--env", required=True)

    mirror = sub.add_parser(
        "mirror-monitoring",
        help="copy the Prometheus and Grafana images pinned in compose.yaml into ECR",
    )
    mirror.add_argument("--env", required=True, help="environment whose CPU architecture to copy")

    local = sub.add_parser(
        "local", help="build, validate, scan, promote and deploy from this machine"
    )
    local.add_argument("--env", required=True)
    local.add_argument("--skip-unit-tests", action="store_true")
    local.add_argument("--no-deploy", action="store_true", help="promote only")

    args = parser.parse_args(argv)
    try:
        if args.command == "check-tag":
            version = release_version(args.ref)
            previous = previous_release_tag(version)
            if problems := migration_problems(previous):
                raise ReleaseError("migration check failed:\n  " + "\n  ".join(problems))
            print(f"RELEASE {version}: previous {previous or 'none'}, schema {schema_version()}")
        elif args.command == "record":
            _write(
                args.output,
                platform_record(
                    image=args.image,
                    platform=args.platform,
                    reference=args.reference,
                    tag=args.tag,
                    build_mode=args.build_mode,
                    native_validation=args.native_validation,
                    compiler_version=args.compiler_version,
                ),
            )
        elif args.command == "assemble":
            records = [json.loads(p.read_text()) for p in sorted(args.records.rglob("*.json"))]
            indexes = dict(item.split("=", 1) for item in args.index)
            manifest = assemble_manifest(
                version=release_version(args.ref),
                revision=args.revision,
                records=records,
                indexes=indexes,
                run_url=args.run_url,
            )
            _write(args.output, manifest)
            print(f"MANIFEST: {args.output}")
        elif args.command == "scan":
            (ecr,) = _clients(["ecr"])
            manifest = json.loads(Path(args.manifest).read_text())
            scan_manifest(manifest, ecr, load_allowlist())
            _write(args.manifest, manifest)
            print(json.dumps(manifest["scans"], indent=2, sort_keys=True))
            failed = [k for k, v in manifest["scans"].items() if not v["passed"]]
            if failed:
                raise ReleaseError(f"blocking findings in {failed}; see scan-allowlist.json")
        elif args.command == "promote":
            ssm, ecr = _clients(["ssm", "ecr"])
            manifest = json.loads(Path(args.manifest).read_text())
            pointer = promote(
                ssm, ecr, args.env, manifest, environment_settings(args.env), args.actor
            )
            print(f"PROMOTED: {pointer['version']} to {args.env}")
        elif args.command == "verify":
            clients = _clients(["ssm", "ecs", "elbv2", "autoscaling"])
            current = verify_rollout(clients, args.env, json.loads(Path(args.manifest).read_text()))
            print(f"VERIFIED: {args.env} runs {current['version']} on every service")
        elif args.command == "deploy":
            clients = _clients(["ssm", "ecs", "elbv2", "autoscaling"])
            current = deploy(clients, args.env, workers=not args.skip_workers)
            print(f"DEPLOYED: {current['version']} to {args.env}")
        elif args.command == "rollback":
            ssm, ecr = _clients(["ssm", "ecr"])
            pointer = rollback(ssm, ecr, args.env, args.to, args.actor)
            print(f"ROLLED BACK: {args.env} to {pointer['version']}")
        elif args.command == "local":
            clients = _clients(["ssm", "ecr", "ecs", "elbv2", "autoscaling", "sts"])
            pointer, outcome = local_release(
                clients,
                args.env,
                unit_tests=not args.skip_unit_tests,
                deploy_after=not args.no_deploy,
            )
            print(f"{outcome.upper()}: {pointer['version']} in {args.env}")
        elif args.command == "mirror-monitoring":
            (ecr,) = _clients(["ecr"])
            for name, digest in mirror_monitoring(ecr, args.env).items():
                print(f"MIRRORED: {name} {digest}")
        elif args.command == "status":
            (ssm,) = _clients(["ssm"])
            for entry in history(ssm, args.env):
                source = entry.get("rolled_back_from")
                note = f" (rollback from {source})" if source else ""
                print(
                    f"{entry['promoted_at']}  {entry['version']}  schema "
                    f"{entry['database_schema_version']}  {entry['source_revision'][:12]}{note}"
                )
    except ReleaseError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
