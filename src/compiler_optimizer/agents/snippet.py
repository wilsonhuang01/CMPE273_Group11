"""Infer a behavior contract from a C17 snippet using sandboxed compile evidence."""

import argparse
import hashlib
import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from compiler_optimizer.agents.model import (
    ModelBudgetExceeded,
    ModelClient,
    ModelConfig,
    ModelUnavailable,
    call_deadline,
    provider_for,
)
from compiler_optimizer.agents.model_backends import UNTRUSTED, _StructuredCaller, file_block
from compiler_optimizer.agents.rpc_store import AgentStore
from compiler_optimizer.shared.manifest import require
from compiler_optimizer.shared.snippet import MAX_SOURCE_BYTES, validate_behavior, validate_design
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.workers.docker_runner import DockerRunner, InfrastructureError
from compiler_optimizer.workers.package import SubmissionPackage
from compiler_optimizer.workers.targets import ARM, DEFAULT_IMAGES, X86

SOURCE_PATH = "snippet.c"
LINK_PROBE = b"int main(void) { return 0; }\n"

SYSTEM = f"""Infer the observable behavior of the supplied C17 snippet as written.
Use the compiler evidence to distinguish a standalone program, a function needing
a caller, and a fragment with unknown entry point. Successful linking only checks
the build. A fallback link uses a stub main that never calls the snippet.

Return one JSON object with exactly these fields:
{{"kind":"program|function|unknown","entry_point":"main or function name, or null",
  "summary":"short description of what the code does",
  "inputs":["input source or parameter, format and constraints"],
  "outputs":["observable output, exit status, or return value"],
  "side_effects":["caller-visible mutations, I/O, or changes to external state"],
  "bounds":["enforced or assumed limit with supporting source evidence"],
  "missing_context":["specific unresolved dependency, precondition or ambiguity"]}}

Use null (JSON null) for an unknown entry point. For a function, identify how pointer
parameters are read or mutated, and describe any unknown size, aliasing or ownership
precondition. Include observable error behavior. Distinguish explicit checks from
preconditions inferred from use. List essential missing definitions or environmental
assumptions in missing_context. Use empty lists where appropriate. If there are
multiple possible functions and no clear entry point, use unknown. Produce this
behavior report only, with no replacement code, test code or commands.
{UNTRUSTED}"""


def _source_block(source):
    require(
        0 < len(source) <= MAX_SOURCE_BYTES and bool(source.strip()) and b"\x00" not in source,
        "snippet must be nonempty, NUL-free and at most 32 KiB",
    )
    return file_block(SOURCE_PATH, source)


def _compile(runner, sources):
    manifest = pb.SubmissionManifest(
        language="c17",
        sources=list(sources),
        limits=pb.ResourceLimits(compile_wall_seconds=30, compile_memory_mib=1024, output_kib=16),
    )
    # The existing compiler consumes only manifest sources and limits. No test fixtures
    # or user-supplied executable are needed for this compile-only operation.
    invocation = runner.compile(SubmissionPackage(manifest, sources, sources, b"", b""))
    return {
        "linked": invocation.failure is None and bool(invocation.binary),
        "failure": invocation.failure,
        "stderr": invocation.stderr.decode("utf-8", errors="replace")[:4096],
    }


def infer_behavior(sources, evidence, client, task_id, *, design_workloads=False):
    """Analyze bounded source files under the caller's existing model deadline."""
    blocks = [file_block(name, data) for name, data in sorted(sources.items())]
    prompt = "\n\n".join(
        [*blocks, f"BEGIN EVIDENCE\n{json.dumps(evidence, sort_keys=True)}\nEND EVIDENCE"]
    )
    if not design_workloads:
        return _StructuredCaller(client).ask(
            task_id, "infer-behavior", SYSTEM, prompt, validate_behavior
        )

    def validate(value):
        require(isinstance(value, dict), "invalid behavior analysis")
        behavior = {key: item for key, item in value.items() if key != "workload_design"}
        require("measured_workloads" not in behavior, "model cannot claim measured workloads")
        return validate_behavior(behavior), validate_design(value.get("workload_design", []))

    instructions = (
        SYSTEM.replace(
            '"missing_context":["specific unresolved dependency, precondition or ambiguity"]}',
            '"missing_context":["specific unresolved dependency, precondition or ambiguity"],\n'
            '  "workload_design":[]}',
        )
        + """
Populate workload_design with up to ten distinct inputs for this linked program.
Kinds: ordinary, boundary, error, benchmark, holdout. Include ordinary, boundary
and explicitly handled errors when applicable, one or two substantial benchmark
inputs, and at least one distinct holdout. Use [] if stdin and argv cannot exercise it.

Each case contains kind, shape (a short string), args (array of strings), and input.
For literal stdin, input is always a JSON string, even for empty input. For example,
if a program explicitly rejects negative counts, use:
{"kind":"error","shape":"negative count","args":[],"input":"-1\u005cn"}
Use literal stdin to encode malformed or out-of-range values. Never use an array as input.

For a valid count-prefixed integer array ONLY, input can be a recipe. For example,
if the source accepts these bounds and length:
{"kind":"benchmark","shape":"reverse sorted","args":[],"input":
 {"length":8192,"low":-100,"high":100,"order":"descending"}}
The caller will generate the integers. Maximum length is 16384, value bounds must
stay within [-1000000, 1000000] and order is random, ascending, or descending.
Choose benchmark sizes large enough to exercise the expensive path within resource
limits. Base errors on explicit checks. Supply inputs only, with no expected outputs,
executables or harness code.
"""
    )
    return _StructuredCaller(client).ask(task_id, "infer-behavior", instructions, prompt, validate)


def analyze_snippet(source, runner, client, task_id):
    """Return compiler observations and model inferences without executing the snippet."""
    _source_block(source)
    original = {SOURCE_PATH: source}
    direct = _compile(runner, original)
    probe = None
    if direct["failure"] == "nonzero_exit":
        probe = _compile(runner, {**original, "snippet_probe.c": LINK_PROBE})
    compiler = runner.compiler("c17")
    evidence = {
        "target": compiler.target,
        "version": compiler.version,
        "image_digest": compiler.image_digest,
        "flags": list(compiler.flags),
        "direct": direct,
        "stub_main_probe": probe,
    }
    with call_deadline(120):
        behavior = infer_behavior(original, evidence, client, task_id)

    status = "needs_context"
    if not behavior["missing_context"]:
        if direct["linked"] and behavior["kind"] == "program":
            status = "ready_for_test_design"
        elif probe and probe["linked"] and behavior["kind"] == "function":
            status = "needs_harness"
    return {
        "schema_version": 1,
        "analysis_id": task_id,
        "source_sha256": hashlib.sha256(source).hexdigest(),
        "model_backend": client.backend_name,
        "status": status,
        "compiler": evidence,
        "inferred_behavior": behavior,
    }


def main():
    from compiler_optimizer.evaluation.__main__ import native_target

    parser = argparse.ArgumentParser(prog="./project analyze-snippet", description=__doc__)
    parser.add_argument("source", help="C17 source file, or - to read source from stdin")
    parser.add_argument("--state", type=Path, default=Path("var/snippet-analysis"))
    parser.add_argument("--target", choices=(ARM.name, X86.name))
    parser.add_argument("--image", help="locally built compiler image for the selected target")
    args = parser.parse_args()
    try:
        if args.source == "-":
            source = sys.stdin.buffer.read(MAX_SOURCE_BYTES + 1)
        else:
            with Path(args.source).open("rb") as stream:
                source = stream.read(MAX_SOURCE_BYTES + 1)
        _source_block(source)
        config = ModelConfig.from_env()
        provider = provider_for(config)
        provider.check()
        try:
            target = args.target or native_target()
        except (OSError, subprocess.SubprocessError) as error:
            raise InfrastructureError("cannot detect the native Docker compiler target") from error
        runner = DockerRunner(
            args.image or DEFAULT_IMAGES[target],
            target=target,
            watchdog_directory=args.state / "watchdogs",
        )
        task_id = str(uuid4())
        with closing(AgentStore(args.state)) as ledger:
            client = ModelClient(config, provider, ledger, "snippet")
            report = analyze_snippet(source, runner, client, task_id)
    except (ValueError, OSError, InfrastructureError, ModelUnavailable, ModelBudgetExceeded) as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
