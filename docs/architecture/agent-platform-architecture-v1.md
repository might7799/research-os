# Research OS — Agent Platform Architecture (v1)

**Status:** Architecture proposal; not production implementation  
**Baseline:** `main` at `959f9f784f0f38fe243fc1599e7f7e3f0535195b` (baseline observed during the 2026-12-27 audit)  
**Scope:** Scalable agent registry, multi-provider connectivity, collaboration, evaluation, scientific memory, and safe background operation.

## 1. Executive decision

Build one modular agent platform inside the existing Research OS application. Do not create nine disconnected subsystems and do not replace the current stack. Preserve the existing React/Vite frontend, FastAPI backend, and PostgreSQL database. Introduce explicit application services and provider adapters behind stable interfaces.

The first implementation must remain a **modular monolith** with a separately deployable background worker only when needed. This is the lowest-complexity path compatible with the current project and constrained operating budget. Do not introduce Redis, Kafka, Kubernetes, or a microservice fleet until measured load or reliability requirements justify them.

This document is a design deliverable only. It does not change production behavior, database schema, secrets, or deployment configuration.

## 2. Audit baseline and observed constraints

The audit identified the following relevant facts in the inspected repository and Railway environment:

- The backend is FastAPI and the frontend is React/Vite; PostgreSQL is the persistent database.
- `backend/app/main.py` is a large application module (approximately 3,385 lines in the inspected revision) containing multiple concerns. New agent functionality should not be added there as a large block.
- `backend/app/research_intelligence.py` classifies research requests and supplies task-specific research guidance. It is not an independent-agent runtime.
- Persistent user conversations and cumulative context already exist. Preserve their APIs and data semantics.
- The current database access path creates direct connections rather than using a bounded shared connection pool. Concurrent agent workloads make connection management a prerequisite.
- The current backend has automated tests and a Docker build workflow. Frontend automated test coverage is comparatively limited.
- The production smoke workflow contains a stale Railway hostname and should be corrected in a separate, narrowly scoped maintenance change after confirming the canonical domain.
- Railway has configured application sleeping. Background work must therefore not depend on a sleeping web process remaining alive. A worker/scheduler needs an explicit deployment and operating policy.
- The current Gemini integration is a provider-specific path. Do not duplicate provider-specific logic throughout routes or agent roles.

These observations are a design baseline, not a claim that every item has been fully load-tested. Re-run health checks and inspect current deployment state before any production change.

## 3. Architectural principles

1. **Scientific integrity:** agreement between agents is not proof. Claims must remain linked to evidence and uncertainty.
2. **Provider neutrality:** agent roles must not depend on one model vendor.
3. **Modular monolith first:** clear modules and interfaces before considering service decomposition.
4. **Durable orchestration:** tasks, attempts, budgets, and outcomes must survive process restarts.
5. **Least privilege:** each agent receives only the tools, data, and actions required for its task.
6. **Human approval for consequential actions:** no autonomous production deployment, destructive database operation, permission escalation, or external disclosure.
7. **Cost-aware operation:** every model call and background run is bounded by quotas, deadlines, and budgets.
8. **Traceability:** record inputs, evidence references, model/provider/version, tool calls, outputs, evaluations, and approvals. Do not store private model chain-of-thought.
9. **Backward compatibility:** current user, workspace, evidence, and conversation workflows continue to work during migration.
10. **Graceful degradation:** if an external provider is unavailable, the task pauses, retries within policy, or fails clearly; it must not silently fabricate a result.

## 4. Target logical architecture

### 4.1 Application layers

- **API layer:** existing FastAPI routes; thin request validation and authorization only.
- **Application services:** agent registry, task orchestration, collaboration, provider selection, memory, evaluation, budget, and approval services.
- **Domain layer:** typed entities and state transitions for agents, capabilities, tasks, runs, evidence references, and approvals.
- **Infrastructure layer:** PostgreSQL repositories, provider adapters, MCP clients, A2A clients, scheduler/worker, logging, and secret access.
- **Frontend:** agent directory, task monitor, collaboration room, evaluation dashboard, memory/provenance views, and governance controls.

Routes must call services; services must not import FastAPI route modules. Provider adapters must not own application policy or user authorization.

### 4.2 Suggested backend package layout

Keep the existing application entry point stable while moving responsibilities incrementally:

```text
backend/app/
  api/
    agents.py
    providers.py
    tasks.py
    collaborations.py
    evaluations.py
    governance.py
  domain/
    agent.py
    capability.py
    task.py
    run.py
    approval.py
  services/
    agent_registry.py
    provider_router.py
    task_orchestrator.py
    collaboration.py
    evaluation.py
    memory.py
    budget.py
    approval.py
  providers/
    base.py
    gemini.py
    openai.py
    anthropic.py
    compatible_api.py
  protocols/
    mcp_client.py
    a2a_client.py
  workers/
    runner.py
    scheduler.py
  repositories/
    agents.py
    tasks.py
    runs.py
    memories.py
  research_intelligence.py
```

This is a target structure, not a requirement to move all existing code at once. Extract one vertical slice at a time and preserve import compatibility where necessary.

## 5. Agent and provider model

Keep the concepts distinct:

- **Provider:** vendor or endpoint that serves a model/API (e.g. Gemini, OpenAI, Anthropic, or a self-hosted compatible endpoint).
- **Model:** a selectable model exposed by a provider.
- **Agent:** a Research OS role with instructions, permitted capabilities, data scope, budget, and one or more model-routing preferences.
- **Capability/tool:** a narrowly scoped operation an agent may invoke.
- **External agent:** an independently operated agent reached through a supported protocol or API.

An agent definition should include: stable ID, owner/tenant scope, display name, role, purpose, instruction version, enabled state, allowed providers/models, allowed tools, data-access policy, per-run limits, and evaluation history.

Provider credentials must be stored separately from agent definitions. Prefer environment-managed secrets for platform-owned credentials. If user-supplied credentials are supported, store encrypted secret material using a managed secret facility or a dedicated encryption key outside the database; never store plaintext API keys, return them to the frontend, or include them in logs. Do not assume a consumer chat subscription grants API access.

### 5.1 Provider adapter contract

Define a common adapter interface for:
- capability/model discovery where supported;
- request generation and structured response handling;
- timeout and cancellation;
- normalized usage/cost metadata;
- provider error classification;
- retryability and rate-limit metadata.

Do not promise identical feature support across vendors. Track capability differences explicitly (structured output, tool calls, streaming, context limits, embeddings, etc.).

### 5.2 MCP and A2A are complementary

- **MCP** connects an agent runtime to tools and contextual resources.
- **A2A** supports communication and task exchange with independently operated agents.
- **Direct APIs/webhooks** cover providers or agents that do not support either protocol.

A connected MCP server is not automatically a trusted autonomous agent. Every tool must be allow-listed, scoped, and audited. A2A discovery or an Agent Card is metadata, not proof of identity or trust; authenticate the peer and validate task payloads.

## 6. Task lifecycle and collaboration

Use an explicit durable state machine:

`queued → claimed → running → awaiting_review → succeeded`

Terminal alternatives: `failed`, `cancelled`, `expired`, `rejected`.

Each task records:
- tenant/user and workspace ownership;
- task type, objective, constraints, and priority;
- input references (not uncontrolled copies of entire workspaces);
- assigned agent(s) and routing rationale;
- status, attempt count, deadline, and idempotency key;
- token/cost/time budget;
- output references and evaluation result;
- approval requirements and audit events.

A collaboration is a parent task with bounded child tasks. The orchestrator should:
1. classify and decompose the request;
2. select agents based on capabilities, availability, quality history, privacy, and budget;
3. issue independent subtasks with minimal necessary context;
4. collect structured outputs and source/evidence references;
5. run critique or adversarial review where warranted;
6. resolve disagreements by evidence and explicit uncertainty, not majority vote;
7. synthesize a result with provenance and unresolved questions;
8. request human approval for consequential actions.

Bound review cycles (initial default: at most two critique/revision cycles per task lineage unless the user explicitly authorizes more). Detect loops and duplicate subtasks.

## 7. Proposed PostgreSQL data model

Use additive migrations only. Keep existing tables and IDs intact. All user-owned records require tenant/user ownership checks in repository queries and, where feasible, PostgreSQL row-level security.

Proposed tables (names are provisional and must be reconciled against the live schema before migration):

- `agent_providers`: provider type, endpoint metadata, owner, enabled state; no plaintext secrets.
- `provider_credentials`: credential reference, owner, encrypted payload or external secret reference, rotation metadata.
- `agent_definitions`: role, instructions version, policy, enabled state, owner.
- `agent_capabilities`: capability registry and versioned schemas.
- `agent_assignments`: many-to-many allowed provider/model/capability bindings.
- `agent_tasks`: durable task envelope, state, ownership, budgets, idempotency.
- `agent_task_attempts`: worker lease, attempt number, timing, error classification.
- `agent_runs`: one agent execution, model/provider version, usage, output reference.
- `agent_collaborations`: parent task and collaboration policy.
- `agent_messages`: structured inter-agent messages and references, not hidden reasoning.
- `agent_reviews`: critique, rubric scores, decision, reviewer identity.
- `agent_memories`: scoped memory items, provenance, confidence, validity interval, review status.
- `agent_evaluations`: benchmark case, agent/model version, rubric, score, evaluator.
- `agent_approvals`: requested action, approver, decision, timestamp, immutable context hash.
- `agent_audit_events`: append-oriented record of security-sensitive actions and state changes.
- `agent_schedules`: enabled schedules, recurrence, next run, budget and policy.

Use foreign keys, indexes for tenant/state/created time, uniqueness constraints for idempotency, and retention policies. Avoid a generic untyped JSON blob as the only representation; JSONB may hold provider-specific metadata alongside typed core columns.

Before implementing, inspect the actual production schema and migration history. Do not infer live table structure from model names or old notes.

## 8. Durable background execution

Do not rely on in-process FastAPI background tasks for durable agent work. They can be lost on restart and are unsuitable as the only scheduler for long-running work.

Recommended initial approach:
- PostgreSQL-backed task queue.
- Worker claims tasks in short transactions using row locking / `FOR UPDATE SKIP LOCKED`.
- Lease expiry and heartbeat allow recovery after worker crashes.
- Idempotency keys prevent duplicate side effects.
- A single scheduler instance (or database advisory lock) enqueues due schedules.
- Separate Railway worker service from the web service when background workloads are enabled.
- Keep web sleep policy independent from worker availability; do not disable sleep blindly.
- Add Redis only if measured throughput, latency, or queue contention justifies it.

The worker must obey per-user, per-provider, and global concurrency limits. It must stop safely on budget exhaustion, deadline, cancellation, or provider policy failure.

## 9. Scientific memory and provenance

Memory is not an unreviewed transcript summary. Store typed items such as preferences, project decisions, research claims, evidence references, methods, and unresolved questions.

Each item should include:
- source conversation/document/evidence reference;
- authoring agent and model version where relevant;
- created/updated timestamps;
- confidence and epistemic status (verified, provisional, disputed, superseded);
- scope and access policy;
- review/expiry policy;
- links to supporting and opposing evidence.

Never upgrade an uncertain claim to verified merely because multiple agents repeat it. Preserve contradictions and superseded versions. Provide correction and deletion workflows consistent with user control and legal retention requirements.

## 10. Evaluation and continuous improvement

Create an internal benchmark of 30–50 difficult cases as an initial project test set, not as a validated public benchmark. Include:
- citation/DOI integrity;
- correlation vs causation;
- observational vs experimental inference;
- clustered designs, ICC/DEFF, and unit of analysis;
- pseudoreplication and missing data;
- statistical model selection and power;
- evidence that opposes a claim;
- abstract-only inference limits;
- uncertainty calibration;
- memory fidelity and prompt-injection resistance.

Use deterministic checks where possible, reference rubrics, blinded human review for a sample, and version-to-version regression testing. Model self-grading may be one signal but cannot be the sole evaluator. Report per-dimension scores and confidence intervals where sample size supports them; avoid an unqualified single “intelligence score”.

Continuous improvement loop:
1. detect a failure pattern;
2. propose a narrowly scoped instruction/tool/workflow change;
3. create a candidate version;
4. run the regression suite;
5. compare against the stable version;
6. require human approval for policy, code, provider, or production changes;
7. deploy through the existing CI/CD path with rollback.

The system may autonomously evaluate and propose improvements. It must not rewrite its own production code, change permissions, rotate secrets, or deploy itself without explicit human authorization.

## 11. Security and governance requirements

- Enforce tenant isolation in every API and repository operation.
- Keep provider keys server-side and redact them from logs/errors.
- Apply outbound network allow-lists and SSRF protections for user-supplied endpoints.
- Treat external agent responses, MCP tool output, documents, and memory as untrusted data.
- Defend against prompt injection by separating instructions from retrieved content and limiting tool authority.
- Use short-lived, scoped credentials where possible.
- Require approval for external disclosure, destructive operations, financial actions, permission changes, and production deployment.
- Audit who/what initiated every tool call and state transition.
- Set provider allow-lists, timeouts, retries, rate limits, token budgets, and cost ceilings.
- Provide user-visible pause/disable controls for background activity and external agents.

## 12. API surface (proposed)

Version new endpoints under `/api/agents` and keep existing endpoints backward compatible.

Candidate endpoints:
- `GET/POST /api/agents`
- `GET/PATCH/DELETE /api/agents/{agent_id}`
- `GET/POST /api/providers`
- `POST /api/providers/{provider_id}/test`
- `GET/POST /api/agent-tasks`
- `GET/POST /api/agent-tasks/{task_id}/cancel`
- `GET /api/agent-tasks/{task_id}/events`
- `GET /api/collaborations/{collaboration_id}`
- `GET /api/evaluations`
- `POST /api/evaluations/run`
- `GET /api/governance/audit-events`
- `POST /api/approvals/{approval_id}/decision`

These are design candidates, not implemented routes. Use pagination, ownership checks, request schemas, and rate limits.

## 13. Frontend information architecture

Add UI incrementally after the API contracts are stable:
1. Agent directory and agent detail.
2. Provider connections and credential status (never reveal secret values).
3. Task queue and execution timeline.
4. Collaboration room with source-linked contributions and disagreements.
5. Evaluation dashboard with benchmark history.
6. Memory/provenance explorer.
7. Background activity center with pause, quotas, and reports.
8. Governance center for approvals, audit, and external access.

Preserve the existing mobile-first layout and current research workflows.

## 14. Implementation sequence and acceptance gates

### Gate 0 — Baseline hardening
- Correct stale production smoke-test hostname after confirming the canonical Railway domain.
- Add an automated production health check without exposing secrets.
- Verify environment variable names and remove malformed/unused variables only after dependency confirmation.
- Inspect live schema and migration history.
- Add frontend test runner and minimal smoke/component tests.
- Establish a bounded PostgreSQL connection pool and test connection exhaustion/recovery.
**Exit:** CI passes; production health check is accurate; no existing user workflow regresses.

### Gate 1 — Modularization and contracts
- Extract one existing concern at a time from the oversized main module.
- Define domain types and repository/service boundaries.
- Preserve existing route behavior with regression tests.
**Exit:** no breaking API changes; tests cover extracted modules.

### Gate 2 — Agent registry and provider abstraction
- Implement agent/provider/capability models and additive migrations.
- Add provider adapter contract and first adapter migration (Gemini first).
- Add agent CRUD, capability assignment, budgets, and audit.
**Exit:** one existing Gemini-backed agent can be registered and invoked through the abstraction with the same user-visible behavior as before.

### Gate 3 — Durable tasks and worker
- Add PostgreSQL task queue, leases, retries, cancellation, and idempotency.
- Deploy worker separately from web service.
- Add cost/concurrency controls and operational health.
**Exit:** a task survives web/worker restart and is not executed twice for one idempotency key.

### Gate 4 — Collaboration and external agents
- Add parent/child task orchestration and structured agent messages.
- Add MCP tool integration with allow-listing.
- Add A2A peer integration with authentication and trust policy.
- Add critique/synthesis and bounded review loops.
**Exit:** multi-agent task produces a provenance-linked report and safely handles peer failure.

### Gate 5 — Evaluation, memory, and autonomous improvement proposals
- Add benchmark registry and evaluation history.
- Add typed, provenance-linked memory.
- Add candidate-version comparison and approval workflow.
**Exit:** regression tests block a candidate that degrades critical dimensions; no autonomous production deployment.

### Gate 6 — Research discovery and idle operation
- Add user-configured literature monitoring and research opportunity reports.
- Add scheduled idle tasks with quotas and pause controls.
- Add daily/weekly reports.
**Exit:** background activity runs within explicit budgets and is observable, cancellable, and safe during service restarts.

## 15. Operational metrics

Track:
- task success/failure/retry rate and queue age;
- provider latency, rate limits, and error categories;
- cost and token usage per task, agent, user, and provider;
- database pool utilization and query latency;
- duplicate task/side-effect rate;
- evaluation scores by dimension and version;
- source verification and citation failure rate;
- worker heartbeat and schedule lag;
- approval latency and rejected action count.

Do not log raw secrets, unnecessary personal data, or hidden chain-of-thought.

## 16. Explicit non-goals for the first release

- No microservice rewrite.
- No always-on model calls without a scheduled objective.
- No automatic paid provider enrollment or spending.
- No assumption that chat subscriptions include API credits.
- No unrestricted external agent access to user workspaces.
- No self-modifying production code or unapproved deployment.
- No claim that agent consensus establishes scientific truth.

## 17. Immediate next engineering tickets

1. **T0.1:** Fix production smoke workflow URL and trigger conditions.
2. **T0.2:** Inspect and document actual PostgreSQL schema/migrations.
3. **T0.3:** Add frontend test foundation and baseline smoke tests.
4. **T0.4:** Introduce bounded database connection pooling with regression tests.
5. **T1.1:** Extract provider invocation behind an adapter without changing behavior.
6. **T1.2:** Define agent/provider/capability domain contracts.
7. **T1.3:** Add agent registry schema and API in an isolated feature branch.

**Release policy:** each ticket gets its own tests and pull request. Merge only after CI passes and production-impacting changes have an explicit deployment plan. The current stable production version remains unchanged until then.
