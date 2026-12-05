import {UUID} from './submission.mjs';

const unavailable = 'Unavailable';
const activityViews = new WeakMap();
const sourceViews = new WeakMap();
const proposalViews = new WeakMap();
export function newestActivity(records) {
  const started = item => Number.isFinite(item.started_at_ms) ? item.started_at_ms : -Infinity;
  return [...records].sort((a, b) => started(a) === started(b) ? 0 : started(a) > started(b) ? -1 : 1);
}
export const humanize = value => typeof value === 'string' ? value.replaceAll('_', ' ') : unavailable;
const capitalize = value => humanize(value).replace(/^./, letter => letter.toUpperCase());
const validDuration = value => Number.isFinite(value) && value >= 0;
const durationText = value => validDuration(value) ?
  `${(value / 1000).toLocaleString(undefined, {maximumFractionDigits: 3})} s` : unavailable;
const attemptOutcomes = {
  completed: 'completed',
  running: 'is running on a worker',
  lease_expired: 'ended when the worker lease expired',
  infrastructure_failure: 'ended after an infrastructure failure',
  program_crash: 'ended after a program crash',
  quarantined: 'was quarantined',
  terminal: 'stopped without another retry',
};
export const reasonText = value => ({
  benchmark_not_qualified: 'The candidate did not meet the benchmark requirements.',
  no_reliable_improvement: 'No candidate demonstrated a reliable improvement.',
  no_reliable_weighted_gain: 'The combined runtime and memory improvement was not reliable.',
  generation_failed: 'The agent could not produce a valid code change.',
  assessment_failed: 'The proposal could not complete assessment. See the downloaded reports for details.',
  duplicate_patch_no_progress: 'Skipped: this proposal produced identical code to another proposal. Checks and benchmarks were not repeated.',
  no_actionable_progress: 'Skipped: the search found no actionable change to try next.',
  time_budget_exhausted: 'Skipped: the configured search time limit was reached.',
  call_budget_exhausted: 'Skipped: the configured limit on agent calls was reached.',
  baseline_invalidated: 'Skipped: the original program was no longer valid for comparison.',
  invalid_worker_evidence: 'Assessment stopped because the coordinator rejected the execution evidence. This does not establish that the proposed code is incorrect.',
  confirmed_program_crash: 'Assessment stopped after repeated execution confirmed a program crash.',
  infrastructure_attempts_exhausted: 'Assessment stopped because execution could not complete within the configured recovery attempt limit.',
  sandbox_cleanup_unconfirmed: 'Assessment stopped because sandbox cleanup could not be confirmed.',
  unconfirmed_program_failure: 'Assessment stopped because a reported program failure could not be confirmed.',
  unstable_program_failure: 'Assessment stopped because the program failed inconsistently across execution attempts.',
  blacklisted_execution_context: 'Assessment stopped because this execution context was blocked after an earlier confirmed failure.',
  recovery_terminal: 'Assessment stopped after execution could not recover. See Execution attempts and the downloaded reports for details.',
  evaluation_not_committed: 'Assessment results have not been committed yet.',
  generation_abstained: 'The agent did not find a safe change to propose.',
  verification_failed: 'The changed code failed automated verification.',
  review_veto_or_abstention: 'A reviewer rejected the change or could not approve it.',
  duplicate_source: 'This code was already tested in another proposal.',
  candidate_failed_during_measurement: 'The candidate failed while benchmarks were running.',
  incomparable_environment_or_baseline: 'The candidate and original could not be compared under matching conditions.',
  user_stopped: 'You cancelled this task.',
  baseline_rejected: 'The original program failed verification.',
  improvement_found: 'A candidate met the improvement requirements.',
  max_tries_reached: 'All configured attempts were used.',
}[value] || (value ? humanize(value) : 'No reason recorded.'));
const skippedBeforeAssessment = candidate => candidate.reasons?.some(reason => [
  'duplicate_patch_no_progress', 'no_actionable_progress', 'time_budget_exhausted',
  'call_budget_exhausted', 'baseline_invalidated', 'improvement_found',
].includes(reason));
function proposalStatus(candidate) {
  if (candidate.reasons?.includes('duplicate_patch_no_progress')) return 'Skipped: duplicate code';
  if (skippedBeforeAssessment(candidate) || candidate.state === 'skipped') return 'Skipped';
  return candidate.state === 'excluded' ? 'Not eligible for selection' : humanize(candidate.state);
}

export function metricText(metric, role) {
  const value = metric?.[role];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ?
      `${value.toLocaleString(undefined, {maximumFractionDigits: metric.unit === '%' ? 3 : 6})} ${metric.unit}` : unavailable;
}
const percent = value => Number.isFinite(value) ? `${Number((value * 100).toFixed(3))}%` : unavailable;
function benchmarkReasons(stats) {
  const reasons = {
    unstable_runtime: 'runtime variability exceeded the limit',
    unstable_memory: 'memory variability exceeded the limit',
    samples_too_short: 'median runtime was below the measurement minimum',
    memory_regression: Number.isFinite(stats.maximum_memory_regression) ?
      `peak or median RSS exceeded the ${percent(stats.maximum_memory_regression)} increase limit` :
      'peak or median RSS exceeded the allowed increase',
    runtime_regression: 'runtime exceeded the allowed regression for a memory-focused proposal',
    no_reliable_improvement: 'paired measurements did not establish the required improvement',
    environment_changed: 'the measurement environment changed',
    emulated_worker: 'qualification requires native execution',
  };
  return (stats.reasons || []).map(reason => reasons[reason] || humanize(reason));
}
function proposalReason(candidate, reason) {
  if (reason !== 'benchmark_not_qualified') return reasonText(reason);
  const failures = (candidate.measurements || []).filter(item => item.benchmark_details?.workload_passed === false);
  if (!failures.length) return reasonText(reason);
  const issues = failures.map(item => {
    const reasons = benchmarkReasons(item.benchmark_details);
    return reasons.length ? `${item.workload} (${reasons.join(', ')})` : item.workload;
  });
  return `Benchmark requirements failed on ${issues.join('; ')}.`;
}
export function decision(task) {
  if (task?.reason === 'user_stopped') return 'Task cancelled';
  if (task?.state === 'rejected') return 'Submitted baseline rejected';
  if (task?.state === 'failed') return 'Task failed';
  if (task?.state !== 'completed') return 'Results pending';
  return ({candidate_selected: 'Candidate selected', baseline_retained: 'Original retained'})[task.result?.outcome] || 'Decision unavailable';
}

// Poll responses are new objects even when their content is unchanged. Preserve
// source disclosures, focus and layout during timestamp/connection-only updates.
export function createResultRenderer(root) {
  let previous;
  return task => {
    const signature = JSON.stringify(task);
    if (signature === previous) return;
    renderResults(root, task);
    previous = signature;
  };
}

export function renderResults(root, task) {
  const doc = root.ownerDocument;
  function node(tag, text, parent = root) {
    const element = doc.createElement(tag);
    if (text !== undefined) element.textContent = text;
    parent.append(element); return element;
  }
  function checks(items, parent, emptyMessage = 'No check results recorded.') {
    if (!items?.length) { node('p', emptyMessage, parent); return; }
    const list = node('ul', undefined, parent);
    for (const check of items) node('li', `${check.name}: ${humanize(check.outcome)}${check.reason ? ` — ${humanize(check.reason)}` : ''}`, list);
  }
  function context(value, parent) {
    const details = node('details', undefined, parent);
    node('summary', 'Measurement environment', details);
    const list = node('dl', undefined, details);
    for (const [key, name] of [['compiler', 'Compiler'], ['image_digest', 'Compiler image'], ['worker', 'Worker'], ['hardware', 'Hardware']]) {
      node('dt', name, list); node('dd', value?.[key] || unavailable, list);
    }
  }
  function metrics(measurement, container) {
    const parent = node('section', undefined, container); parent.className = 'benchmark-workload';
    parent.setAttribute('aria-label', `Workload: ${measurement.workload}`);
    const workloadHeading = node('div', undefined, parent); workloadHeading.className = 'benchmark-workload-heading';
    node('h5', `Workload: ${measurement.workload}`, workloadHeading);
    if (measurement.workload_shape) node('p', measurement.workload_shape, workloadHeading);
    node('p', `Target: ${measurement.target || unavailable} · Execution: ${humanize(measurement.execution_mode)}`, workloadHeading);
    const stats = measurement.benchmark_details;
    const reasons = stats ? benchmarkReasons(stats) : [];
    let qualification = 'Workload result unavailable';
    if (stats?.workload_passed === true) {
      qualification = measurement.performance_qualified === false ?
        'Workload passed. Candidate failed benchmark requirements elsewhere.' : 'Workload passed';
    } else if (stats?.workload_passed === false) {
      qualification = reasons.length ? `Workload failed — ${reasons.join('; ')}.` : 'Workload failed';
    } else if (measurement.performance_qualified === true) {
      qualification = 'Candidate met benchmark requirements';
    } else if (measurement.performance_qualified === false) {
      qualification = 'Candidate failed benchmark requirements. Workload result unavailable.';
    }
    node('p', qualification, workloadHeading).className = 'benchmark-workload-result';
    const wrap = node('div', undefined, parent); wrap.className = 'measurement-scroll'; wrap.tabIndex = 0;
    wrap.setAttribute('aria-label', 'Original and candidate measurements');
    const table = node('table', undefined, wrap);
    node('caption', 'Original and candidate, tested on the same workload', table);
    const header = node('tr', undefined, node('thead', undefined, table));
    for (const name of ['Measure', 'Original', 'Candidate', 'Observations']) {
      node('th', name, header).scope = 'col';
    }
    const body = node('tbody', undefined, table);
    const measures = [['runtime', 'Median runtime'], ['runtime_variability', 'Runtime variability (MAD / median)'], ['peak_memory', 'Peak memory (RSS)']];
    if (measurement.median_memory) measures.push(['median_memory', 'Median memory (RSS)']);
    for (const [key, name] of measures) {
      const row = node('tr', undefined, body); node('th', name, row).scope = 'row';
      for (const role of ['baseline', 'candidate']) node('td', metricText(measurement[key], role), row);
      node('td', measurement[key]?.repetitions ? String(measurement[key].repetitions) : unavailable, row);
      if (['runtime', 'peak_memory'].includes(key)) node('p', `${name} uncertainty: ${measurement[key]?.uncertainty || unavailable}`, parent);
    }
    if (stats) {
      const scalar = value => typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(4) : unavailable;
      const objective = stats.objective === 'memory' ? 'memory' : 'runtime';
      const details = node('details', undefined, parent);
      node('summary', 'Gain, variability limits and statistical evidence', details);
      node('p', `Median paired ${objective} gain: ${percent(stats.median_relative_gain)}. One-sided lower bound: ${percent(stats.median_gain_lower_bound)}. Required gain: greater than ${percent(stats.minimum_relative_improvement)}.`, details);
      node('p', `Pairs above the required gain: ${stats.wins_above_minimum_gain ?? unavailable} of ${measurement.runtime?.repetitions ?? unavailable}. One-sided sign-test p-value: ${scalar(stats.one_sided_sign_p)}. Adjusted significance level: ${scalar(stats.per_case_alpha)}.`, details);
      node('p', `Runtime variability limit: ${percent(stats.maximum_relative_mad)}. Memory regression allowance: ${percent(stats.maximum_memory_regression)}. Minimum median runtime: ${Number.isFinite(stats.minimum_sample_seconds) ? `${stats.minimum_sample_seconds * 1000} ms` : unavailable}.`, details);
      if (stats.objective === 'memory') {
        node('p', `Largest memory variability (MAD / median): ${percent(stats.memory_relative_mad)}. Memory variability limit: ${percent(stats.maximum_relative_mad)}.`, details);
        node('p', `One-sided upper bound on runtime regression: ${percent(stats.runtime_regression_upper_bound)}. Allowed runtime regression: ${percent(stats.maximum_runtime_regression)}.`, details);
      }
    }
    context(measurement.context, parent);
  }
  const previousActivity = activityViews.get(root);
  const sameTask = previousActivity && previousActivity.taskId === task?.task_id;
  const terminal = ['completed', 'failed', 'rejected'].includes(task?.state);
  const activityOpen = sameTask && previousActivity.terminal === terminal ?
    previousActivity.details.open : !terminal;
  const activityFilter = sameTask ? previousActivity.filter.value : 'all';
  root.replaceChildren();
  node('h4', decision(task)).className = 'result-outcome';
  if (task?.acceptance_policy) {
    const policy = task.acceptance_policy;
    node('p', `Acceptance strictness: ${humanize(policy.preset)}`);
    const details = node('details');
    node('summary', 'Acceptance thresholds for this run', details);
    const percent = value => `${Number((value * 100).toFixed(3))}%`;
    node('p', `Runtime variability limit: ${percent(policy.maximum_relative_mad)}. Minimum runtime gain: ${percent(policy.minimum_relative_improvement)}. Minimum weighted gain: ${percent(policy.minimum_weighted_gain)}.`, details);
    node('p', `Memory regression allowance: ${percent(policy.maximum_memory_regression)}. Runtime regression allowance for memory-focused proposals: ${percent(policy.maximum_runtime_regression)}. Minimum median runtime: ${policy.minimum_sample_seconds * 1000} ms.`, details);
    node('p', `Benchmark significance level: ${percent(policy.benchmark_alpha)}. Selection significance level: ${percent(policy.selection_alpha)}. Both are adjusted for multiple comparisons. Correctness and required reviews remain mandatory.`, details);
  }
  const diagnostics = doc.createElement('div'); diagnostics.className = 'run-diagnostics';
  const backend = doc.createElement('details');
  node('summary', 'Backend details', backend);
  let backendLabel = task?.backend ? humanize(task.backend) : 'unavailable';
  if (backendLabel === 'unavailable') {
    if (task?.backend_identity) backendLabel = 'Unclassified';
    else backendLabel = terminal ? 'No identity recorded for this run' : 'No identity recorded yet';
  }
  node('p', `Agent backend: ${backendLabel}${task?.backend_identity ? ` (${task.backend_identity})` : ''}`, backend);
  node('p', 'Backend identity is recorded per agent operation. Some checks run without calling a model.', backend);
  const activity = node('details', undefined, diagnostics); activity.className = 'agent-activity'; activity.open = activityOpen;
  node('summary', 'Agent activity', activity);
  node('p', 'These records show finished agent steps. Review decisions appear under Proposals and reviews.', activity);
  const generatorRoles = ['performance', 'memory', 'architecture'];
  const assessmentRoles = ['correctness', 'critic', 'benchmark'];
  const filterLabel = node('label', 'Filter by agent', activity);
  filterLabel.htmlFor = 'agent-activity-filter';
  const filter = node('select', undefined, activity); filter.id = 'agent-activity-filter';
  for (const role of ['all', ...generatorRoles, ...assessmentRoles]) {
    const option = node('option', role === 'all' ? 'All agents' : role.charAt(0).toUpperCase() + role.slice(1), filter);
    option.value = role;
  }
  filter.value = activityFilter;
  const activityContent = node('div', undefined, activity);
  activityViews.set(root, {taskId: task?.task_id, terminal, details: activity, filter});
  const records = newestActivity(task?.agent_activity || []).map(agent => ({agent, assessments: []}));
  const generators = new Map();
  for (const record of records) {
    const {role, operation_id: proposalId, status} = record.agent;
    if (!generatorRoles.includes(role) || !UUID.test(proposalId)) continue;
    const previous = generators.get(proposalId);
    if (!previous || (previous.agent.status === 'failed' && status === 'completed')) {
      generators.set(proposalId, record);
    }
  }
  const topLevel = records.filter(record => {
    const {role, operation_id: operationId} = record.agent;
    if (!assessmentRoles.includes(role)) return true;
    // Assessment operation IDs contain the proposal ID, verification job ID, and attempt.
    const generator = generators.get(operationId.split(':', 1)[0]);
    if (!generator) return true;
    generator.assessments.push(record.agent);
    return false;
  });
  function activityItem(agent, list, assessments = []) {
    const item = node('li', `${capitalize(agent.role)}: ${capitalize(agent.status)}${agent.error ? ` · ${humanize(agent.error)}` : ''}`, list);
    for (const [key, name] of [['started_at_ms', 'Started'], ['finished_at_ms', 'Finished']]) {
      node('p', `${name}: ${Number.isFinite(agent[key]) ? new Date(agent[key]).toLocaleString() : unavailable}`, item);
    }
    node('p', `Time taken: ${durationText(agent.duration_ms)}`, item);
    if (generatorRoles.includes(agent.role)) {
      const durations = [agent, ...assessments].map(step => step.duration_ms);
      const total = durations.every(validDuration) ? durations.reduce((sum, duration) => sum + duration, 0) : null;
      node('p', `Total time taken: ${durationText(total)}`, item);
    }
    const meta = node('details', undefined, item);
    node('summary', 'Operation details', meta);
    node('p', `Backend identity: ${agent.backend_identity || 'Not recorded'}`, meta).className = 'identity';
    node('p', `Operation: ${agent.operation_id}`, meta).className = 'identity';
    return item;
  }
  function showActivity() {
    activityContent.replaceChildren();
    if (!records.length) {
      node('p', 'No completed or failed agent steps recorded yet. Active steps appear after they finish.', activityContent);
      return;
    }
    const list = doc.createElement('ul');
    for (const {agent, assessments} of topLevel) {
      const matches = filter.value === 'all' || filter.value === agent.role;
      const visible = matches ? assessments : assessments.filter(child => child.role === filter.value);
      if (!matches && !visible.length) continue;
      const item = activityItem(agent, list, assessments);
      if (visible.length) {
        const children = node('ul', undefined, item);
        children.className = 'agent-assessments';
        for (const assessment of visible) activityItem(assessment, children);
      }
    }
    if (!list.children.length) {
      node('p', 'No recorded activity for this agent yet.', activityContent);
      return;
    }
    activityContent.append(list);
  }
  filter.addEventListener('change', showActivity);
  showActivity();
  const attempts = node('details', undefined, diagnostics); attempts.className = 'execution-attempts';
  node('summary', 'Execution attempts', attempts);
  if (!task?.recovery_events?.length) node('p', 'No execution attempt records have been published yet.', attempts);
  else {
    node('p', 'Each execution job starts at attempt 1. Higher attempt numbers are retries.', attempts);
    const proposals = new Map((task.result?.candidates || []).map((candidate, index) =>
      [candidate.proposal_id, {role: candidate.role, number: index + 1}]));
    const list = node('ul', undefined, attempts);
    for (const event of task.recovery_events) {
      const proposal = proposals.get(event.proposal_id);
      const role = proposal?.role || generators.get(event.proposal_id)?.agent.role;
      const subject = role ? `${capitalize(role)} proposal` : 'Proposal';
      const reference = proposal?.number ?? event.proposal_id.slice(0, 8);
      const outcome = Object.hasOwn(attemptOutcomes, event.status) ?
        attemptOutcomes[event.status] : `status: ${humanize(event.status)}`;
      const elapsed = event.finished_at_ms - event.started_at_ms;
      const hasDuration = Number.isFinite(event.started_at_ms) && Number.isFinite(event.finished_at_ms) && elapsed >= 0;
      const duration = hasDuration ? ` · ${(elapsed / 1000).toLocaleString(undefined, {maximumFractionDigits: 3})} s elapsed` : '';
      const item = node('li', undefined, list);
      node('strong', `${subject} ${reference} · Attempt ${event.attempt} ${outcome}${duration}`, item);
      node('p', `Proposal: ${event.proposal_id} · Job: ${event.job_id || unavailable} · Worker: ${event.worker_id || unavailable}`, item).className = 'identity';
      for (const [key, name] of [['started_at_ms', 'Started'], ['finished_at_ms', 'Finished']]) {
        node('p', `${name}: ${Number.isFinite(event[key]) ? new Date(event[key]).toLocaleString() : unavailable}`, item);
      }
    }
  }
  diagnostics.append(backend);
  if (!task || !['completed', 'failed', 'rejected'].includes(task.state)) {
    node('p', 'Results and downloads become available after the task finishes.');
    root.append(diagnostics); return;
  }
  const result = task.result;
  if (result?.candidate_loop) {
    node('p', `Candidates attempted: ${result.candidate_loop.tries_used} of ${result.candidate_loop.max_tries}. ${reasonText(result.candidate_loop.stop_reason)}`);
  }
  node('p', reasonText(result?.reason || task.reason));
  if (result?.outcome === 'baseline_retained') node('p', 'Your original code is the result of this run. The measurements below describe proposed changes that were not selected.');
  node('p', `Execution: ${humanize(task.execution_mode)} · Target: ${task.target || unavailable}`, backend);
  if (result) {
    const files = node('details', undefined, backend);
    node('summary', 'File verification', files);
    node('p', `Result code SHA-256: ${result.selected_source?.sha256 || unavailable}`, files).className = 'identity';
    node('p', `Result code size: ${result.selected_source?.size_bytes ?? unavailable} bytes`, files);
    node('p', `Report SHA-256: ${result.report?.sha256 || unavailable}`, files).className = 'identity';
    node('h4', 'Result measurements');
    if (result.runtime || result.peak_memory) metrics({...result, workload: 'selected candidate summary',
      target: task.target, execution_mode: task.execution_mode}, root);
    else {
      node('p', 'No comparable measurements are recorded for the result code. Check each proposal below for its measurements.');
    }
  }
  node('h4', 'Overall checks'); checks(task.checks?.length ? task.checks : result?.checks);
  if (result) {
    const previousProposals = proposalViews.get(root);
    const previousCards = previousProposals && previousProposals.taskId === task.task_id ? previousProposals.cards : null;
    const cards = new Map();
    proposalViews.set(root, {taskId: task.task_id, cards});
    node('h4', 'Proposals and reviews');
    node('p', 'Compare each agent’s proposal, see why it was selected or excluded, and inspect its checks and code.').className = 'muted';
    if (!result.candidates?.length) node('p', 'No proposal summaries recorded.');
    for (const [candidateIndex, candidate] of (result.candidates || []).entries()) {
      const card = node('details'); card.className = 'proposal';
      card.open = previousCards?.get(candidate.proposal_id)?.open || false;
      cards.set(candidate.proposal_id, card);
      const role = candidate.role ? `${humanize(candidate.role)} proposal` : 'Proposal';
      const title = role.charAt(0).toUpperCase() + role.slice(1);
      const status = proposalStatus(candidate);
      const skipped = skippedBeforeAssessment(candidate) || candidate.state === 'skipped';
      const generated = task.sources?.generated?.find(item => item.proposal_id === candidate.proposal_id);
      const tone = candidate.state === 'selected' ? 'positive' : skipped ? 'neutral' :
        candidate.state === 'excluded' ? 'warning' : 'neutral';
      card.setAttribute('data-tone', tone);
      const summary = node('summary', undefined, card);
      const heading = node('span', undefined, summary); heading.className = 'proposal-heading';
      node('span', title, heading).className = 'proposal-title';
      node('span', status, heading).className = `proposal-status ${tone}`;
      const explanation = candidate.reasons?.length ? candidate.reasons.map(reason => proposalReason(candidate, reason)).join(' ') :
        candidate.state === 'selected' ? 'This proposal is the result code for this run.' :
        candidate.state === 'eligible' ? 'Passed the eligibility gates. Final selection compares the eligible proposals.' :
        'No selection issues recorded.';
      node('span', explanation, summary).className = 'proposal-explanation';
      const passed = (candidate.checks || []).filter(check => ['passed', 'approved'].includes(check.outcome)).length;
      const total = candidate.checks?.length || 0;
      node('span', `Proposal ${candidateIndex + 1} · ${total ? `${passed} of ${total} checks approved or passed` : 'No check results'} · ${candidate.measurements?.length || 0} measured workloads`, summary).className = 'proposal-overview';
      const section = node('div', undefined, card); section.className = 'proposal-body';
      card.disclosures = new Map();
      function disclosure(key, label, parent = section) {
        const details = node('details', undefined, parent);
        details.open = previousCards?.get(candidate.proposal_id)?.disclosures?.get(key)?.open || false;
        card.disclosures.set(key, details);
        node('summary', label, details);
        return details;
      }
      if (generated) {
        const sourceButton = node('button', generated.files?.length ? 'Compare code with original' : 'View source details', section);
        sourceButton.type = 'button'; sourceButton.className = 'secondary';
        sourceButton.addEventListener('click', () => {
          const sourceView = sourceViews.get(root);
          if (!sourceView) return;
          sourceView.details.open = true;
          sourceView.select.value = `proposal:${candidate.proposal_id}`;
          sourceView.showSource();
          sourceView.details.scrollIntoView?.({block: 'start', behavior: 'smooth'});
          sourceView.select.focus?.();
        });
      }
      node('h5', 'Checks and reviews', section);
      const reviewRows = (candidate.checks || []).filter(check => check.name.endsWith(' reviewer'));
      const automatedRows = (candidate.checks || []).filter(check => !check.name.endsWith(' reviewer'));
      const reviewList = node('div', undefined, section); reviewList.className = 'proposal-reviews';
      for (const name of ['correctness reviewer', 'critic reviewer']) {
        const matches = reviewRows.filter(check => check.name === name);
        const row = node('div', undefined, reviewList); row.className = 'proposal-review';
        const nameLabel = name === 'correctness reviewer' ? 'Correctness reviewer' : 'Critic reviewer';
        node('span', nameLabel, row);
        const verdict = matches.length ? matches.map(check => humanize(check.outcome)).join(', ') :
          skipped ? 'Not run · skipped' : 'No decision recorded';
        const badge = node('span', verdict, row); badge.className = 'review-verdict';
        row.setAttribute('data-tone', matches.some(check => ['rejected', 'abstained', 'failed'].includes(check.outcome)) ? 'warning' :
          matches.length && matches.every(check => ['approved', 'passed'].includes(check.outcome)) ? 'positive' : 'neutral');
        for (const check of matches) {
          if (check.reason) node('p', humanize(check.reason), row);
          if (check.review_summary) node('p', check.review_summary, row);
          const messages = [
            ...(check.blocking_findings || []),
            ...(check.review_findings || []).map(finding => `${capitalize(finding.severity)}: ${finding.message}`),
          ];
          if (messages.length) {
            const findings = node('ul', undefined, row);
            for (const message of messages) node('li', message, findings);
          }
          if (name === 'critic reviewer' && ['rejected', 'abstained'].includes(check.outcome) &&
              !check.reason && !check.review_summary && !messages.length) {
            node('p', check.outcome === 'abstained' ?
              'No abstention details were recorded.' : 'No rejection details were recorded.', row);
          }
        }
      }
      if (!candidate.checks?.length) node('p', skipped ?
        'Checks were not run because this proposal was skipped before assessment.' : 'No check results recorded.', section).className = 'muted';
      if (automatedRows.length) {
        const count = automatedRows.filter(check => check.outcome === 'passed').length;
        checks(automatedRows, disclosure('checks', `Automated tests · ${count} of ${automatedRows.length} passed`));
      }
      const measurements = disclosure('measurements', `Benchmark measurements · ${candidate.measurements?.length || 0} workloads`);
      if (!candidate.measurements?.length) node('p', skipped ?
        'Benchmarks were not run because this proposal was skipped before assessment.' :
        'No benchmark measurements recorded for this proposal.', measurements);
      for (const measurement of candidate.measurements || []) metrics(measurement, measurements);
      const activityDetails = disclosure('activity', 'Agent activity and technical details');
      node('p', `Proposal ID: ${candidate.proposal_id}`, activityDetails).className = 'identity';
      const operations = newestActivity((task.agent_activity || []).filter(agent =>
        agent.operation_id === candidate.proposal_id || agent.operation_id?.startsWith(`${candidate.proposal_id}:`)));
      if (!operations.length) node('p', 'No agent activity has been recorded for this proposal.', activityDetails);
      else {
        const list = node('ul', undefined, activityDetails);
        for (const agent of operations) {
          const action = agent.operation_id === candidate.proposal_id ? 'Code generation' :
            `${capitalize(agent.role)} agent`;
          const item = node('li', `${action}: ${capitalize(agent.status)}${agent.error ? ` · ${humanize(agent.error)}` : ''}`, list);
          node('p', `Backend identity: ${agent.backend_identity || 'Not recorded'}`, item).className = 'identity';
          for (const [key, name] of [['started_at_ms', 'Started'], ['finished_at_ms', 'Finished']]) {
            node('p', `${name}: ${Number.isFinite(agent[key]) ? new Date(agent[key]).toLocaleString() : unavailable}`, item);
          }
          node('p', `Time taken: ${durationText(agent.duration_ms)}`, item);
        }
      }

    }
  }
  const previousSource = sourceViews.get(root);
  const sameSourceTask = previousSource && previousSource.taskId === task.task_id;
  const details = node('details'); details.className = 'source-details';
  details.open = sameSourceTask ? previousSource.details.open : false;
  node('summary', 'Original and selected source', details);
  const original = task.sources?.original, selected = task.sources?.selected;
  const comparisonNote = node('p', undefined, details);
  const columns = node('div', undefined, details); columns.className = 'source-comparison';
  const left = node('section', undefined, columns); left.className = 'source-column';
  const leftControls = node('div', undefined, left); leftControls.className = 'source-controls';
  node('h5', 'Original submitted source', leftControls);
  function sourceFiles(files, title, parent, emptyMessage) {
    if (!files?.length) node('p', emptyMessage, parent);
    for (const source of files || []) {
      node('p', source.name, parent).className = 'source-name';
      const pre = node('pre', undefined, parent); pre.tabIndex = 0;
      pre.setAttribute('aria-label', `${title}: ${source.name}`); node('code', source.text, pre);
    }
  }
  sourceFiles(original, 'Original submitted source', left,
    'Preview unavailable. Download the result code or reports to inspect the saved files.');
  const right = node('section', undefined, columns); right.className = 'source-column';
  const controls = node('div', undefined, right); controls.className = 'source-controls';
  const label = node('label', 'Source to compare', controls); label.htmlFor = 'source-choice';
  const select = node('select', undefined, controls); select.id = 'source-choice';
  const choices = [{value: 'selected', label: 'Selected source', files: selected}];
  for (const [index, candidate] of (task.sources?.generated || []).entries()) {
    const role = candidate.role ? humanize(candidate.role) : 'agent';
    const title = `${role.charAt(0).toUpperCase()}${role.slice(1)} proposal ${index + 1}`;
    choices.push({value: `proposal:${candidate.proposal_id}`,
      label: `${title} · ${candidate.proposal_id.slice(0, 8)}${candidate.files?.length ? '' : ' (preview unavailable)'}`,
      files: candidate.files, candidate, title});
  }
  for (const choice of choices) {
    const option = node('option', choice.label, select); option.value = choice.value;
  }
  select.value = sameSourceTask && choices.some(choice => choice.value === previousSource.select.value) ?
    previousSource.select.value : 'selected';
  const preview = node('div', undefined, right);
  sourceViews.set(root, {taskId: task.task_id, details, select, showSource});
  function showSource() {
    const choice = choices.find(item => item.value === select.value) || choices[0];
    preview.replaceChildren();
    const title = choice.title || 'Selected source';
    comparisonNote.textContent = original?.length && choice.files?.length ?
      `${title} ${JSON.stringify(original) === JSON.stringify(choice.files) ? 'matches' : 'differs from'} the original.` :
      'Choose the selected source or an agent proposal to compare with the original code.';
    if (!choice.candidate) {
      sourceFiles(choice.files, title, preview, task.state !== 'completed' ?
        'No result code was selected because this task did not complete.' :
        'Preview unavailable. Download the result code or reports to inspect the saved files.');
      if (choices.length === 1) node('p', 'No generated candidate source is available in the recorded evidence.', preview);
      return;
    }
    const candidate = choice.candidate;
    const summary = result?.candidates?.find(item => item.proposal_id === candidate.proposal_id);
    const reasons = summary?.reasons || [];
    sourceFiles(choice.files, title, preview, candidate.state === 'skipped' ?
      'This candidate was skipped because the search had stopped.' :
      reasons.includes('generation_failed') ?
      'No candidate code was produced: generation failed before a valid source bundle was recorded.' :
      'Generated source preview unavailable. Generation may have failed or no previewable source was recorded.');
    node('h5', `${title} · ${proposalStatus(summary || candidate)}`, preview);
    node('p', candidate.proposal_id, preview).className = 'identity';
    if (reasons.length) node('p', reasons.map(reasonText).join(' '), preview);
    node('p', 'Generated candidate code may be rejected or fail compilation. This preview does not change the selected result.', preview);
  }
  select.addEventListener('change', showSource);
  showSource();
  root.append(diagnostics);
}

export class DownloadController {
  constructor({fetcher = (...args) => fetch(...args), onChange = () => {}, save,
    digest = async buffer => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', buffer)),
      b => b.toString(16).padStart(2, '0')).join('')} = {}) {
    Object.assign(this, {fetcher, onChange, save, digest}); this.generation = 0;
  }
  cancel() { ++this.generation; this.controller?.abort(); clearTimeout(this.timer); this.controller = null;
    this.active = false; this.onChange('idle'); }
  async download(taskId, kind) {
    if (this.active) return;
    if (!UUID.test(taskId) || !['bundle', 'source'].includes(kind)) throw new Error('invalid_request');
    const generation = ++this.generation, controller = new AbortController();
    this.controller = controller; this.active = true; this.onChange('downloading');
    const timer = setTimeout(() => controller.abort(), 300000);
    this.timer = timer;
    try {
      const response = await this.fetcher(`/api/v1/tasks/${taskId}/download?kind=${kind}`, {
        method: 'GET', credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal,
      });
      if (generation !== this.generation) { await response.body?.cancel(); return; }
      async function reject(code) { await response.body?.cancel(); throw new Error(code); }
      if (!response.ok) await reject(response.status === 409 ? 'unavailable' : 'failed');
      const expected = response.headers.get('X-Content-SHA256');
      if (!/^[0-9a-f]{64}$/.test(expected || '') ||
        !response.headers.get('Content-Type')?.startsWith('application/zip')) await reject('integrity');
      const budget = 512 * 1024 ** 2;
      if (Number(response.headers.get('Content-Length')) > budget) await reject('integrity');
      const reader = response.body.getReader(), chunks = []; let size = 0;
      try {
        for (;;) {
          const {done, value} = await reader.read(); if (done) break;
          size += value.byteLength;
          if (size > budget) throw new Error('integrity');
          chunks.push(value);
        }
      } catch (error) { await reader.cancel(); throw error; }
      const blob = new Blob(chunks, {type: 'application/zip'});
      if (await this.digest(await blob.arrayBuffer()) !== expected) throw new Error('integrity');
      if (generation !== this.generation) return;
      if (controller.signal.aborted) throw new Error('failed');
      this.save(blob, `task-${taskId}-${kind}.zip`); this.onChange('verified');
    } catch (error) {
      if (generation === this.generation) this.onChange(['unavailable', 'integrity'].includes(error.message) ? error.message : 'failed');
    } finally {
      clearTimeout(timer);
      if (generation === this.generation) { this.active = false; this.controller = null; }
    }
  }
}

export function saveAttachment(blob, name) {
  const url = URL.createObjectURL(blob), anchor = document.createElement('a');
  anchor.href = url; anchor.download = name; document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
