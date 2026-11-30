"""Automatic intake, baseline/cohort checkpoints, bounded retry and restart safety."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import grpc
import pytest
from test_selection import CohortBroker, MeasuredRunner

from compiler_optimizer.runtime.config import Settings
from compiler_optimizer.runtime.coordinator import CoordinatorService
from compiler_optimizer.runtime.dispatch import SubmissionDispatcher
from compiler_optimizer.shared.lease_context import DISPATCH_CLAIM
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.shared.v1 import contracts_pb2_grpc as rpc
from compiler_optimizer.shared.workflow import default_workflow
from compiler_optimizer.storage import Repository
from compiler_optimizer.storage.errors import ClaimLost, ConflictError
from compiler_optimizer.workers.baseline import metadata
from compiler_optimizer.workers.docker_runner import InfrastructureError
from compiler_optimizer.workers.package import read_package


class Crash(BaseException):
    """A process loss, not an ordinary retryable execution exception."""


@pytest.fixture
def submitted(tmp_path):
    package = read_package(Path(__file__).resolve().parents[1] / "examples/sum-array")
    repo = Repository(tmp_path / "state")
    runner = MeasuredRunner(package)
    request = pb.Submission(
        meta=metadata(str(uuid4())),
        manifest=package.manifest,
        package=repo.artifacts.put(package.package_bundle),
        source=pb.SourceVersion(version=1, bundle=repo.artifacts.put(package.source_bundle)),
        compiler=runner.compiler(package.manifest.language),
    )
    return repo, runner, request


def dispatcher(repo, runner, broker=None):
    return SubmissionDispatcher(
        repo,
        Settings(role="coordinator"),
        runner_factory=lambda _: runner,
        broker_factory=lambda: broker or CohortBroker(repo),
        recovery_factory=lambda *_: None,
    )


def enqueue(repo, request):
    config = default_workflow()
    config["agents"] = ["performance", "architecture"]
    repo.save_submission(request, execution=config)


def ready_retry(repo, task):
    with repo._transaction() as db:
        db.execute("UPDATE submission_executions SET available_at_ms=0 WHERE task_id=?", (task,))


def test_intake_atomically_enqueues_frozen_idempotent_work(submitted):
    repo, _, request = submitted
    service = CoordinatorService(repo)
    receipt = service.SubmitSubmission(request, Mock())
    assert receipt.accepted_message_id == request.meta.message_id
    execution = Repository(repo.root).get_execution(request.meta.task_id)
    assert execution["stage"] == "queued" and execution["attempts"] == 0
    service = CoordinatorService(
        repo, workflow_configuration={**default_workflow(), "agents": ["memory"]}
    )
    service.SubmitSubmission(request, Mock())
    assert repo.get_execution(request.meta.task_id) == execution


def test_invalid_package_cannot_leave_task_or_queue_entry(submitted):
    repo, _, request = submitted
    request.source.bundle.CopyFrom(repo.artifacts.put(b"incorrect-source"))
    with pytest.raises(ContractError, match="package/source"):
        enqueue(repo, request)
    assert repo.list_tasks() == [] and repo.pending_executions() == []


def test_automatic_submission_runs_its_frozen_debate_policy(submitted):
    from compiler_optimizer.shared.debate import DebatePolicy

    repo, runner, request = submitted
    config = {
        **default_workflow(),
        "agents": ["performance"],
        "debate_policy": json.loads(
            DebatePolicy(heldout_cases=({"stdin": "7\n1 2 3 4 5 6 7\n", "args": []},)).encode()
        ),
    }
    repo.save_submission(request, execution=config)
    worker = dispatcher(repo, runner)
    assert worker.run_once()
    task = request.meta.task_id
    execution = repo.get_execution(task)
    assert execution["finished"] and execution["error_code"] is None
    assert repo.get_task(task)["status"] == "completed"
    run = repo.debate_run(task)
    assert len(run["slots"]) == 2 and run["final_state"] == "completed"
    assert execution["configuration"]["debate_policy"] == config["debate_policy"]


@pytest.mark.sqlite_only
def test_queue_insert_failure_rolls_back_submission(submitted):
    repo, _, request = submitted
    with repo._transaction() as db:
        db.execute(
            "CREATE TRIGGER deny_execution BEFORE INSERT ON submission_executions "
            "BEGIN SELECT RAISE(ABORT, 'disk test'); END"
        )
    with pytest.raises(ConflictError, match="disk test"):
        enqueue(repo, request)
    assert repo.list_tasks() == []


def test_automatic_execution_reuses_task_and_enforces_final_selection(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    worker = dispatcher(repo, runner)
    assert worker.run_once()
    task = request.meta.task_id
    assert [t["task_id"] for t in repo.list_tasks()] == [task]
    assert repo.get_task(task)["status"] == "completed"
    assert repo.get_execution(task)["stage"] == "completed"
    audit = repo.selection_report(task)[1]
    assert audit["status"] == "selected"
    assert all(
        c["votes"] == {"correctness": "approve", "critic": "approve"} for c in audit["candidates"]
    )
    assert len(repo.list_benchmarks(task)) == 2
    before = list(runner.events)
    assert not dispatcher(Repository(repo.root), runner).run_once()
    assert runner.events == before


@pytest.mark.parametrize(
    "boundary", ["compile", "baseline_commit", "cohort_prepare", "broker_ack", "final_commit"]
)
def test_restart_resumes_original_task_at_durable_boundaries(submitted, monkeypatch, boundary):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    broker = CohortBroker(repo)
    worker = dispatcher(repo, runner, broker)
    with monkeypatch.context() as patch:
        if boundary == "compile":
            patch.setattr(runner, "compile", Mock(side_effect=Crash()))
        elif boundary == "baseline_commit":
            original = repo.save_result

            def committed(result):
                original(result)
                raise Crash()

            patch.setattr(repo, "save_result", committed)
        elif boundary == "cohort_prepare":
            original = repo.begin_selection

            def prepared(*args):
                original(*args)
                raise Crash()

            patch.setattr(repo, "begin_selection", prepared)
        elif boundary == "broker_ack":
            original = broker.exchange

            def ack_lost(*args):
                original(*args)
                raise Crash()

            patch.setattr(broker, "exchange", ack_lost)
        else:
            patch.setattr(repo, "finish_execution", Mock(side_effect=Crash()))
        with pytest.raises(Crash):
            worker.run_once()
    baseline_count = sum(r.WhichOneof("subject") == "baseline" for r in repo.list_results(task))
    benchmarks = len(repo.list_benchmarks(task))
    reopened = Repository(repo.root)
    assert dispatcher(reopened, runner).run_once()
    assert reopened.get_task(task)["status"] == "completed"
    assert reopened.get_execution(task)["finished"]
    assert len(reopened.list_tasks()) == 1
    if baseline_count:
        assert sum(r.WhichOneof("subject") == "baseline" for r in reopened.list_results(task)) == 1
    assert len(reopened.list_benchmarks(task)) == 2
    if boundary == "final_commit":
        assert benchmarks == 2


def test_baseline_infrastructure_retry_and_attempt_cap_survive_restart(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    original = runner.compile
    monkeypatch.setattr(runner, "compile", Mock(side_effect=InfrastructureError("unavailable")))
    assert dispatcher(repo, runner).run_once()
    assert repo.get_task(task)["status"] == "running"
    assert repo.get_execution(task)["stage"] == "retry_wait"
    assert not dispatcher(repo, runner).run_once()
    monkeypatch.setattr(runner, "compile", original)
    ready_retry(repo, task)
    assert dispatcher(Repository(repo.root), runner).run_once()
    assert repo.get_task(task)["status"] == "completed"
    baselines = [r for r in repo.list_results(task) if r.WhichOneof("subject") == "baseline"]
    assert [r.attempt for r in baselines] == [1, 2]


def test_dependency_outage_exhausts_bounded_attempts(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    worker = dispatcher(repo, runner)
    worker.runner_factory = Mock(side_effect=InfrastructureError("secret credentials"))
    for attempt in range(1, 4):
        ready_retry(repo, task)
        assert worker.run_once()
        assert repo.get_execution(task)["attempts"] == attempt
    execution = repo.get_execution(task)
    assert execution["finished"] and execution["error_code"] == "InfrastructureError"
    assert repo.get_task(task)["status"] == "failed"
    assert "secret" not in json.dumps(execution)


def test_dispatcher_does_not_compete_with_existing_orchestrator(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    with repo.pipeline_lock():
        assert not dispatcher(repo, runner).run_once()
    assert repo.get_execution(request.meta.task_id)["attempts"] == 0


def test_wrong_output_is_rejected_and_cannot_be_selected(submitted):
    repo, runner, request = submitted
    runner.fail_kind = "baseline"
    enqueue(repo, request)
    dispatcher(repo, runner).run_once()
    task = request.meta.task_id
    assert repo.get_task(task)["status"] == "failed"
    assert repo.get_execution(task)["stage"] == "failed"
    assert not repo.list_proposals(task) and repo.get_decision(task) is None


def test_live_rpc_submission_automatically_completes_without_cli(submitted):
    repo, runner, request = submitted
    stop = threading.Event()
    thread = threading.Thread(target=dispatcher(repo, runner).run, args=(stop,), daemon=True)
    with ThreadPoolExecutor(max_workers=2) as executor:
        server = grpc.server(executor)
        rpc.add_CoordinatorServiceServicer_to_server(CoordinatorService(repo), server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        thread.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                client = rpc.CoordinatorServiceStub(channel)
                client.SubmitSubmission(request, timeout=3)
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    result = client.GetOptimizationResult(
                        pb.OptimizationQuery(task_id=request.meta.task_id), timeout=3
                    )
                    if result.stage == "completed":
                        break
                    time.sleep(0.05)
                assert result.status == "completed" and result.stage == "completed"
                assert result.selected_source.bundle.sha256
                assert json.loads(result.report_json)["status"] == "selected"
        finally:
            stop.set()
            thread.join(timeout=5)
            server.stop(0).wait(timeout=3)


def test_intake_only_mode_does_not_enqueue_legacy_submissions(submitted):
    repo, _, request = submitted
    CoordinatorService(repo, execution_enabled=False).SubmitSubmission(request, Mock())
    assert repo.get_execution(request.meta.task_id) is None


def test_committed_final_decision_wins_over_late_transport_failure(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    dispatcher(repo, runner).run_once()
    task = request.meta.task_id
    with repo._transaction() as db:
        db.execute("UPDATE submission_executions SET finished=0 WHERE task_id=?", (task,))
    repo.finish_execution(task, error_code="DeliveryError", retry=True)
    execution = repo.get_execution(task)
    assert execution["stage"] == "completed" and execution["finished"]
    assert execution["error_code"] is None and execution["available_at_ms"] == 0


def test_unconfirmed_cleanup_prevents_resumed_execution(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    worker = dispatcher(repo, runner)
    path = worker.watchdogs(request.meta.task_id) / "owned"
    path.mkdir(parents=True)
    (path / "lease.json").write_text(
        json.dumps(
            {
                "container": "compiler-baseline-" + "a" * 32,
                "token": "owned-token",
            }
        )
    )
    remove = Mock(return_value="ownership_mismatch")
    monkeypatch.setattr("compiler_optimizer.runtime.dispatch.remove_owned", remove)
    worker.runner_factory = Mock()
    worker.run_once()
    assert remove.called and not worker.runner_factory.called
    assert repo.get_execution(request.meta.task_id)["stage"] == "retry_wait"


def test_only_this_submissions_watchdogs_are_cleaned(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    unrelated = repo.root / "watchdogs" / "other-task"
    unrelated.mkdir(parents=True)
    (unrelated / "lease.json").write_text("unrelated legacy lease")
    remove = Mock()
    monkeypatch.setattr("compiler_optimizer.runtime.dispatch.remove_owned", remove)
    dispatcher(repo, runner).run_once()
    assert not remove.called
    assert repo.get_execution(request.meta.task_id)["stage"] == "completed"


def test_existing_submission_preserves_local_agents_after_rpc_deployment(submitted):
    from dataclasses import replace

    repo, runner, request = submitted
    config = default_workflow()
    config.pop("agent_backend")  # A task accepted before agent RPC configuration existed.
    config["agents"] = ["performance"]
    repo.save_submission(request, execution=config)
    owner = dispatcher(repo, runner)
    owner.settings = replace(owner.settings, agent_backend="rpc", agent_timeout_seconds=0.05)
    assert owner.run_once()
    assert repo.get_task(request.meta.task_id)["status"] == "completed"
    assert not repo.list_agent_rpc_calls(request.meta.task_id)


# Action R phase 3: database-backed dispatch claims and fencing --------------------


def expire(seconds=0.12):
    time.sleep(seconds)  # Claims below use 50 ms leases on the database clock.


def second_submission(repo, request):
    other = pb.Submission()
    other.CopyFrom(request)
    other.meta.task_id, other.meta.message_id = str(uuid4()), str(uuid4())
    enqueue(repo, other)
    return other.meta.task_id


def test_claims_are_exclusive_and_a_takeover_fences_the_previous_owner(submitted):
    repo, _, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    first = repo.claim_execution("coordinator-a", backend="local", lease_ms=50)
    assert (first["task_id"], first["fence"], first["previous_owner"]) == (task, 1, None)
    # A live claim excludes every other coordinator, whatever its concurrency limit.
    assert repo.claim_execution("coordinator-b", backend="local", lease_ms=50, max_active=8) is None
    authority = DISPATCH_CLAIM.set(first)
    try:
        repo.checkpoint_execution(task, "baseline")  # The owner may write while it is live.
    finally:
        DISPATCH_CLAIM.reset(authority)
    expire()
    second = repo.claim_execution("coordinator-b", backend="local", lease_ms=60_000)
    assert (second["task_id"], second["fence"]) == (task, 2)
    assert second["previous_owner"] == "coordinator-a"
    authority = DISPATCH_CLAIM.set(first)
    try:
        with pytest.raises(ClaimLost):
            repo.checkpoint_execution(task, "optimizing")
        with pytest.raises(ClaimLost):
            repo.finish_execution(task, error_code="late", retry=True)
    finally:
        DISPATCH_CLAIM.reset(authority)
    assert not repo.renew_execution_claim(first, 60_000)
    repo.release_execution_claim(first)  # A stale release cannot free the new owner's claim.
    execution = repo.get_execution(task)
    assert (execution["stage"], execution["finished"]) == ("baseline", 0)
    assert [(c["owner_id"], c["fence"]) for c in repo.dispatch_claims()] == [("coordinator-b", 2)]
    assert repo.renew_execution_claim(second, 60_000)


def test_released_claims_keep_their_fence_and_backends_stay_separate(submitted):
    repo, _, request = submitted
    enqueue(repo, request)
    assert repo.claim_execution("remote-coordinator", backend="remote", lease_ms=50) is None
    claim = repo.claim_execution("a", backend="local", lease_ms=60_000)
    repo.release_execution_claim(claim)
    again = repo.claim_execution("b", backend="local", lease_ms=60_000)
    assert (again["fence"], again["previous_owner"]) == (2, None)  # Released, not abandoned.


def test_active_claims_are_capped_across_coordinators(submitted):
    repo, _, request = submitted
    enqueue(repo, request)
    other = second_submission(repo, request)
    first = repo.claim_execution("a", backend="local", lease_ms=60_000)
    assert repo.claim_execution("b", backend="local", lease_ms=60_000) is None
    second = repo.claim_execution("b", backend="local", lease_ms=60_000, max_active=2)
    assert {first["task_id"], second["task_id"]} == {request.meta.task_id, other}


def test_standby_coordinator_takes_over_an_abandoned_task(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    # Coordinator A claims the task and stops (process loss or partition) without releasing.
    lost = repo.claim_execution("coordinator-a", backend="local", lease_ms=50)
    standby = dispatcher(Repository(repo.root), runner)
    assert not standby.run_once()  # Live claim: the standby must wait.
    expire()
    assert standby.run_once()
    assert repo.get_task(task)["status"] == "completed"
    assert repo.get_execution(task)["stage"] == "completed"
    decision = repo.get_decision(task)
    authority = DISPATCH_CLAIM.set(lost)
    try:
        with pytest.raises(ClaimLost):
            repo.finish_execution(task, error_code="late")
    finally:
        DISPATCH_CLAIM.reset(authority)
    assert repo.get_decision(task) == decision
    claims = repo.dispatch_claims()
    assert [(c["fence"], c["expires_ms"]) for c in claims] == [(2, 0)]  # Released after success.
    assert claims[0]["owner_id"] == standby.owner_id


def test_claim_is_renewed_while_long_work_runs(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    worker = SubmissionDispatcher(
        repo,
        Settings(role="coordinator", dispatch_lease_seconds=1),
        runner_factory=lambda _: runner,
        broker_factory=lambda: CohortBroker(repo),
        recovery_factory=lambda *_: None,
    )
    # Advance the database clock only after the renewal thread has caught up.
    # A short real-time lease can expire on a busy CI runner before it is scheduled.
    now = [time.time_ns() // 1_000_000]
    monkeypatch.setattr(repo, "dispatch_now", lambda db: now[0])
    renewed = threading.Condition()
    expiries = []
    original_renew = repo.renew_execution_claim

    def record_renewal(claim, lease_ms):
        result = original_renew(claim, lease_ms)
        with renewed:
            if result:
                expiries.append(claim["expires_ms"])
            renewed.notify_all()
        return result

    monkeypatch.setattr(repo, "renew_execution_claim", record_renewal)
    original = worker._execute

    def slow(task_id, stop):
        initial_expiry = repo.dispatch_claims()[0]["expires_ms"]
        for elapsed in (600, 1200):
            now[0] = initial_expiry - worker.lease_ms + elapsed
            expected_expiry = now[0] + worker.lease_ms
            with renewed:
                assert renewed.wait_for(
                    lambda expected=expected_expiry: bool(expiries) and expiries[-1] >= expected,
                    timeout=10,
                ), "dispatcher did not renew the active claim"
        # Work has outlived the original lease, but the renewed claim excludes takeover.
        assert now[0] > initial_expiry
        assert repo.claim_execution("intruder", backend="local", lease_ms=50) is None
        original(task_id, stop)

    monkeypatch.setattr(worker, "_execute", slow)
    assert worker.run_once()
    assert repo.get_task(request.meta.task_id)["status"] == "completed"


def test_lost_claim_stops_the_owner_without_recording_an_outcome(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    worker = dispatcher(repo, runner)

    def taken_over(task_id, stop):
        claim = dict(DISPATCH_CLAIM.get())
        authority = DISPATCH_CLAIM.set(None)
        try:  # Another coordinator replaces the claim.
            with repo._transaction() as db:
                db.execute("UPDATE dispatch_claims SET token='other' WHERE task_id=?", (task_id,))
        finally:
            DISPATCH_CLAIM.reset(authority)
        assert claim["task_id"] == task
        repo.checkpoint_execution(task_id, "baseline")

    monkeypatch.setattr(worker, "_execute", taken_over)
    assert worker.run_once()
    execution = repo.get_execution(task)
    # The attempt was counted before the loss; nothing after it was committed.
    assert (execution["attempts"], execution["stage"], execution["finished"]) == (1, "queued", 0)
    assert repo.get_task(task)["status"] == "accepted"
    assert [c["token"] for c in repo.dispatch_claims()] == ["other"]


def test_dispatch_concurrency_is_limited_to_unshared_local_workers():
    assert Settings.from_env("coordinator", {}).dispatch_concurrency == 1
    assert Settings.from_env("coordinator", {"DISPATCH_CONCURRENCY": "4"}).dispatch_concurrency == 4
    with pytest.raises(ValueError, match="EXECUTION_BACKEND=local"):
        Settings.from_env(
            "coordinator", {"DISPATCH_CONCURRENCY": "2", "EXECUTION_BACKEND": "remote"}
        )
    with pytest.raises(ValueError, match="DISPATCH_LEASE_SECONDS"):
        Settings.from_env("coordinator", {"DISPATCH_LEASE_SECONDS": "301"})


def test_automatic_candidate_loop_freezes_try_limit_and_stops_after_improvement(submitted):
    repo, runner, request = submitted
    settings = Settings.from_env("coordinator", {"CANDIDATE_MAX_TRIES": "4"})
    config = {**default_workflow(), "debate_policy": json.loads(settings.debate_policy_json)}
    repo.save_submission(request, execution=config)
    worker = dispatcher(repo, runner)
    assert worker.run_once()
    task = request.meta.task_id
    report = repo.selection_report(task)[1]
    assert report["status"] == "selected"
    assert len(repo.list_proposals(task)) == 1
    assert len(repo.get_selection_session(task)["members"]) == 4
    assert repo.debate_run(task)["policy"]["max_rounds"] == 4
    assert repo.get_execution(task)["finished"]
    final_key = repo.debate_run(task)["final_report_key"]
    with repo._transaction(write=False) as db:
        final = json.loads(repo.artifacts.get(repo._ref(db, final_key)))
    assert final["reason"] == "search_verification_only" and not final["cases"]


def test_force_stop_revokes_claim_and_cannot_be_requeued(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    task = request.meta.task_id
    claim = repo.claim_execution("owner", backend="local", lease_ms=60_000)
    service = CoordinatorService(repo)
    result = service.StopOptimization(pb.OptimizationQuery(task_id=task), Mock())
    assert result.status == "failed"
    assert json.loads(result.report_json)["reason"] == "user_stopped"
    assert repo.get_execution(task)["finished"] == 1
    assert not repo.renew_execution_claim(claim, 60_000)
    authority = DISPATCH_CLAIM.set(claim)
    try:
        with pytest.raises(ClaimLost):
            repo.checkpoint_execution(task, "optimizing")
    finally:
        DISPATCH_CLAIM.reset(authority)
    assert service.StopOptimization(pb.OptimizationQuery(task_id=task), Mock()) == result
    assert not dispatcher(repo, runner).run_once()


def test_force_stop_preserves_completed_task(submitted):
    repo, runner, request = submitted
    enqueue(repo, request)
    assert dispatcher(repo, runner).run_once()
    service = CoordinatorService(repo)
    query = pb.OptimizationQuery(task_id=request.meta.task_id)
    before = service.GetOptimizationResult(query, Mock())
    assert service.StopOptimization(query, Mock()) == before


def test_force_stop_signals_active_work_and_cleans_sandboxes(submitted, monkeypatch):
    repo, runner, request = submitted
    enqueue(repo, request)
    worker = dispatcher(repo, runner)
    entered, stopped = threading.Event(), threading.Event()
    cleanup = Mock()
    monkeypatch.setattr(worker, "_cleanup", cleanup)

    def active(task_id, stop):
        entered.set()
        assert stop.wait(3)
        stopped.set()

    monkeypatch.setattr(worker, "_execute", active)
    with ThreadPoolExecutor() as pool:
        run = pool.submit(worker.run_once)
        assert entered.wait(3)
        repo.force_stop_execution(request.meta.task_id)
        assert stopped.wait(3)
        assert run.result(timeout=3)
    cleanup.assert_called_with(request.meta.task_id)
    assert repo.get_execution(request.meta.task_id)["error_code"] == "user_stopped"
