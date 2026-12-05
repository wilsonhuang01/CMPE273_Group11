"""Measure original workloads and optionally attribute CPU time to libc scanf."""

import base64
import json
import re
from dataclasses import replace

from google.protobuf.json_format import MessageToDict

from compiler_optimizer.shared.baseline_profile import MAX_PROFILE_CASES, seconds
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.workers.docker_runner import InfrastructureError
from compiler_optimizer.workers.package import package_from_files
from compiler_optimizer.workers.workloads import fixture, matches_reference

PROFILE_SOURCE = "optimizer-baseline-profile.c"
SCANF_RESULT = re.compile(rb"\noptimizer-scanf-profile: ([0-9]{1,19}) ([0-9]{1,19})\n\Z")
SCANF_PROBE = rb"""
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>

static _Atomic unsigned long long calls;
static _Atomic unsigned long long cpu_nanoseconds;

static unsigned long long thread_cpu_ns(void) {
    struct timespec time;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &time) != 0) return 0;
    return (unsigned long long)time.tv_sec * 1000000000ULL + time.tv_nsec;
}

int scanf(const char *format, ...) {
    va_list args;
    va_start(args, format);
    int saved_errno = errno;
    unsigned long long start = thread_cpu_ns();
    errno = saved_errno;
    int result = vscanf(format, args);
    saved_errno = errno;
    unsigned long long end = thread_cpu_ns();
    va_end(args);
    if (start && end > start)
        atomic_fetch_add_explicit(&cpu_nanoseconds, end - start, memory_order_relaxed);
    atomic_fetch_add_explicit(&calls, 1, memory_order_relaxed);
    errno = saved_errno;
    return result;
}

__attribute__((destructor)) static void report_scanf(void) {
    unsigned long long count = atomic_load_explicit(&calls, memory_order_relaxed);
    unsigned long long elapsed = atomic_load_explicit(&cpu_nanoseconds, memory_order_relaxed);
    if (count) fprintf(stderr, "\noptimizer-scanf-profile: %llu %llu\n", count, elapsed);
}
"""


def scanf_probe(package, runner):
    if (
        package.manifest.language != "c17"
        or PROFILE_SOURCE in package.files
        or not any(re.search(rb"\bscanf\s*\(", source) for source in package.sources.values())
    ):
        return None
    manifest = MessageToDict(
        package.manifest,
        preserving_proto_field_name=True,
        always_print_fields_with_no_presence=True,
    )
    manifest["sources"].append(PROFILE_SOURCE)
    limits = manifest["limits"]
    limits["compile_wall_seconds"] = min(limits["compile_wall_seconds"], 5)
    try:
        probe_package = package_from_files(
            {
                **package.files,
                "submission.json": json.dumps(manifest).encode(),
                PROFILE_SOURCE: SCANF_PROBE,
            }
        )
        compiled = runner.compile(probe_package)
    except (ContractError, InfrastructureError):
        return None
    return compiled.binary if not compiled.failure else None


def scanf_sample(runner, probe, case, workload, original):
    try:
        invocation = runner.execute(probe, case, workload)
    except InfrastructureError:
        return None
    result = SCANF_RESULT.search(invocation.stderr)
    if (
        invocation.failure
        or invocation.returncode != original.returncode
        or invocation.stdout != original.stdout
        or result is None
        or invocation.stderr[: result.start()] != original.stderr
        or not seconds(invocation.cpu_seconds)
    ):
        return None
    calls, elapsed = map(int, result.groups())
    cpu = elapsed / 1e9
    if 0 < calls < 2**63 and 0 < cpu <= invocation.cpu_seconds:
        return {
            "calls": calls,
            "cpu_seconds": cpu,
            "profiled_process_cpu_seconds": invocation.cpu_seconds,
        }
    return None


def profile_baseline(package, plan, runner, binary, *, active):
    """Use only search benchmarks. These samples never qualify a speedup."""
    generated = [case for case in plan.workloads if case["kind"] == "benchmark"]
    if generated:
        cases = [
            (*fixture(package, case["id"], base64.b64decode(case["stdin"]), case["args"]), case)
            for case in generated
        ]
    else:
        cases = [
            (case, package, None)
            for case in package.manifest.tests
            if case.id in package.manifest.benchmark_test_ids
        ]
    if not cases or not active():
        return None
    probe = scanf_probe(package, runner)
    cases.sort(key=lambda entry: len(entry[1].files[entry[0].stdin]), reverse=True)
    workloads = []
    for case, case_package, frozen in cases[:MAX_PROFILE_CASES]:
        if not active():
            break
        # Bound optional runs independently of the submitted verification budget.
        workload = replace(case_package, manifest=type(case_package.manifest)())
        workload.manifest.CopyFrom(case_package.manifest)
        limits = workload.manifest.limits
        limits.run_wall_seconds = min(limits.run_wall_seconds, 2)
        try:
            original = runner.execute(binary, case, workload)
        except InfrastructureError:
            continue
        if (
            original.failure
            or not seconds(original.wall_seconds)
            or original.wall_seconds <= 0
            or (
                not matches_reference(plan, original, frozen["reference"])
                if frozen is not None
                else original.stdout != package.files[case.expected_stdout]
            )
        ):
            continue
        sample = {
            "test_id": case.id,
            "stdin_bytes": len(workload.files[case.stdin]),
            "argc": len(case.args),
            "wall_seconds": original.wall_seconds,
            "cpu_seconds": original.cpu_seconds if seconds(original.cpu_seconds) else None,
        }
        if probe and active():
            attribution = scanf_sample(runner, probe, case, workload, original)
            if attribution is not None:
                sample["scanf"] = attribution
        workloads.append(sample)
    return {"schema_version": 1, "workloads": workloads} if workloads else None
