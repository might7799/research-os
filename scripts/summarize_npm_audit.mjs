import fs from 'node:fs';

function load(path) {
  try {
    return JSON.parse(fs.readFileSync(path, 'utf8'));
  } catch (error) {
    throw new Error(`Unable to parse npm audit report at ${path}: ${error.message}`);
  }
}

function render(label, report) {
  const counts = report.metadata?.vulnerabilities;
  if (!counts || typeof counts.total !== 'number') {
    const detail = JSON.stringify(report.error || report).slice(0, 2000);
    throw new Error(`npm audit did not return a valid vulnerability summary for ${label}: ${detail}`);
  }
  const packages = Object.entries(report.vulnerabilities || {});
  const lines = [
    `## ${label}`,
    '',
    `Total: **${counts.total ?? packages.length}** · Critical: **${counts.critical ?? 0}** · High: **${counts.high ?? 0}** · Moderate: **${counts.moderate ?? 0}** · Low: **${counts.low ?? 0}** · Info: **${counts.info ?? 0}**`,
    '',
  ];
  if (!packages.length) {
    lines.push('No vulnerable packages reported.', '');
  } else {
    lines.push('| Package | Exposure | Severity | Affected range | Fix available | Advisory |');
    lines.push('|---|---|---|---|---|---|');
    for (const [name, item] of packages.sort(([a], [b]) => a.localeCompare(b))) {
      const via = (item.via || []).filter((entry) => entry && typeof entry === 'object');
      const advisory = via.map((entry) => {
        const title = String(entry.title || 'Advisory').replaceAll('|', '\\|');
        const url = entry.url ? ` (${entry.url})` : '';
        return `${title}${url}`;
      }).join('; ') || 'Transitive dependency path';
      const fix = typeof item.fixAvailable === 'object'
        ? `Yes (${item.fixAvailable.name || name}@${item.fixAvailable.version || 'compatible'})`
        : item.fixAvailable ? 'Yes' : 'No';
      lines.push(`|${name}|${item.isDirect ? 'Direct' : 'Transitive'}|${item.severity || 'unknown'}|${String(item.range || '—').replaceAll('|', '\\|')}|${fix}|${advisory.replaceAll('|', '\\|')}|`);
    }
    lines.push('');
  }
  return lines.join('\\n');
}

const [allPath, productionPath] = process.argv.slice(2);
if (!allPath || !productionPath) {
  throw new Error('Usage: node summarize_npm_audit.mjs <all-report.json> <production-report.json>');
}
const summary = [
  '# Frontend npm audit report',
  '',
  render('All dependencies (runtime + development)', load(allPath)),
  render('Production dependencies only', load(productionPath)),
  'This report is diagnostic. A successful audit command does not establish that application code is secure.',
].join('\\n');
console.log(summary);
if (process.env.GITHUB_STEP_SUMMARY) {
  fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary + '\\n');
}
