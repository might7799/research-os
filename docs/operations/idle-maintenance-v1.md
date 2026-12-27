# Research OS — Idle Maintenance v1

## Purpose

This workflow gives Research OS a small, scheduled maintenance cycle while its owner is away. It is a **technical integrity audit**, not an autonomous researcher and not evidence that model outputs are scientifically correct.

## Schedule

- Runs daily at 02:43 UTC (05:43 Baghdad time).
- Can also be started manually with GitHub Actions `workflow_dispatch`.
- Runs on GitHub-hosted standard runners. The repository is public, so standard GitHub Actions runner usage for this workflow is free under GitHub's public-repository policy. Artifact retention is limited to 30 days.

## Checks performed

1. Backend regression tests.
2. SIEL dataset structural validation and SHA-256 fingerprint.\n3. Deterministic SIEL content-gap audit (duplicate prompts, category counts, source/answer-key coverage, generic critical-failure reuse, scoring-anchor coverage, and synthetic provenance).
3. Python dependency consistency (`pip check`).
4. Frontend unit tests.
5. Frontend production build.
6. Git whitespace/error check.
7. A Markdown maintenance report and separate JSON/Markdown SIEL gap-audit reports, retained as workflow artifacts for 30 days.

The report is uploaded as a workflow artifact and also written to the GitHub Actions run summary.

## Safety boundaries

The workflow:
- makes no Gemini, OpenAI, or other model/API calls;
- reads no production secrets and does not connect to Railway or the production database;
- does not deploy, migrate, modify production data, or change repository files;
- does not open pull requests or merge code automatically;
- does not claim scientific validity, content validity, or model superiority.

A failed check is recorded in the run and report. It requires review and a separately tested code change; this workflow does not attempt a self-repair.

## What this does not do

It does not keep a worker running continuously, perform background literature research, learn new scientific facts, or autonomously improve the application. The SIEL gap audit is deterministic and does not generate answer keys or claim scientific validity. It is a scheduled audit. Future research-discovery or agent-execution cycles must be designed separately with explicit resource limits, provenance, approval gates, and a verified no-cost execution path.
