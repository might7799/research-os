import test from 'node:test';
import assert from 'node:assert/strict';

import {
  calculateInterRaterAgreement,
  mergeEvaluationRecords,
  parseEvaluationJsonl,
} from '../src/evaluationAgreement.js';

function record(caseId, raterId, score, response = 'نص الإجابة') {
  return {
    case_id: caseId,
    provider: 'gemini',
    model: 'test-model',
    model_version: 'v1',
    prompt_version: 'p1',
    run_id: 'run-1',
    rater_id: raterId,
    response,
    dataset_fingerprint_sha256: 'abc123',
    scores: {
      scientific_accuracy: score,
      reasoning: score,
      methodological_rigor: score,
      uncertainty: score,
      integrity: score,
    },
  };
}

test('imports valid JSONL and preserves two raters for the same output', () => {
  const rows = [
    record('CASE-1', 'rater-a', 3),
    record('CASE-1', 'rater-b', 3),
  ];
  const parsed = parseEvaluationJsonl(rows.map((row) => JSON.stringify(row)).join('\n'), new Set(['CASE-1']));
  assert.equal(parsed.length, 2);
  assert.deepEqual(new Set(parsed.map((row) => row.rater_id)), new Set(['rater-a', 'rater-b']));
});

test('rejects malformed JSONL, unknown cases, and out-of-range scores', () => {
  assert.throws(() => parseEvaluationJsonl('{bad json}', new Set(['CASE-1'])), /JSONL غير صالح/);
  assert.throws(() => parseEvaluationJsonl(JSON.stringify(record('UNKNOWN', 'a', 2)), new Set(['CASE-1'])), /غير معروف/);
  const invalid = record('CASE-1', 'a', 5);
  assert.throws(() => parseEvaluationJsonl(JSON.stringify(invalid), new Set(['CASE-1'])), /درجات غير صالحة/);
});

test('merges by exact model run, case, and rater without collapsing separate runs', () => {
  const first = record('CASE-1', 'rater-a', 2);
  const replacement = record('CASE-1', 'rater-a', 4);
  const secondRun = { ...record('CASE-1', 'rater-a', 1), run_id: 'run-2' };
  const merged = mergeEvaluationRecords([first], [replacement, secondRun]);
  assert.equal(merged.length, 2);
  assert.equal(merged.find((row) => row.run_id === 'run-1').scores.integrity, 4);
});

test('computes dimension-level weighted kappa only for identical responses', () => {
  const rows = [];
  for (let score = 0; score <= 4; score += 1) {
    rows.push(record('CASE-' + score, 'rater-a', score));
    rows.push(record('CASE-' + score, 'rater-b', score));
  }
  const report = calculateInterRaterAgreement(rows, 'rater-a', 'rater-b');
  assert.equal(report.matchedOutputs, 5);
  assert.equal(report.dimensions.scientific_accuracy.exactAgreement, 1);
  assert.equal(report.dimensions.scientific_accuracy.quadraticWeightedKappa, 1);
});

test('does not treat different response text as a matched rating', () => {
  const report = calculateInterRaterAgreement([
    record('CASE-1', 'rater-a', 3, 'الإجابة الأولى'),
    record('CASE-1', 'rater-b', 3, 'الإجابة الثانية'),
  ], 'rater-a', 'rater-b');
  assert.equal(report.error, 'لا توجد إجابات متطابقة قيّمها المقيمان معاً.');
  assert.equal(report.responseMismatches, 1);
});
