"""Generate bounded inputs and freeze observations from the original sandbox."""

import base64
import hashlib
import json
import random
from dataclasses import replace

from compiler_optimizer.shared.manifest import require
from compiler_optimizer.shared.snippet import WORKLOAD_KINDS, validate_design
from compiler_optimizer.shared.v1 import contracts_pb2 as pb

MAX_INPUT = 160 * 1024
MAX_STREAM = 16 * 1024


def workload_input(recipe, seed):
    if isinstance(recipe, str):
        return recipe.encode()
    rng = random.Random(seed)
    values = [rng.randint(recipe["low"], recipe["high"]) for _ in range(recipe["length"])]
    if recipe["order"] != "random":
        values.sort(reverse=recipe["order"] == "descending")
    return f"{len(values)}\n{' '.join(map(str, values))}\n".encode()


def fixture(package, identifier, stdin, args):
    path = "verification.stdin"
    return (
        pb.TestCase(id=identifier, stdin=path, args=args),
        replace(package, files={**package.files, path: stdin}),
    )


def observe(invocation):
    code = invocation.returncode
    if not 0 <= code <= 255 or invocation.failure != ("nonzero_exit" if code else None):
        return None
    if max(len(invocation.stdout), len(invocation.stderr)) > MAX_STREAM:
        return None
    if any(
        marker in invocation.stderr
        for marker in (
            b"runtime error:",
            b"ERROR: AddressSanitizer",
            b"LeakSanitizer",
            b"UndefinedBehaviorSanitizer",
        )
    ):
        return None
    return {
        "exit_code": code,
        "stdout": base64.b64encode(invocation.stdout).decode(),
        "stderr": base64.b64encode(invocation.stderr).decode(),
    }


def matches_reference(plan, invocation, reference):
    actual = observe(invocation)
    return (
        actual is not None
        and actual["exit_code"] == reference["exit_code"]
        and actual["stderr"] == reference["stderr"]
        and (
            actual["stdout"] == reference["stdout"]
            or plan.matches(invocation.stdout, base64.b64decode(reference["stdout"]))
        )
    )


def validate_frozen(cases):
    require(isinstance(cases, list) and len(cases) <= 10, "invalid frozen workloads")
    for index, case in enumerate(cases):
        require(
            isinstance(case, dict)
            and set(case) == {"id", "kind", "shape", "args", "stdin", "reference"}
            and case["id"] == f"inferred-{index + 1}"
            and case["kind"] in WORKLOAD_KINDS,
            "invalid frozen workload",
        )
        # Reuse the same metadata and argv validation for persisted workloads.
        validate_design(
            [{**{key: case[key] for key in ("shape", "args")}, "kind": "holdout", "input": ""}]
        )
        ref = case["reference"]
        require(
            isinstance(ref, dict)
            and set(ref) == {"exit_code", "stdout", "stderr"}
            and type(ref["exit_code"]) is int
            and 0 <= ref["exit_code"] <= 255
            and (ref["exit_code"] == 0 or case["kind"] in ("error", "holdout")),
            "invalid workload reference",
        )
        for value, limit in (
            (case["stdin"], MAX_INPUT),
            (ref["stdout"], MAX_STREAM),
            (ref["stderr"], MAX_STREAM),
        ):
            require(
                isinstance(value, str) and len(value) <= 4 * ((limit + 2) // 3),
                "workload data too large",
            )
            require(len(base64.b64decode(value, validate=True)) <= limit, "workload data too large")
    require(not cases or any(case["kind"] == "holdout" for case in cases), "missing frozen holdout")
    return tuple(cases)


def freeze_workloads(package, plan, runner, analysis, binary, extra_excluded=()):
    from compiler_optimizer.workers.verification_plan import generate_cases

    designs = validate_design(analysis.get("workload_design", []))
    if not designs or plan.workloads or analysis["inferred_behavior"]["kind"] != "program":
        return plan
    existing = generate_cases(package, plan)
    known = {(case.stdin, case.args) for case in existing}
    known.update(extra_excluded)
    instrumented = runner.compile(package, build_profile=plan.sanitizer)
    if instrumented.failure or not instrumented.binary:
        return plan
    frozen = []
    # Reserve room within the existing verification contract's additional-test cap.
    remaining = 32 - (len(existing) - len(package.manifest.tests))
    for design in sorted(designs, key=lambda item: item["kind"] == "holdout"):
        kind, args = design["kind"], tuple(design["args"])
        if kind != "holdout" and remaining <= 0:
            continue
        seed = hashlib.sha256(json.dumps(design, sort_keys=True).encode()).digest()
        stdin = workload_input(design["input"], seed)
        if (stdin, args) in known:
            continue
        identifier = f"inferred-{len(frozen) + 1}"
        if any(case.id == identifier for case in existing):
            return plan
        case, executable = fixture(package, identifier, stdin, args)
        reference = observe(runner.execute(binary, case, executable))
        if reference is None or (reference["exit_code"] and kind not in ("error", "holdout")):
            continue
        checked = runner.execute(
            instrumented.binary, case, executable, build_profile=plan.sanitizer
        )
        if not matches_reference(plan, checked, reference):
            continue
        known.add((stdin, args))
        if kind != "holdout":
            remaining -= 1
        recipe = design["input"]
        shape = (
            f"{recipe['length']} integers, {recipe['order']}, "
            f"values in [{recipe['low']}, {recipe['high']}]"
            if isinstance(recipe, dict)
            else f"{len(stdin)} stdin bytes, {len(args)} arguments. {design['shape']}"
        )
        frozen.append(
            {
                "id": identifier,
                "kind": kind,
                "shape": shape[:240],
                "args": list(args),
                "stdin": base64.b64encode(stdin).decode(),
                "reference": reference,
            }
        )
    if not any(case["kind"] == "holdout" for case in frozen):
        return plan
    return replace(plan, workloads=validate_frozen(frozen))
