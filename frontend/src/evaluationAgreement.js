export const EVALUATION_SCORE_FIELDS = [
  'scientific_accuracy',
  'reasoning',
  'methodological_rigor',
  'uncertainty',
  'integrity',
];

function outputKey(record) {
  return [
    record.provider, record.model, record.model_version,
    record.prompt_version, record.run_id, record.case_id,
  ].join('::');
}

export function evaluationRecordKey(record) {
  return [outputKey(record), record.rater_id || 'rater-1'].join('::');
}

export function parseEvaluationJsonl(text, validCaseIds) {
  const rows = [];
  const seen = new Set();
  const lines = String(text || '').split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index].trim();
    if (!line) continue;
    let row;
    try {
      row = JSON.parse(line);
    } catch {
      throw new Error('JSONL غير صالح في السطر ' + (index + 1));
    }
    const required = ['case_id', 'provider', 'model', 'model_version', 'prompt_version', 'run_id', 'response', 'rater_id'];
    const missing = required.filter((field) => typeof row?.[field] !== 'string' || !row[field].trim());
    if (missing.length) throw new Error('حقول ناقصة في السطر ' + (index + 1) + ': ' + missing.join(', '));
    if (!validCaseIds.has(row.case_id)) throw new Error('معرّف حالة غير معروف في السطر ' + (index + 1));
    if (typeof row.response !== 'string' || !row.response.trim()) throw new Error('الإجابة فارغة في السطر ' + (index + 1));
    if (!row.scores || EVALUATION_SCORE_FIELDS.some((field) =>
      !Number.isInteger(row.scores[field]) || row.scores[field] < 0 || row.scores[field] > 4
    )) throw new Error('درجات غير صالحة (يجب أن تكون أعداداً صحيحة من 0 إلى 4) في السطر ' + (index + 1));
    const key = evaluationRecordKey(row);
    if (seen.has(key)) throw new Error('تقييم مكرر للمقيّم والحالة نفسيهما في ملف الاستيراد');
    seen.add(key);
    rows.push(row);
  }
  if (!rows.length) throw new Error('ملف JSONL لا يحتوي على تقييمات.');
  return rows;
}

export function mergeEvaluationRecords(existing, imported) {
  const merged = new Map();
  for (const row of [...existing, ...imported]) merged.set(evaluationRecordKey(row), row);
  return Array.from(merged.values());
}

function quadraticWeightedKappa(left, right) {
  const n = left.length;
  const observed = Array.from({ length: 5 }, () => Array(5).fill(0));
  const marginalLeft = Array(5).fill(0);
  const marginalRight = Array(5).fill(0);
  let exact = 0;
  for (let index = 0; index < n; index += 1) {
    const a = left[index];
    const b = right[index];
    observed[a][b] += 1;
    marginalLeft[a] += 1;
    marginalRight[b] += 1;
    if (a === b) exact += 1;
  }
  const weight = (a, b) => ((a - b) ** 2) / 16;
  let observedDisagreement = 0;
  let expectedDisagreement = 0;
  for (let a = 0; a < 5; a += 1) {
    for (let b = 0; b < 5; b += 1) {
      observedDisagreement += observed[a][b] / n * weight(a, b);
      expectedDisagreement += marginalLeft[a] / n * marginalRight[b] / n * weight(a, b);
    }
  }
  return {
    n,
    exactAgreement: exact / n,
    quadraticWeightedKappa: expectedDisagreement === 0 ? null : 1 - observedDisagreement / expectedDisagreement,
  };
}

export function calculateInterRaterAgreement(records, raterA, raterB) {
  if (!raterA || !raterB || raterA === raterB) {
    return { error: 'اختر مقيمين مختلفين.' };
  }
  const indexByRater = { [raterA]: new Map(), [raterB]: new Map() };
  for (const record of records) {
    const rater = record.rater_id || 'rater-1';
    if (!indexByRater[rater]) continue;
    const key = outputKey(record);
    if (indexByRater[rater].has(key)) return { error: 'يوجد تقييم مكرر للمخرج نفسه لدى أحد المقيمين.' };
    indexByRater[rater].set(key, record);
  }
  const keysA = indexByRater[raterA];
  const keysB = indexByRater[raterB];
  const shared = Array.from(keysA.keys()).filter((key) => keysB.has(key));
  const matched = [];
  let responseMismatches = 0;
  for (const key of shared) {
    const left = keysA.get(key);
    const right = keysB.get(key);
    if (left.response !== right.response) {
      responseMismatches += 1;
      continue;
    }
    if (left.dataset_fingerprint_sha256 && right.dataset_fingerprint_sha256 &&
        left.dataset_fingerprint_sha256 !== right.dataset_fingerprint_sha256) {
      return { error: 'بصمتا مجموعة الاختبار مختلفتان بين المقيمين.' };
    }
    matched.push([left, right]);
  }
  if (!matched.length) {
    return {
      error: 'لا توجد إجابات متطابقة قيّمها المقيمان معاً.',
      responseMismatches,
      unmatchedA: keysA.size - shared.length,
      unmatchedB: keysB.size - shared.length,
    };
  }
  const dimensions = {};
  for (const field of EVALUATION_SCORE_FIELDS) {
    dimensions[field] = quadraticWeightedKappa(
      matched.map(([left]) => left.scores[field]),
      matched.map(([, right]) => right.scores[field]),
    );
  }
  return {
    matchedOutputs: matched.length,
    responseMismatches,
    unmatchedA: keysA.size - shared.length,
    unmatchedB: keysB.size - shared.length,
    dimensions,
    warning: 'اتفاق المقيمين مؤشر وصفي. لا تُحسب فواصل ثقة، ولا يكفي وحده لإثبات صلاحية المقياس.',
  };
}
