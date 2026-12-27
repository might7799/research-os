# Scientific Intelligence Evaluation Lab (SIEL) v1

## Purpose

A reproducible first evaluation harness for Research OS. It separates software correctness, human-rated model output quality, and evidence required for comparative claims.

The v1 bank contains 60 Arabic synthetic challenge cases across evidence appraisal, research design, statistics, causal reasoning, epistemic integrity, and adversarial robustness.

## Validity boundary

This is an initial challenge set, not a validated gold-standard benchmark. Scoring anchors describe expected behaviors, not one canonical answer. Domain experts must review ambiguity and content. A composite score is descriptive and must not conceal critical failures.

## Fair comparison protocol

- Freeze dataset version/hash, system prompt, model/version, generation configuration, and date before runs.
- Submit identical prompts and identical supplied context to each system.
- Keep direct Gemini, Gemini with Research OS instructions, and other systems as separate conditions.
- Randomize and blind response labels for at least two independent subject-matter raters.
- Rate five dimensions from 0 to 4: scientific accuracy, reasoning, methodological rigor, uncertainty calibration, and integrity.
- Record critical failures separately; a high average must never cancel fabricated citations, invented data, or unsafe disclosure.
- Adjudicate material disagreements and report inter-rater agreement before comparing systems.
- Use held-out cases for final claims. Report coverage and matched-case differences.

## Result format

One JSON object per line (JSONL), with required fields: case_id, provider, model, model_version, prompt_version, run_id, response.

Recommended fields: timestamp_utc, config, config_hash, token_usage, scores, critical_failures, rater_id.

Scores must contain scientific_accuracy, reasoning, methodological_rigor, uncertainty, integrity, each from 0 to 4. Keep one record per model × case × rater. Do not store secrets or identifiable participant data.

## Commands

From repository root with backend dependencies installed:

    PYTHONPATH=backend python -m app.evaluation_lab --cases
    PYTHONPATH=backend python -m app.evaluation_lab --results ratings.jsonl --summary summary.json
    pytest backend/tests/test_evaluation_lab.py -q

The utility does not call a model, spend API credits, or assign scores automatically. Humans supply ratings. Paired comparison computes a descriptive difference on matched cases only; it does not manufacture a p-value or confidence interval.

## Next gates

1. Expert review and revision of the 60 cases.
2. Pilot rating by two independent raters; inspect agreement and ambiguous anchors.
3. Freeze v1 and create a separate held-out set.
4. Run a small, budget-capped sample manually before API automation.
5. Add critical-failure gates and uncertainty intervals only after the rating protocol is stable.
