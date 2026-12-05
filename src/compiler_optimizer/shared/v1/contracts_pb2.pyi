from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class AgentRole(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    AGENT_ROLE_UNSPECIFIED: _ClassVar[AgentRole]
    PERFORMANCE: _ClassVar[AgentRole]
    MEMORY: _ClassVar[AgentRole]
    CORRECTNESS: _ClassVar[AgentRole]
    ARCHITECTURE: _ClassVar[AgentRole]
    CRITIC: _ClassVar[AgentRole]
    BENCHMARK: _ClassVar[AgentRole]

class WorkerState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    WORKER_STATE_UNSPECIFIED: _ClassVar[WorkerState]
    IDLE: _ClassVar[WorkerState]
    BUSY: _ClassVar[WorkerState]
    QUARANTINED: _ClassVar[WorkerState]

class FailureReason(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    FAILURE_REASON_UNSPECIFIED: _ClassVar[FailureReason]
    COMPILATION_ERROR: _ClassVar[FailureReason]
    OUTPUT_MISMATCH: _ClassVar[FailureReason]
    NONZERO_EXIT: _ClassVar[FailureReason]
    SIGNAL_TERMINATION: _ClassVar[FailureReason]
    TIMEOUT: _ClassVar[FailureReason]
    MEMORY_LIMIT: _ClassVar[FailureReason]
    OUTPUT_LIMIT: _ClassVar[FailureReason]
    INFRASTRUCTURE_ERROR: _ClassVar[FailureReason]
    UNKNOWN_FAILURE: _ClassVar[FailureReason]
    SANITIZER_FAILURE: _ClassVar[FailureReason]

class FailureStage(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    FAILURE_STAGE_UNSPECIFIED: _ClassVar[FailureStage]
    COMPILE: _ClassVar[FailureStage]
    TEST: _ClassVar[FailureStage]
    MEASURE: _ClassVar[FailureStage]
    INFRASTRUCTURE: _ClassVar[FailureStage]
AGENT_ROLE_UNSPECIFIED: AgentRole
PERFORMANCE: AgentRole
MEMORY: AgentRole
CORRECTNESS: AgentRole
ARCHITECTURE: AgentRole
CRITIC: AgentRole
BENCHMARK: AgentRole
WORKER_STATE_UNSPECIFIED: WorkerState
IDLE: WorkerState
BUSY: WorkerState
QUARANTINED: WorkerState
FAILURE_REASON_UNSPECIFIED: FailureReason
COMPILATION_ERROR: FailureReason
OUTPUT_MISMATCH: FailureReason
NONZERO_EXIT: FailureReason
SIGNAL_TERMINATION: FailureReason
TIMEOUT: FailureReason
MEMORY_LIMIT: FailureReason
OUTPUT_LIMIT: FailureReason
INFRASTRUCTURE_ERROR: FailureReason
UNKNOWN_FAILURE: FailureReason
SANITIZER_FAILURE: FailureReason
FAILURE_STAGE_UNSPECIFIED: FailureStage
COMPILE: FailureStage
TEST: FailureStage
MEASURE: FailureStage
INFRASTRUCTURE: FailureStage

class Metadata(_message.Message):
    __slots__ = ("schema_version", "message_id", "task_id", "created_at_unix_ms")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_UNIX_MS_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    message_id: str
    task_id: str
    created_at_unix_ms: int
    def __init__(self, schema_version: _Optional[int] = ..., message_id: _Optional[str] = ..., task_id: _Optional[str] = ..., created_at_unix_ms: _Optional[int] = ...) -> None: ...

class ArtifactRef(_message.Message):
    __slots__ = ("key", "sha256", "size_bytes")
    KEY_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    SIZE_BYTES_FIELD_NUMBER: _ClassVar[int]
    key: str
    sha256: str
    size_bytes: int
    def __init__(self, key: _Optional[str] = ..., sha256: _Optional[str] = ..., size_bytes: _Optional[int] = ...) -> None: ...

class ResourceLimits(_message.Message):
    __slots__ = ("compile_wall_seconds", "compile_memory_mib", "run_wall_seconds", "run_memory_mib", "output_kib")
    COMPILE_WALL_SECONDS_FIELD_NUMBER: _ClassVar[int]
    COMPILE_MEMORY_MIB_FIELD_NUMBER: _ClassVar[int]
    RUN_WALL_SECONDS_FIELD_NUMBER: _ClassVar[int]
    RUN_MEMORY_MIB_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_KIB_FIELD_NUMBER: _ClassVar[int]
    compile_wall_seconds: int
    compile_memory_mib: int
    run_wall_seconds: int
    run_memory_mib: int
    output_kib: int
    def __init__(self, compile_wall_seconds: _Optional[int] = ..., compile_memory_mib: _Optional[int] = ..., run_wall_seconds: _Optional[int] = ..., run_memory_mib: _Optional[int] = ..., output_kib: _Optional[int] = ...) -> None: ...

class TestCase(_message.Message):
    __slots__ = ("id", "stdin", "expected_stdout", "args")
    ID_FIELD_NUMBER: _ClassVar[int]
    STDIN_FIELD_NUMBER: _ClassVar[int]
    EXPECTED_STDOUT_FIELD_NUMBER: _ClassVar[int]
    ARGS_FIELD_NUMBER: _ClassVar[int]
    id: str
    stdin: str
    expected_stdout: str
    args: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, id: _Optional[str] = ..., stdin: _Optional[str] = ..., expected_stdout: _Optional[str] = ..., args: _Optional[_Iterable[str]] = ...) -> None: ...

class SubmissionManifest(_message.Message):
    __slots__ = ("schema_version", "name", "language", "sources", "tests", "benchmark_test_ids", "limits")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    SOURCES_FIELD_NUMBER: _ClassVar[int]
    TESTS_FIELD_NUMBER: _ClassVar[int]
    BENCHMARK_TEST_IDS_FIELD_NUMBER: _ClassVar[int]
    LIMITS_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    name: str
    language: str
    sources: _containers.RepeatedScalarFieldContainer[str]
    tests: _containers.RepeatedCompositeFieldContainer[TestCase]
    benchmark_test_ids: _containers.RepeatedScalarFieldContainer[str]
    limits: ResourceLimits
    def __init__(self, schema_version: _Optional[int] = ..., name: _Optional[str] = ..., language: _Optional[str] = ..., sources: _Optional[_Iterable[str]] = ..., tests: _Optional[_Iterable[_Union[TestCase, _Mapping]]] = ..., benchmark_test_ids: _Optional[_Iterable[str]] = ..., limits: _Optional[_Union[ResourceLimits, _Mapping]] = ...) -> None: ...

class CompilerSettings(_message.Message):
    __slots__ = ("executable", "version", "image_digest", "language", "target", "flags", "execution_profile")
    EXECUTABLE_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    IMAGE_DIGEST_FIELD_NUMBER: _ClassVar[int]
    LANGUAGE_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    FLAGS_FIELD_NUMBER: _ClassVar[int]
    EXECUTION_PROFILE_FIELD_NUMBER: _ClassVar[int]
    executable: str
    version: str
    image_digest: str
    language: str
    target: str
    flags: _containers.RepeatedScalarFieldContainer[str]
    execution_profile: str
    def __init__(self, executable: _Optional[str] = ..., version: _Optional[str] = ..., image_digest: _Optional[str] = ..., language: _Optional[str] = ..., target: _Optional[str] = ..., flags: _Optional[_Iterable[str]] = ..., execution_profile: _Optional[str] = ...) -> None: ...

class SourceVersion(_message.Message):
    __slots__ = ("version", "bundle", "parent_source_sha256")
    VERSION_FIELD_NUMBER: _ClassVar[int]
    BUNDLE_FIELD_NUMBER: _ClassVar[int]
    PARENT_SOURCE_SHA256_FIELD_NUMBER: _ClassVar[int]
    version: int
    bundle: ArtifactRef
    parent_source_sha256: str
    def __init__(self, version: _Optional[int] = ..., bundle: _Optional[_Union[ArtifactRef, _Mapping]] = ..., parent_source_sha256: _Optional[str] = ...) -> None: ...

class Submission(_message.Message):
    __slots__ = ("meta", "manifest", "package", "source", "compiler", "strictness_policy", "custom_policy_json", "bedrock_model_id")
    META_FIELD_NUMBER: _ClassVar[int]
    MANIFEST_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    COMPILER_FIELD_NUMBER: _ClassVar[int]
    STRICTNESS_POLICY_FIELD_NUMBER: _ClassVar[int]
    CUSTOM_POLICY_JSON_FIELD_NUMBER: _ClassVar[int]
    BEDROCK_MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    manifest: SubmissionManifest
    package: ArtifactRef
    source: SourceVersion
    compiler: CompilerSettings
    strictness_policy: str
    custom_policy_json: str
    bedrock_model_id: str
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., manifest: _Optional[_Union[SubmissionManifest, _Mapping]] = ..., package: _Optional[_Union[ArtifactRef, _Mapping]] = ..., source: _Optional[_Union[SourceVersion, _Mapping]] = ..., compiler: _Optional[_Union[CompilerSettings, _Mapping]] = ..., strictness_policy: _Optional[str] = ..., custom_policy_json: _Optional[str] = ..., bedrock_model_id: _Optional[str] = ...) -> None: ...

class OptimizationRequest(_message.Message):
    __slots__ = ("meta", "proposal_id", "role", "manifest", "source", "compiler", "replay_patch", "revision_context_json", "behavior_context_json", "baseline_profile_json", "bedrock_model_id")
    META_FIELD_NUMBER: _ClassVar[int]
    PROPOSAL_ID_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    MANIFEST_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    COMPILER_FIELD_NUMBER: _ClassVar[int]
    REPLAY_PATCH_FIELD_NUMBER: _ClassVar[int]
    REVISION_CONTEXT_JSON_FIELD_NUMBER: _ClassVar[int]
    BEHAVIOR_CONTEXT_JSON_FIELD_NUMBER: _ClassVar[int]
    BASELINE_PROFILE_JSON_FIELD_NUMBER: _ClassVar[int]
    BEDROCK_MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    proposal_id: str
    role: AgentRole
    manifest: SubmissionManifest
    source: SourceVersion
    compiler: CompilerSettings
    replay_patch: ArtifactRef
    revision_context_json: str
    behavior_context_json: str
    baseline_profile_json: str
    bedrock_model_id: str
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., proposal_id: _Optional[str] = ..., role: _Optional[_Union[AgentRole, str]] = ..., manifest: _Optional[_Union[SubmissionManifest, _Mapping]] = ..., source: _Optional[_Union[SourceVersion, _Mapping]] = ..., compiler: _Optional[_Union[CompilerSettings, _Mapping]] = ..., replay_patch: _Optional[_Union[ArtifactRef, _Mapping]] = ..., revision_context_json: _Optional[str] = ..., behavior_context_json: _Optional[str] = ..., baseline_profile_json: _Optional[str] = ..., bedrock_model_id: _Optional[str] = ...) -> None: ...

class AgentProvenance(_message.Message):
    __slots__ = ("schema_version", "role", "service_id", "backend", "request_sha256", "response_sha256", "release")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    SERVICE_ID_FIELD_NUMBER: _ClassVar[int]
    BACKEND_FIELD_NUMBER: _ClassVar[int]
    REQUEST_SHA256_FIELD_NUMBER: _ClassVar[int]
    RESPONSE_SHA256_FIELD_NUMBER: _ClassVar[int]
    RELEASE_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    role: AgentRole
    service_id: str
    backend: str
    request_sha256: str
    response_sha256: str
    release: str
    def __init__(self, schema_version: _Optional[int] = ..., role: _Optional[_Union[AgentRole, str]] = ..., service_id: _Optional[str] = ..., backend: _Optional[str] = ..., request_sha256: _Optional[str] = ..., response_sha256: _Optional[str] = ..., release: _Optional[str] = ...) -> None: ...

class IRVariant(_message.Message):
    __slots__ = ("build_profile", "baseline_bitcode", "optimized_bitcode", "stage_report")
    BUILD_PROFILE_FIELD_NUMBER: _ClassVar[int]
    BASELINE_BITCODE_FIELD_NUMBER: _ClassVar[int]
    OPTIMIZED_BITCODE_FIELD_NUMBER: _ClassVar[int]
    STAGE_REPORT_FIELD_NUMBER: _ClassVar[int]
    build_profile: str
    baseline_bitcode: ArtifactRef
    optimized_bitcode: ArtifactRef
    stage_report: ArtifactRef
    def __init__(self, build_profile: _Optional[str] = ..., baseline_bitcode: _Optional[_Union[ArtifactRef, _Mapping]] = ..., optimized_bitcode: _Optional[_Union[ArtifactRef, _Mapping]] = ..., stage_report: _Optional[_Union[ArtifactRef, _Mapping]] = ...) -> None: ...

class IRPassProposal(_message.Message):
    __slots__ = ("schema_version", "pipeline_id", "baseline_source_sha256", "llvm_version", "target_triple", "variants")
    SCHEMA_VERSION_FIELD_NUMBER: _ClassVar[int]
    PIPELINE_ID_FIELD_NUMBER: _ClassVar[int]
    BASELINE_SOURCE_SHA256_FIELD_NUMBER: _ClassVar[int]
    LLVM_VERSION_FIELD_NUMBER: _ClassVar[int]
    TARGET_TRIPLE_FIELD_NUMBER: _ClassVar[int]
    VARIANTS_FIELD_NUMBER: _ClassVar[int]
    schema_version: int
    pipeline_id: str
    baseline_source_sha256: str
    llvm_version: str
    target_triple: str
    variants: _containers.RepeatedCompositeFieldContainer[IRVariant]
    def __init__(self, schema_version: _Optional[int] = ..., pipeline_id: _Optional[str] = ..., baseline_source_sha256: _Optional[str] = ..., llvm_version: _Optional[str] = ..., target_triple: _Optional[str] = ..., variants: _Optional[_Iterable[_Union[IRVariant, _Mapping]]] = ...) -> None: ...

class Proposal(_message.Message):
    __slots__ = ("meta", "proposal_id", "role", "source", "rationale", "transformation", "compiler", "structured_patch", "agent_provenance", "ir")
    META_FIELD_NUMBER: _ClassVar[int]
    PROPOSAL_ID_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    RATIONALE_FIELD_NUMBER: _ClassVar[int]
    TRANSFORMATION_FIELD_NUMBER: _ClassVar[int]
    COMPILER_FIELD_NUMBER: _ClassVar[int]
    STRUCTURED_PATCH_FIELD_NUMBER: _ClassVar[int]
    AGENT_PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    IR_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    proposal_id: str
    role: AgentRole
    source: SourceVersion
    rationale: str
    transformation: str
    compiler: CompilerSettings
    structured_patch: ArtifactRef
    agent_provenance: AgentProvenance
    ir: IRPassProposal
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., proposal_id: _Optional[str] = ..., role: _Optional[_Union[AgentRole, str]] = ..., source: _Optional[_Union[SourceVersion, _Mapping]] = ..., rationale: _Optional[str] = ..., transformation: _Optional[str] = ..., compiler: _Optional[_Union[CompilerSettings, _Mapping]] = ..., structured_patch: _Optional[_Union[ArtifactRef, _Mapping]] = ..., agent_provenance: _Optional[_Union[AgentProvenance, _Mapping]] = ..., ir: _Optional[_Union[IRPassProposal, _Mapping]] = ...) -> None: ...

class VerificationJob(_message.Message):
    __slots__ = ("meta", "job_id", "baseline", "proposal_id", "source", "manifest", "compiler", "attempt", "deadline_unix_ms", "additional_test_ids", "verification_plan", "verification_inputs", "ir", "generated_benchmark_test_ids")
    META_FIELD_NUMBER: _ClassVar[int]
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    BASELINE_FIELD_NUMBER: _ClassVar[int]
    PROPOSAL_ID_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    MANIFEST_FIELD_NUMBER: _ClassVar[int]
    COMPILER_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_FIELD_NUMBER: _ClassVar[int]
    DEADLINE_UNIX_MS_FIELD_NUMBER: _ClassVar[int]
    ADDITIONAL_TEST_IDS_FIELD_NUMBER: _ClassVar[int]
    VERIFICATION_PLAN_FIELD_NUMBER: _ClassVar[int]
    VERIFICATION_INPUTS_FIELD_NUMBER: _ClassVar[int]
    IR_FIELD_NUMBER: _ClassVar[int]
    GENERATED_BENCHMARK_TEST_IDS_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    job_id: str
    baseline: bool
    proposal_id: str
    source: SourceVersion
    manifest: SubmissionManifest
    compiler: CompilerSettings
    attempt: int
    deadline_unix_ms: int
    additional_test_ids: _containers.RepeatedScalarFieldContainer[str]
    verification_plan: ArtifactRef
    verification_inputs: ArtifactRef
    ir: IRPassProposal
    generated_benchmark_test_ids: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., job_id: _Optional[str] = ..., baseline: bool = ..., proposal_id: _Optional[str] = ..., source: _Optional[_Union[SourceVersion, _Mapping]] = ..., manifest: _Optional[_Union[SubmissionManifest, _Mapping]] = ..., compiler: _Optional[_Union[CompilerSettings, _Mapping]] = ..., attempt: _Optional[int] = ..., deadline_unix_ms: _Optional[int] = ..., additional_test_ids: _Optional[_Iterable[str]] = ..., verification_plan: _Optional[_Union[ArtifactRef, _Mapping]] = ..., verification_inputs: _Optional[_Union[ArtifactRef, _Mapping]] = ..., ir: _Optional[_Union[IRPassProposal, _Mapping]] = ..., generated_benchmark_test_ids: _Optional[_Iterable[str]] = ...) -> None: ...

class WorkerHeartbeat(_message.Message):
    __slots__ = ("meta", "worker_id", "incarnation_id", "sequence", "state", "current_job_id", "targets")
    META_FIELD_NUMBER: _ClassVar[int]
    WORKER_ID_FIELD_NUMBER: _ClassVar[int]
    INCARNATION_ID_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    CURRENT_JOB_ID_FIELD_NUMBER: _ClassVar[int]
    TARGETS_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    worker_id: str
    incarnation_id: str
    sequence: int
    state: WorkerState
    current_job_id: str
    targets: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., worker_id: _Optional[str] = ..., incarnation_id: _Optional[str] = ..., sequence: _Optional[int] = ..., state: _Optional[_Union[WorkerState, str]] = ..., current_job_id: _Optional[str] = ..., targets: _Optional[_Iterable[str]] = ...) -> None: ...

class FailureDetails(_message.Message):
    __slots__ = ("reason", "stage", "message", "test_id", "exit_code", "signal_number")
    REASON_FIELD_NUMBER: _ClassVar[int]
    STAGE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    TEST_ID_FIELD_NUMBER: _ClassVar[int]
    EXIT_CODE_FIELD_NUMBER: _ClassVar[int]
    SIGNAL_NUMBER_FIELD_NUMBER: _ClassVar[int]
    reason: FailureReason
    stage: FailureStage
    message: str
    test_id: str
    exit_code: int
    signal_number: int
    def __init__(self, reason: _Optional[_Union[FailureReason, str]] = ..., stage: _Optional[_Union[FailureStage, str]] = ..., message: _Optional[str] = ..., test_id: _Optional[str] = ..., exit_code: _Optional[int] = ..., signal_number: _Optional[int] = ...) -> None: ...

class BenchmarkMeasurement(_message.Message):
    __slots__ = ("test_id", "wall_seconds", "peak_memory_bytes", "warmup_runs")
    TEST_ID_FIELD_NUMBER: _ClassVar[int]
    WALL_SECONDS_FIELD_NUMBER: _ClassVar[int]
    PEAK_MEMORY_BYTES_FIELD_NUMBER: _ClassVar[int]
    WARMUP_RUNS_FIELD_NUMBER: _ClassVar[int]
    test_id: str
    wall_seconds: _containers.RepeatedScalarFieldContainer[float]
    peak_memory_bytes: int
    warmup_runs: int
    def __init__(self, test_id: _Optional[str] = ..., wall_seconds: _Optional[_Iterable[float]] = ..., peak_memory_bytes: _Optional[int] = ..., warmup_runs: _Optional[int] = ...) -> None: ...

class VerificationSuccess(_message.Message):
    __slots__ = ("passed_test_ids", "benchmarks")
    PASSED_TEST_IDS_FIELD_NUMBER: _ClassVar[int]
    BENCHMARKS_FIELD_NUMBER: _ClassVar[int]
    passed_test_ids: _containers.RepeatedScalarFieldContainer[str]
    benchmarks: _containers.RepeatedCompositeFieldContainer[BenchmarkMeasurement]
    def __init__(self, passed_test_ids: _Optional[_Iterable[str]] = ..., benchmarks: _Optional[_Iterable[_Union[BenchmarkMeasurement, _Mapping]]] = ...) -> None: ...

class VerificationResult(_message.Message):
    __slots__ = ("meta", "job_id", "worker_id", "attempt", "baseline", "proposal_id", "source", "compiler", "hardware", "success", "failure", "log", "correctness_report")
    META_FIELD_NUMBER: _ClassVar[int]
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    WORKER_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_FIELD_NUMBER: _ClassVar[int]
    BASELINE_FIELD_NUMBER: _ClassVar[int]
    PROPOSAL_ID_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    COMPILER_FIELD_NUMBER: _ClassVar[int]
    HARDWARE_FIELD_NUMBER: _ClassVar[int]
    SUCCESS_FIELD_NUMBER: _ClassVar[int]
    FAILURE_FIELD_NUMBER: _ClassVar[int]
    LOG_FIELD_NUMBER: _ClassVar[int]
    CORRECTNESS_REPORT_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    job_id: str
    worker_id: str
    attempt: int
    baseline: bool
    proposal_id: str
    source: SourceVersion
    compiler: CompilerSettings
    hardware: str
    success: VerificationSuccess
    failure: FailureDetails
    log: ArtifactRef
    correctness_report: ArtifactRef
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., job_id: _Optional[str] = ..., worker_id: _Optional[str] = ..., attempt: _Optional[int] = ..., baseline: bool = ..., proposal_id: _Optional[str] = ..., source: _Optional[_Union[SourceVersion, _Mapping]] = ..., compiler: _Optional[_Union[CompilerSettings, _Mapping]] = ..., hardware: _Optional[str] = ..., success: _Optional[_Union[VerificationSuccess, _Mapping]] = ..., failure: _Optional[_Union[FailureDetails, _Mapping]] = ..., log: _Optional[_Union[ArtifactRef, _Mapping]] = ..., correctness_report: _Optional[_Union[ArtifactRef, _Mapping]] = ...) -> None: ...

class Receipt(_message.Message):
    __slots__ = ("meta", "accepted_message_id")
    META_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_MESSAGE_ID_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    accepted_message_id: str
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., accepted_message_id: _Optional[str] = ...) -> None: ...

class OptimizationQuery(_message.Message):
    __slots__ = ("task_id",)
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    def __init__(self, task_id: _Optional[str] = ...) -> None: ...

class OptimizationResult(_message.Message):
    __slots__ = ("task_id", "status", "stage", "report_json", "report", "selected_source", "acceptance_policy_json")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STAGE_FIELD_NUMBER: _ClassVar[int]
    REPORT_JSON_FIELD_NUMBER: _ClassVar[int]
    REPORT_FIELD_NUMBER: _ClassVar[int]
    SELECTED_SOURCE_FIELD_NUMBER: _ClassVar[int]
    ACCEPTANCE_POLICY_JSON_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    status: str
    stage: str
    report_json: str
    report: ArtifactRef
    selected_source: SourceVersion
    acceptance_policy_json: str
    def __init__(self, task_id: _Optional[str] = ..., status: _Optional[str] = ..., stage: _Optional[str] = ..., report_json: _Optional[str] = ..., report: _Optional[_Union[ArtifactRef, _Mapping]] = ..., selected_source: _Optional[_Union[SourceVersion, _Mapping]] = ..., acceptance_policy_json: _Optional[str] = ...) -> None: ...

class RecentTasksQuery(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class TaskRunSummary(_message.Message):
    __slots__ = ("task_id", "status", "stage", "accepted_at_ms", "updated_at_ms", "execution_attempts", "error_code")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STAGE_FIELD_NUMBER: _ClassVar[int]
    ACCEPTED_AT_MS_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_MS_FIELD_NUMBER: _ClassVar[int]
    EXECUTION_ATTEMPTS_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    status: str
    stage: str
    accepted_at_ms: int
    updated_at_ms: int
    execution_attempts: int
    error_code: str
    def __init__(self, task_id: _Optional[str] = ..., status: _Optional[str] = ..., stage: _Optional[str] = ..., accepted_at_ms: _Optional[int] = ..., updated_at_ms: _Optional[int] = ..., execution_attempts: _Optional[int] = ..., error_code: _Optional[str] = ...) -> None: ...

class RecentTasks(_message.Message):
    __slots__ = ("tasks",)
    TASKS_FIELD_NUMBER: _ClassVar[int]
    tasks: _containers.RepeatedCompositeFieldContainer[TaskRunSummary]
    def __init__(self, tasks: _Optional[_Iterable[_Union[TaskRunSummary, _Mapping]]] = ...) -> None: ...

class BedrockModelQuery(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class BedrockModelSetting(_message.Message):
    __slots__ = ("model_id", "selectable")
    MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    SELECTABLE_FIELD_NUMBER: _ClassVar[int]
    model_id: str
    selectable: bool
    def __init__(self, model_id: _Optional[str] = ..., selectable: bool = ...) -> None: ...

class AgentArtifactFrame(_message.Message):
    __slots__ = ("header", "data")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    header: ArtifactRequest
    data: bytes
    def __init__(self, header: _Optional[_Union[ArtifactRequest, _Mapping]] = ..., data: _Optional[bytes] = ...) -> None: ...

class AgentAssessmentRequest(_message.Message):
    __slots__ = ("meta", "role", "submission", "proposal", "job", "verification", "benchmark_plan", "bedrock_model_id")
    META_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    SUBMISSION_FIELD_NUMBER: _ClassVar[int]
    PROPOSAL_FIELD_NUMBER: _ClassVar[int]
    JOB_FIELD_NUMBER: _ClassVar[int]
    VERIFICATION_FIELD_NUMBER: _ClassVar[int]
    BENCHMARK_PLAN_FIELD_NUMBER: _ClassVar[int]
    BEDROCK_MODEL_ID_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    role: AgentRole
    submission: Submission
    proposal: Proposal
    job: VerificationJob
    verification: VerificationResult
    benchmark_plan: ArtifactRef
    bedrock_model_id: str
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., role: _Optional[_Union[AgentRole, str]] = ..., submission: _Optional[_Union[Submission, _Mapping]] = ..., proposal: _Optional[_Union[Proposal, _Mapping]] = ..., job: _Optional[_Union[VerificationJob, _Mapping]] = ..., verification: _Optional[_Union[VerificationResult, _Mapping]] = ..., benchmark_plan: _Optional[_Union[ArtifactRef, _Mapping]] = ..., bedrock_model_id: _Optional[str] = ...) -> None: ...

class AgentAssessment(_message.Message):
    __slots__ = ("record_json", "provenance")
    RECORD_JSON_FIELD_NUMBER: _ClassVar[int]
    PROVENANCE_FIELD_NUMBER: _ClassVar[int]
    record_json: str
    provenance: AgentProvenance
    def __init__(self, record_json: _Optional[str] = ..., provenance: _Optional[_Union[AgentProvenance, _Mapping]] = ...) -> None: ...

class AgentPing(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class AgentIdentity(_message.Message):
    __slots__ = ("role", "service_id", "backend", "release")
    ROLE_FIELD_NUMBER: _ClassVar[int]
    SERVICE_ID_FIELD_NUMBER: _ClassVar[int]
    BACKEND_FIELD_NUMBER: _ClassVar[int]
    RELEASE_FIELD_NUMBER: _ClassVar[int]
    role: AgentRole
    service_id: str
    backend: str
    release: str
    def __init__(self, role: _Optional[_Union[AgentRole, str]] = ..., service_id: _Optional[str] = ..., backend: _Optional[str] = ..., release: _Optional[str] = ...) -> None: ...

class ModelCallsQuery(_message.Message):
    __slots__ = ("task_id",)
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    def __init__(self, task_id: _Optional[str] = ...) -> None: ...

class ModelCallSummary(_message.Message):
    __slots__ = ("task_id", "backend", "purpose", "status", "created_at_ms", "latency_ms", "input_tokens", "output_tokens", "stop_reason")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    BACKEND_FIELD_NUMBER: _ClassVar[int]
    PURPOSE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_MS_FIELD_NUMBER: _ClassVar[int]
    LATENCY_MS_FIELD_NUMBER: _ClassVar[int]
    INPUT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    STOP_REASON_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    backend: str
    purpose: str
    status: str
    created_at_ms: int
    latency_ms: int
    input_tokens: int
    output_tokens: int
    stop_reason: str
    def __init__(self, task_id: _Optional[str] = ..., backend: _Optional[str] = ..., purpose: _Optional[str] = ..., status: _Optional[str] = ..., created_at_ms: _Optional[int] = ..., latency_ms: _Optional[int] = ..., input_tokens: _Optional[int] = ..., output_tokens: _Optional[int] = ..., stop_reason: _Optional[str] = ...) -> None: ...

class ModelCalls(_message.Message):
    __slots__ = ("calls", "truncated")
    CALLS_FIELD_NUMBER: _ClassVar[int]
    TRUNCATED_FIELD_NUMBER: _ClassVar[int]
    calls: _containers.RepeatedCompositeFieldContainer[ModelCallSummary]
    truncated: bool
    def __init__(self, calls: _Optional[_Iterable[_Union[ModelCallSummary, _Mapping]]] = ..., truncated: bool = ...) -> None: ...

class PackageUploadHeader(_message.Message):
    __slots__ = ("meta", "package", "target", "strictness_policy", "custom_policy_json", "website_task")
    META_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    STRICTNESS_POLICY_FIELD_NUMBER: _ClassVar[int]
    CUSTOM_POLICY_JSON_FIELD_NUMBER: _ClassVar[int]
    WEBSITE_TASK_FIELD_NUMBER: _ClassVar[int]
    meta: Metadata
    package: ArtifactRef
    target: str
    strictness_policy: str
    custom_policy_json: str
    website_task: bool
    def __init__(self, meta: _Optional[_Union[Metadata, _Mapping]] = ..., package: _Optional[_Union[ArtifactRef, _Mapping]] = ..., target: _Optional[str] = ..., strictness_policy: _Optional[str] = ..., custom_policy_json: _Optional[str] = ..., website_task: bool = ...) -> None: ...

class PackageUploadFrame(_message.Message):
    __slots__ = ("header", "data")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    header: PackageUploadHeader
    data: bytes
    def __init__(self, header: _Optional[_Union[PackageUploadHeader, _Mapping]] = ..., data: _Optional[bytes] = ...) -> None: ...

class TaskArtifact(_message.Message):
    __slots__ = ("artifact", "kind", "owner_id")
    ARTIFACT_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    OWNER_ID_FIELD_NUMBER: _ClassVar[int]
    artifact: ArtifactRef
    kind: str
    owner_id: str
    def __init__(self, artifact: _Optional[_Union[ArtifactRef, _Mapping]] = ..., kind: _Optional[str] = ..., owner_id: _Optional[str] = ...) -> None: ...

class TaskArtifacts(_message.Message):
    __slots__ = ("task_id", "artifacts")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ARTIFACTS_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    artifacts: _containers.RepeatedCompositeFieldContainer[TaskArtifact]
    def __init__(self, task_id: _Optional[str] = ..., artifacts: _Optional[_Iterable[_Union[TaskArtifact, _Mapping]]] = ...) -> None: ...

class ArtifactRequest(_message.Message):
    __slots__ = ("task_id", "artifact")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ARTIFACT_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    artifact: ArtifactRef
    def __init__(self, task_id: _Optional[str] = ..., artifact: _Optional[_Union[ArtifactRef, _Mapping]] = ...) -> None: ...

class ArtifactChunk(_message.Message):
    __slots__ = ("offset", "data")
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    offset: int
    data: bytes
    def __init__(self, offset: _Optional[int] = ..., data: _Optional[bytes] = ...) -> None: ...

class FleetIdentity(_message.Message):
    __slots__ = ("worker_id", "incarnation_id", "secret")
    WORKER_ID_FIELD_NUMBER: _ClassVar[int]
    INCARNATION_ID_FIELD_NUMBER: _ClassVar[int]
    SECRET_FIELD_NUMBER: _ClassVar[int]
    worker_id: str
    incarnation_id: str
    secret: str
    def __init__(self, worker_id: _Optional[str] = ..., incarnation_id: _Optional[str] = ..., secret: _Optional[str] = ...) -> None: ...

class FleetRegistration(_message.Message):
    __slots__ = ("identity", "profile_json")
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    PROFILE_JSON_FIELD_NUMBER: _ClassVar[int]
    identity: FleetIdentity
    profile_json: str
    def __init__(self, identity: _Optional[_Union[FleetIdentity, _Mapping]] = ..., profile_json: _Optional[str] = ...) -> None: ...

class FleetAck(_message.Message):
    __slots__ = ("accepted",)
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    accepted: bool
    def __init__(self, accepted: bool = ...) -> None: ...

class FleetLease(_message.Message):
    __slots__ = ("job_id", "token", "fence", "expires_ms", "deadline_ms")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    TOKEN_FIELD_NUMBER: _ClassVar[int]
    FENCE_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_MS_FIELD_NUMBER: _ClassVar[int]
    DEADLINE_MS_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    token: str
    fence: int
    expires_ms: int
    deadline_ms: int
    def __init__(self, job_id: _Optional[str] = ..., token: _Optional[str] = ..., fence: _Optional[int] = ..., expires_ms: _Optional[int] = ..., deadline_ms: _Optional[int] = ...) -> None: ...

class FleetHeartbeat(_message.Message):
    __slots__ = ("identity", "sequence", "active")
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    SEQUENCE_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    identity: FleetIdentity
    sequence: int
    active: FleetLease
    def __init__(self, identity: _Optional[_Union[FleetIdentity, _Mapping]] = ..., sequence: _Optional[int] = ..., active: _Optional[_Union[FleetLease, _Mapping]] = ...) -> None: ...

class FleetPulse(_message.Message):
    __slots__ = ("lease_valid", "cleanup")
    LEASE_VALID_FIELD_NUMBER: _ClassVar[int]
    CLEANUP_FIELD_NUMBER: _ClassVar[int]
    lease_valid: bool
    cleanup: _containers.RepeatedCompositeFieldContainer[FleetLease]
    def __init__(self, lease_valid: bool = ..., cleanup: _Optional[_Iterable[_Union[FleetLease, _Mapping]]] = ...) -> None: ...

class FleetScheduleRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class FleetDispatch(_message.Message):
    __slots__ = ("job_id", "worker_id", "fence")
    JOB_ID_FIELD_NUMBER: _ClassVar[int]
    WORKER_ID_FIELD_NUMBER: _ClassVar[int]
    FENCE_FIELD_NUMBER: _ClassVar[int]
    job_id: str
    worker_id: str
    fence: int
    def __init__(self, job_id: _Optional[str] = ..., worker_id: _Optional[str] = ..., fence: _Optional[int] = ...) -> None: ...

class FleetDispatches(_message.Message):
    __slots__ = ("jobs",)
    JOBS_FIELD_NUMBER: _ClassVar[int]
    jobs: _containers.RepeatedCompositeFieldContainer[FleetDispatch]
    def __init__(self, jobs: _Optional[_Iterable[_Union[FleetDispatch, _Mapping]]] = ...) -> None: ...

class FleetClaim(_message.Message):
    __slots__ = ("identity", "dispatch")
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    DISPATCH_FIELD_NUMBER: _ClassVar[int]
    identity: FleetIdentity
    dispatch: FleetDispatch
    def __init__(self, identity: _Optional[_Union[FleetIdentity, _Mapping]] = ..., dispatch: _Optional[_Union[FleetDispatch, _Mapping]] = ...) -> None: ...

class FleetAssignment(_message.Message):
    __slots__ = ("accepted", "lease", "task_id", "input")
    ACCEPTED_FIELD_NUMBER: _ClassVar[int]
    LEASE_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    INPUT_FIELD_NUMBER: _ClassVar[int]
    accepted: bool
    lease: FleetLease
    task_id: str
    input: ArtifactRef
    def __init__(self, accepted: bool = ..., lease: _Optional[_Union[FleetLease, _Mapping]] = ..., task_id: _Optional[str] = ..., input: _Optional[_Union[ArtifactRef, _Mapping]] = ...) -> None: ...

class FleetAuthority(_message.Message):
    __slots__ = ("identity", "lease")
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    LEASE_FIELD_NUMBER: _ClassVar[int]
    identity: FleetIdentity
    lease: FleetLease
    def __init__(self, identity: _Optional[_Union[FleetIdentity, _Mapping]] = ..., lease: _Optional[_Union[FleetLease, _Mapping]] = ...) -> None: ...

class FleetResultHeader(_message.Message):
    __slots__ = ("identity", "lease", "artifact")
    IDENTITY_FIELD_NUMBER: _ClassVar[int]
    LEASE_FIELD_NUMBER: _ClassVar[int]
    ARTIFACT_FIELD_NUMBER: _ClassVar[int]
    identity: FleetIdentity
    lease: FleetLease
    artifact: ArtifactRef
    def __init__(self, identity: _Optional[_Union[FleetIdentity, _Mapping]] = ..., lease: _Optional[_Union[FleetLease, _Mapping]] = ..., artifact: _Optional[_Union[ArtifactRef, _Mapping]] = ...) -> None: ...

class FleetResultFrame(_message.Message):
    __slots__ = ("header", "data")
    HEADER_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    header: FleetResultHeader
    data: bytes
    def __init__(self, header: _Optional[_Union[FleetResultHeader, _Mapping]] = ..., data: _Optional[bytes] = ...) -> None: ...
