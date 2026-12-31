import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';

const script = path.join(import.meta.dirname, 'summarize_npm_audit.mjs');

function report(counts, vulnerabilities = {}) {
  return { metadata: { vulnerabilities: counts }, vulnerabilities };
}

function runAuditSummary(allReport, productionReport) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'npm-audit-summary-'));
  const allPath = path.join(directory, 'all.json');
  const productionPath = path.join(directory, 'production.json');
  const summaryPath = path.join(directory, 'step-summary.md');
  fs.writeFileSync(allPath, JSON.stringify(allReport));
  fs.writeFileSync(productionPath, JSON.stringify(productionReport));
  const result = spawnSync(process.execPath, [script, allPath, productionPath], {
    encoding: 'utf8',
    env: { ...process.env, GITHUB_STEP_SUMMARY: summaryPath },
  });
  const stepSummary = fs.existsSync(summaryPath) ? fs.readFileSync(summaryPath, 'utf8') : '';
  fs.rmSync(directory, { recursive: true, force: true });
  return { ...result, stepSummary };
}

const cleanCounts = { total: 0, critical: 0, high: 0, moderate: 0, low: 0, info: 0 };

test('renders real line breaks in stdout and the GitHub step summary', () => {
  const result = runAuditSummary(report(cleanCounts), report(cleanCounts));
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stdout, /# Frontend npm audit report\n\n## All dependencies/);
  assert.match(result.stdout, /\n## Production dependencies only\n/);
  assert.doesNotMatch(result.stdout, /\\n## Production dependencies only/);
  assert.match(result.stepSummary, /\n## Production dependencies only\n/);
  assert.doesNotMatch(result.stepSummary, /\\n## Production dependencies only/);
});

test('fails when any high or critical vulnerability exists in the full tree', () => {
  const all = report(
    { total: 1, critical: 0, high: 1, moderate: 0, low: 0, info: 0 },
    { 'example-package': {
      isDirect: false,
      severity: 'high',
      range: '<2.0.0',
      fixAvailable: false,
      via: [{ title: 'Example advisory', url: 'https://example.test/advisory' }],
    } },
  );
  const result = runAuditSummary(all, report(cleanCounts));
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Dependency audit gate failed/);
});

test('fails when any production dependency vulnerability exists', () => {
  const production = report(
    { total: 1, critical: 0, high: 0, moderate: 1, low: 0, info: 0 },
    { 'runtime-package': {
      isDirect: true,
      severity: 'moderate',
      range: '<1.5.0',
      fixAvailable: true,
      via: [{ title: 'Runtime advisory' }],
    } },
  );
  const result = runAuditSummary(report(cleanCounts), production);
  assert.equal(result.status, 1);
  assert.match(result.stderr, /Dependency audit gate failed/);
});

test('fails closed when npm audit returns an incomplete report', () => {
  const result = runAuditSummary({ error: { code: 'EJSONPARSE' } }, report(cleanCounts));
  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /valid vulnerability summary/);
});
