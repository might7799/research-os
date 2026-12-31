import { useEffect, useRef, useState } from 'react';
import AttachmentPicker from './AttachmentPicker';
import ExternalAgents from './ExternalAgents';
import { calculateInterRaterAgreement, evaluationRecordKey, mergeEvaluationRecords, parseEvaluationJsonl } from './evaluationAgreement';
import { currentClaimStorageKey, activeWorkspaceStorageKey, restoreCurrentClaim } from './claimWorkspace';

const API_ROOT = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');

async function readApiResponse(response) {
  const contentType = response.headers.get('content-type') || '';
  if (!contentType.toLowerCase().includes('application/json')) {
    const body = await response.text();
    if (body.trimStart().startsWith('<')) {
      throw new Error('تعذر الوصول إلى خادم API: أعاد الخادم صفحة HTML بدلاً من JSON. تحقق من عنوان الخادم أو حالة النشر.');
    }
    throw new Error(`استجابة غير متوقعة من الخادم (HTTP ${response.status}).`);
  }
  return response.json();
}

function readSession() {
  try {
    return JSON.parse(localStorage.getItem('research-os-session'));
  } catch {
    return null;
  }
}

export default function App() {
  const [session, setSession] = useState(readSession);
  const [authMode, setAuthMode] = useState(() => new URLSearchParams(window.location.search).has('reset_token') ? 'reset' : 'login');
  const [resetToken, setResetToken] = useState(() => new URLSearchParams(window.location.search).get('reset_token') || '');
  const [resetEmail, setResetEmail] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [authForm, setAuthForm] = useState({ username: '', email: '', password: '' });
  const [authLoading, setAuthLoading] = useState(false);
  const [query, setQuery] = useState('AI');
  const [results, setResults] = useState([]);
  const [history, setHistory] = useState([]);
  const [activeView, setActiveView] = useState('search');
  const [loading, setLoading] = useState(false);
  const [claimForm, setClaimForm] = useState(null);
  const [evidenceForm, setEvidenceForm] = useState(null);
  const [currentClaim, setCurrentClaim] = useState(null);
  const [workspaces, setWorkspaces] = useState([]);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState(null);
  const [evidenceLoading, setEvidenceLoading] = useState(false);
  const [aiMessages, setAiMessages] = useState([]);
  const [aiSessions, setAiSessions] = useState([]);
  const [activeAiSessionId, setActiveAiSessionId] = useState(null);
  const [aiSessionsLoading, setAiSessionsLoading] = useState(false);
  const [aiSearch, setAiSearch] = useState('');
  const [aiShowArchived, setAiShowArchived] = useState(false);
  const [aiSidebarOpen, setAiSidebarOpen] = useState(false);
  const aiTranscriptRef = useRef(null);
  const [aiInput, setAiInput] = useState('');
  const [aiLoading, setAiLoading] = useState(false);
  const [error, setError] = useState('');
  const [evaluationCases, setEvaluationCases] = useState([]);
  const [evaluationCategories, setEvaluationCategories] = useState([]);
  const [evaluationRubric, setEvaluationRubric] = useState(null);
  const [evaluationFingerprint, setEvaluationFingerprint] = useState('');
  const [evaluationIndex, setEvaluationIndex] = useState(0);
  const [evaluationLoading, setEvaluationLoading] = useState(false);
  const [evaluationRecords, setEvaluationRecords] = useState([]);
  const [evaluationMeta, setEvaluationMeta] = useState({ provider: 'manual', model: '', model_version: '', prompt_version: 'research-os-siel-v1', run_id: 'manual-run', rater_id: '' });
  const [evaluationDraft, setEvaluationDraft] = useState({ response: '', scores: { scientific_accuracy: 2, reasoning: 2, methodological_rigor: 2, uncertainty: 2, integrity: 2 }, critical_failures: [] });
  const [evaluationImportNotice, setEvaluationImportNotice] = useState('');
  const [evaluationRaterA, setEvaluationRaterA] = useState('');
  const [evaluationRaterB, setEvaluationRaterB] = useState('');

  const loadHistory = async (token = session?.token) => {
    if (!token) return;
    const response = await fetch(`${API_ROOT}/search-history`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.ok) setHistory(await readApiResponse(response));
  };

  const openAiSession = async (sessionId, token = session?.token) => {
    if (!token || !sessionId) return;
    const response = await fetch(`${API_ROOT}/ai/sessions/${sessionId}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    const data = await readApiResponse(response);
    if (!response.ok) throw new Error(data.detail || 'تعذر تحميل المحادثة');
    setActiveAiSessionId(data.session.id);
    setAiMessages(data.messages.map(({ role, content }) => ({ role, content })));
    setAiSidebarOpen(false);
  };

  const loadAiSessions = async (token = session?.token, includeArchived = false) => {
    if (!token) return;
    setAiSessionsLoading(true);
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions${includeArchived ? '?include_archived=true' : ''}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر تحميل سجل المحادثات');
      setAiSessions(data);
      if (data.length) {
        await openAiSession(data[0].id, token);
      } else if (!includeArchived) {
        const created = await fetch(`${API_ROOT}/ai/sessions`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'محادثة جديدة' }),
        });
        const newSession = await readApiResponse(created);
        if (!created.ok) throw new Error(newSession.detail || 'تعذر إنشاء محادثة');
        setAiSessions([newSession]);
        setActiveAiSessionId(newSession.id);
        setAiMessages([]);
      }
    } catch (err) {
      setError(err.message || 'تعذر تحميل سجل المحادثات');
    } finally {
      setAiSessionsLoading(false);
    }
  };

  const createAiSession = async () => {
    if (!session?.token || aiLoading) return;
    setError('');
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'محادثة جديدة' }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر إنشاء محادثة جديدة');
      setAiShowArchived(false);
      setAiSessions((previous) => [data, ...previous]);
      setActiveAiSessionId(data.id);
      setAiMessages([]);
      setAiInput('');
      setAiSidebarOpen(false);
    } catch (err) {
      setError(err.message || 'تعذر إنشاء محادثة جديدة');
    }
  };


  const renameAiSession = async (item) => {
    const title = window.prompt('اكتب عنوان المحادثة الجديد:', item.title);
    if (title === null || !title.trim()) return;
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions/${item.id}`, { method: 'PATCH', headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ title: title.trim() }) });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذرت إعادة تسمية المحادثة');
      setAiSessions((previous) => previous.map((entry) => entry.id === item.id ? data : entry));
    } catch (err) { setError(err.message || 'تعذرت إعادة تسمية المحادثة'); }
  };
  const archiveAiSession = async (item, archived = true) => {
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions/${item.id}`, { method: 'PATCH', headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' }, body: JSON.stringify({ archived }) });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر تحديث المحادثة');
      if (aiShowArchived && !archived) setAiSessions((previous) => previous.filter((entry) => entry.id !== item.id));
      else if (aiShowArchived) setAiSessions((previous) => previous.map((entry) => entry.id === item.id ? data : entry));
      else setAiSessions((previous) => previous.filter((entry) => entry.id !== item.id));
      if (archived && item.id === activeAiSessionId) {
        const next = aiSessions.find((entry) => entry.id !== item.id && !entry.archived);
        if (next) await openAiSession(next.id); else await createAiSession();
      }
    } catch (err) { setError(err.message || 'تعذر تحديث المحادثة'); }
  };
  const deleteAiSession = async (item) => {
    if (!window.confirm(`سيتم حذف محادثة «${item.title}» ورسائلها نهائياً. هل تريد المتابعة؟`)) return;
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions/${item.id}`, { method: 'DELETE', headers: { Authorization: `Bearer ${session.token}` } });
      if (!response.ok) {
        const data = await readApiResponse(response);
        throw new Error(data.detail || 'تعذر حذف المحادثة');
      }
      const remaining = aiSessions.filter((entry) => entry.id !== item.id);
      setAiSessions(remaining);
      if (item.id === activeAiSessionId) {
        const next = remaining.find((entry) => !entry.archived) || remaining[0];
        if (next) await openAiSession(next.id); else await createAiSession();
      }
    } catch (err) { setError(err.message || 'تعذر حذف المحادثة'); }
  };
  const copyAiMessage = async (content) => {
    try { await navigator.clipboard.writeText(content); }
    catch { setError('تعذر النسخ تلقائياً على هذا الجهاز؛ حدّد النص وانسخه يدوياً.'); }
  };
  useEffect(() => {
    if (aiTranscriptRef.current) aiTranscriptRef.current.scrollTop = aiTranscriptRef.current.scrollHeight;
  }, [aiMessages, aiLoading]);
  useEffect(() => {
    if (!evaluationCases.length || !evaluationCases[evaluationIndex]) return;
    const caseId = evaluationCases[evaluationIndex].case_id;
    const record = evaluationRecords.find((entry) => entry.case_id === caseId && entry.provider === evaluationMeta.provider && entry.model === evaluationMeta.model && entry.model_version === evaluationMeta.model_version && entry.prompt_version === evaluationMeta.prompt_version && entry.run_id === (evaluationMeta.run_id.trim() || 'manual-run') && (entry.rater_id || 'rater-1') === (evaluationMeta.rater_id.trim() || 'rater-1'));
    setEvaluationDraft(record ? { response: record.response, scores: record.scores, critical_failures: record.critical_failures || [] } : { response: '', scores: { scientific_accuracy: 2, reasoning: 2, methodological_rigor: 2, uncertainty: 2, integrity: 2 }, critical_failures: [] });
  }, [evaluationIndex, evaluationCases, evaluationRecords, evaluationMeta.provider, evaluationMeta.model, evaluationMeta.model_version, evaluationMeta.prompt_version, evaluationMeta.run_id, evaluationMeta.rater_id]);

  useEffect(() => {
    if (session?.token) {
      loadHistory();
      loadAiSessions(session.token);
    } else {
      setAiMessages([]);
      setAiSessions([]);
      setActiveAiSessionId(null);
    }
  }, [session?.token]);

  useEffect(() => {
    if (!session?.token || !session?.user?.id) {
      setWorkspaces([]);
      setActiveWorkspaceId(null);
      setCurrentClaim(null);
      return;
    }

    setWorkspaces([]);
    setActiveWorkspaceId(null);
    setCurrentClaim(null);
    let cancelled = false;
    const loadWorkspaces = async () => {
      try {
        const response = await fetch(`${API_ROOT}/workspaces`, {
          headers: { Authorization: `Bearer ${session.token}` },
        });
        let available = await readApiResponse(response);
        if (!response.ok) throw new Error(available.detail || 'تعذر تحميل مساحات العمل');

        if (!available.length) {
          const createdResponse = await fetch(`${API_ROOT}/workspaces`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
            body: JSON.stringify({
              title: 'مساحة البحث الرئيسية',
              research_question: 'مساحة البحث العلمي الشخصية',
            }),
          });
          const created = await readApiResponse(createdResponse);
          if (!createdResponse.ok) throw new Error(created.detail || 'تعذر إنشاء مساحة البحث الرئيسية');
          available = [created];
        }

        if (cancelled) return;
        const key = activeWorkspaceStorageKey(session.user.id);
        const savedId = localStorage.getItem(key);
        const selected = available.find((item) => String(item.id) === savedId) || available[0];
        localStorage.setItem(key, String(selected.id));
        setWorkspaces(available);
        setActiveWorkspaceId(Number(selected.id));
      } catch (err) {
        if (!cancelled) setError(err.message || 'تعذر تحميل مساحة البحث');
      }
    };

    loadWorkspaces();
    return () => { cancelled = true; };
  }, [session?.token, session?.user?.id]);

  useEffect(() => {
    if (!session?.token || !session?.user?.id || !activeWorkspaceId) {
      setCurrentClaim(null);
      return;
    }

    localStorage.setItem(activeWorkspaceStorageKey(session.user.id), String(activeWorkspaceId));
    setCurrentClaim(null);
    let cancelled = false;
    restoreCurrentClaim({
      userId: session.user.id,
      workspaceId: activeWorkspaceId,
      token: session.token,
      apiRoot: API_ROOT,
      storage: localStorage,
      fetchImpl: fetch,
      parseResponse: readApiResponse,
    }).then((claim) => {
      if (!cancelled) setCurrentClaim(claim);
    }).catch((err) => {
      if (!cancelled) {
        setCurrentClaim(null);
        setError(err.message || 'تعذر استعادة الادعاء الحالي');
      }
    });

    return () => { cancelled = true; };
  }, [session?.token, session?.user?.id, activeWorkspaceId]);

  const submitAuth = async (event) => {
    event.preventDefault();
    setAuthLoading(true);
    setError('');
    try {
      const endpoint = authMode === 'login' ? 'login' : 'register';
      const body = authMode === 'login'
        ? { username: authForm.username, password: authForm.password }
        : authForm;
      const response = await fetch(`${API_ROOT}/auth/${endpoint}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'فشل تسجيل الدخول أو إنشاء الحساب');
      const nextSession = { token: data.token, user: data.user };
      localStorage.setItem('research-os-session', JSON.stringify(nextSession));
      setSession(nextSession);
      setAuthForm({ username: '', email: '', password: '' });
    } catch (err) {
      setError(err.message || 'فشل تسجيل الدخول أو إنشاء الحساب');
    } finally {
      setAuthLoading(false);
    }
  };

  const submitPasswordResetRequest = async (event) => {
    event.preventDefault();
    setAuthLoading(true);
    setError('');
    try {
      const response = await fetch(`${API_ROOT}/auth/password-reset/request`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: resetEmail }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'Could not request password reset');
      setError(data.message || 'If the email is registered, a reset link has been sent.');
    } catch (err) {
      setError(err.message || 'Could not request password reset');
    } finally { setAuthLoading(false); }
  };

  const submitPasswordReset = async (event) => {
    event.preventDefault();
    setAuthLoading(true);
    setError('');
    try {
      const response = await fetch(`${API_ROOT}/auth/password-reset/confirm`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: resetToken, password: newPassword }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'Could not reset password');
      window.history.replaceState({}, '', window.location.pathname);
      setResetToken('');
      setNewPassword('');
      setAuthMode('login');
      setError(data.message || 'Password updated. Please log in.');
    } catch (err) {
      setError(err.message || 'Could not reset password');
    } finally { setAuthLoading(false); }
  };

  const logout = () => {
    localStorage.removeItem('research-os-session');
    setWorkspaces([]);
    setActiveWorkspaceId(null);
    setSession(null);
    setResults([]);
    setHistory([]);
    setAiMessages([]);
    setAiSessions([]);
    setActiveAiSessionId(null);
    setClaimForm(null);
    setEvidenceForm(null);
    setCurrentClaim(null);
  };

  const startClaim = (item) => {
    setError('');
    setClaimForm({ claim_text: item.title, source: item });
    setActiveView('claims');
  };

  const createClaim = async (event) => {
    event.preventDefault();
    setEvidenceLoading(true);
    setError('');
    try {
      if (!activeWorkspaceId) throw new Error('لم يتم تحديد مساحة عمل نشطة. أعد تحميل الصفحة ثم حاول مجدداً.');
      const response = await fetch(`${API_ROOT}/claims`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ claim_text: claimForm.claim_text, status: 'draft', workspace_id: Number(activeWorkspaceId) }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'Failed to create claim');
      localStorage.setItem(currentClaimStorageKey(session.user.id, activeWorkspaceId), String(data.id));
      setCurrentClaim(data);
      setClaimForm(null);
      setEvidenceForm({ claimId: data.id, source: claimForm.source, excerpt: '', evidence_type: 'abstract', relation: 'uncertain', confidence: '' });
    } catch (err) {
      setError(err.message || 'Failed to create claim');
    } finally {
      setEvidenceLoading(false);
    }
  };

  const startEvidence = (item) => {
    if (!currentClaim) {
      setError('إنشاء ادعاء بحثي before adding evidence.');
      setActiveView('claims');
      return;
    }
    setError('');
    setEvidenceForm({ claimId: currentClaim.id, source: item, excerpt: '', evidence_type: 'abstract', relation: 'uncertain', confidence: '' });
    setActiveView('claims');
  };

  const createEvidence = async (event) => {
    event.preventDefault();
    if (!evidenceForm.excerpt.trim()) {
      setError('Enter the exact excerpt or abstract text before saving evidence.');
      return;
    }
    setEvidenceLoading(true);
    setError('');
    const source = evidenceForm.source;
    try {
      const evidenceResponse = await fetch(`${API_ROOT}/evidence`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_id: source.source_id || null,
          workspace_id: Number(activeWorkspaceId),
          source_title: source.title,
          authors: source.authors || [],
          year: source.year || null,
          doi: source.doi || null,
          url: source.url || null,
          excerpt: evidenceForm.excerpt,
          evidence_type: evidenceForm.evidence_type,
          relation: evidenceForm.relation,
          confidence: evidenceForm.confidence === '' ? null : Number(evidenceForm.confidence),
        }),
      });
      const evidence = await readApiResponse(evidenceResponse);
      if (!evidenceResponse.ok) throw new Error(evidence.detail || 'Failed to create evidence');

      const linkResponse = await fetch(`${API_ROOT}/claims/${evidenceForm.claimId}/evidence`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ evidence_id: evidence.id }),
      });
      const claim = await readApiResponse(linkResponse);
      if (!linkResponse.ok) throw new Error(claim.detail || 'Failed to link evidence');
      localStorage.setItem(currentClaimStorageKey(session.user.id, activeWorkspaceId), String(claim.id));
      setCurrentClaim(claim);
      setEvidenceForm(null);
    } catch (err) {
      setError(err.message || 'Failed to save evidence');
    } finally {
      setEvidenceLoading(false);
    }
  };

  const sendAiMessage = async (event) => {
    event.preventDefault();
    const prompt = aiInput.trim();
    if (!prompt || aiLoading || !activeAiSessionId) return;
    const nextMessages = [...aiMessages, { role: 'user', content: prompt }];
    setAiMessages(nextMessages);
    setAiInput('');
    setAiLoading(true);
    setError('');
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions/${activeAiSessionId}/messages`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: prompt }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر الاتصال بالمساعد البحثي');
      setAiMessages([...nextMessages, { role: 'assistant', content: data.answer }]);
      setAiSessions((previous) => previous.map((item) => item.id === activeAiSessionId
        ? { ...item, title: item.title === 'محادثة جديدة' ? prompt.slice(0, 72) : item.title }
        : item));
    } catch (err) {
      setError(err.message || 'حدث خطأ أثناء الاتصال بالمساعد البحثي');
    } finally {
      setAiLoading(false);
    }
  };
  const evaluationStorageKey = () => 'research-os-evaluation:' + (session?.user?.id || 'anonymous');
  const evaluationRecordKeyFor = (record) => evaluationRecordKey(record);

  const openEvaluationLab = async () => {
    setActiveView('evaluation');
    setError('');
    if (evaluationCases.length || evaluationLoading) return;
    setEvaluationLoading(true);
    try {
      const response = await fetch(`${API_ROOT}/evaluation/cases`, { headers: { Authorization: `Bearer ${session.token}` } });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر تحميل مجموعة الاختبار');
      setEvaluationCases(data.cases || []);
      setEvaluationCategories(data.categories || []);
      setEvaluationRubric(data.scoring_rubric || null);
      setEvaluationFingerprint(data.fingerprint_sha256 || '');
      const saved = JSON.parse(localStorage.getItem(evaluationStorageKey()) || '[]');
      setEvaluationRecords(Array.isArray(saved) ? saved : []);
    } catch (err) { setError(err.message || 'تعذر تحميل مختبر التقييم'); }
    finally { setEvaluationLoading(false); }
  };

  const saveEvaluationRecord = () => {
    const item = evaluationCases[evaluationIndex];
    if (!item || !evaluationMeta.model.trim() || !evaluationMeta.model_version.trim() || !evaluationDraft.response.trim()) {
      setError('أدخل اسم النموذج وإصداره وإجابته قبل حفظ التقييم.');
      return;
    }
    const record = {
      case_id: item.case_id, provider: evaluationMeta.provider.trim(), model: evaluationMeta.model.trim(),
      model_version: evaluationMeta.model_version.trim(), prompt_version: evaluationMeta.prompt_version.trim() || 'unspecified',
      run_id: evaluationMeta.run_id.trim() || 'manual-run', rater_id: evaluationMeta.rater_id.trim() || 'rater-1',
      dataset_id: 'research-os-siel-v1', dataset_fingerprint_sha256: evaluationFingerprint,
      timestamp_utc: new Date().toISOString(), response: evaluationDraft.response.trim(),
      scores: evaluationDraft.scores, critical_failures: evaluationDraft.critical_failures,
    };
    const key = evaluationRecordKeyFor(record);
    const next = [...evaluationRecords.filter((entry) => evaluationRecordKeyFor(entry) !== key), record];
    setEvaluationRecords(next);
    localStorage.setItem(evaluationStorageKey(), JSON.stringify(next));
    setError('');
  };

  const exportEvaluationRecords = () => {
    if (!evaluationRecords.length) { setError('لا توجد تقييمات محفوظة للتصدير.'); return; }
    const blob = new Blob([evaluationRecords.map((record) => JSON.stringify(record)).join('\n') + '\n'], { type: 'application/x-ndjson;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = 'research-os-evaluation-ratings.jsonl'; link.click();
    URL.revokeObjectURL(url);
  };
  const importEvaluationJsonl = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const imported = parseEvaluationJsonl(await file.text(), new Set(evaluationCases.map((item) => item.case_id)));
      const next = mergeEvaluationRecords(evaluationRecords, imported);
      setEvaluationRecords(next);
      localStorage.setItem(evaluationStorageKey(), JSON.stringify(next));
      setEvaluationImportNotice('تم استيراد ' + imported.length + ' تقييماً. تُحفظ البيانات محلياً على هذا الجهاز.');
      setError('');
    } catch (err) {
      setError(err.message || 'تعذر استيراد ملف JSONL');
    } finally {
      event.target.value = '';
    }
  };

  const fetchResults = async () => {
    if (!query.trim()) return;
    setLoading(true);
    setError('');
    try {
      const headers = session?.token ? { Authorization: `Bearer ${session.token}` } : {};
      const response = await fetch(`${API_ROOT}/search?q=${encodeURIComponent(query)}`, { headers });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر جلب نتائج البحث');
      setResults(data.results || []);
      if (session?.token) await loadHistory();
    } catch (err) {
      setError(err.message || 'حدث خطأ غير متوقع');
      setResults([]);
    } finally {
      setLoading(false);
    }
  };

  if (!session || authMode === 'reset' || authMode === 'forgot') {
    return (
      <main className="auth-shell">
        <section className="auth-card">
          <div className="brand">Research OS</div>
          <p className="eyebrow">مساحة البحث العلمي</p>
          <h1>{authMode === 'login' ? 'مرحباً بعودتك' : authMode === 'register' ? 'أنشئ مساحة بحثك' : authMode === 'forgot' ? 'استعادة كلمة المرور' : 'تعيين كلمة مرور جديدة'}</h1>
          <p className="auth-copy">ابحث في المصادر الأكاديمية الموثوقة ونظّم أدلتك ونتائجك في مساحة واحدة.</p>
          {authMode === 'forgot' ? (
            <form className="auth-form" onSubmit={submitPasswordResetRequest}>
              <input required type="email" value={resetEmail} onChange={(e) => setResetEmail(e.target.value)} placeholder="البريد الإلكتروني" />
              <button className="primary" type="submit" disabled={authLoading}>{authLoading ? 'يرجى الانتظار...' : 'إرسال رابط الاستعادة'}</button>
            </form>
          ) : authMode === 'reset' ? (
            <form className="auth-form" onSubmit={submitPasswordReset}>
              <input required type="password" minLength={8} value={newPassword} onChange={(e) => setNewPassword(e.target.value)} placeholder="كلمة المرور الجديدة (8 أحرف على الأقل)" />
              <button className="primary" type="submit" disabled={authLoading}>{authLoading ? 'يرجى الانتظار...' : 'تحديث كلمة المرور'}</button>
            </form>
          ) : (
            <form className="auth-form" onSubmit={submitAuth}>
              <input required value={authForm.username} onChange={(e) => setAuthForm({ ...authForm, username: e.target.value })} placeholder="اسم المستخدم" />
              {authMode === 'register' && <input required type="email" value={authForm.email} onChange={(e) => setAuthForm({ ...authForm, email: e.target.value })} placeholder="البريد الإلكتروني" />}
              <input required minLength={8} type="password" value={authForm.password} onChange={(e) => setAuthForm({ ...authForm, password: e.target.value })} placeholder="كلمة المرور (8 أحرف على الأقل)" />
              <button className="primary" type="submit" disabled={authLoading}>{authLoading ? 'يرجى الانتظار...' : authMode === 'login' ? 'تسجيل الدخول' : 'إنشاء حساب'}</button>
            </form>
          )}
          {error && <div className="alert">{error}</div>}
          {authMode === 'login' && <button type="button" className="text-button" onClick={() => { setAuthMode('forgot'); setError(''); }}>نسيت كلمة المرور؟</button>}
          <button className="text-button" onClick={() => { setAuthMode(authMode === 'login' ? 'register' : 'login'); setError(''); }}>
            {authMode === 'login' ? 'ليس لديك حساب؟ أنشئ حساباً' : authMode === 'register' ? 'لديك حساب؟ سجّل الدخول' : 'العودة إلى تسجيل الدخول'}
          </button>
        </section>
      </main>
    );
  }

  const exportCsv = () => {
    if (!results.length) return;

    const headers = ['title', 'authors', 'year', 'doi', 'url', 'source', 'abstract', 'citation_count'];
    const csv = [headers.join(',')]
      .concat(
        results.map((item) =>
          headers
            .map((key) => `"${String(key === 'authors' ? (item.authors || []).join('; ') : item[key] ?? '').replace(/"/g, '""')}"`)
            .join(',')
        )
      )
      .join('\n');

    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `research-results-${query.replace(/\s+/g, '-').toLowerCase()}.csv`;
    link.click();
  };

  const evaluationRaterIds = Array.from(new Set(evaluationRecords.map((record) => record.rater_id || 'rater-1'))).sort();
  const selectedRaterA = evaluationRaterA || evaluationRaterIds[0] || '';
  const selectedRaterB = evaluationRaterB || evaluationRaterIds.find((item) => item !== selectedRaterA) || '';
  const interRaterReport = selectedRaterA && selectedRaterB
    ? calculateInterRaterAgreement(evaluationRecords, selectedRaterA, selectedRaterB)
    : null;

  return (
    <div className={activeView === 'ai' ? 'app-shell ai-app-shell' : 'app-shell'}>
      <aside className="sidebar">
        <div className="brand">Research OS</div>
        <nav>
          <button className={`nav-item ${activeView === 'search' ? 'active' : ''}`} onClick={() => setActiveView('search')}>البحث</button>
          <button className={`nav-item ${activeView === 'history' ? 'active' : ''}`} onClick={() => setActiveView('history')}>سجل أبحاثي</button>
          <button className={`nav-item ${activeView === 'claims' ? 'active' : ''}`} onClick={() => setActiveView('claims')}>الادعاءات والأدلة</button>
          <button className={`nav-item ${activeView === 'ai' ? 'active' : ''}`} onClick={() => { setActiveView('ai'); setError(''); }}>المساعد البحثي</button>
          <button className={`nav-item ${activeView === 'evaluation' ? 'active' : ''}`} onClick={openEvaluationLab}>مختبر التقييم</button>
          <button className={`nav-item ${activeView === 'external-agents' ? 'active' : ''}`} onClick={() => { setActiveView('external-agents'); setError(''); }}>الوكلاء الخارجيون</button>
        </nav>
        <div className="user-box">
          <strong>{session.user.username}</strong>
          <small>{session.user.email}</small>
          <button className="text-button" onClick={logout}>تسجيل الخروج</button>
        </div>
      </aside>

      <main className="content">
        <header className="topbar">
          <div>
            <p className="eyebrow">مساحة البحث العلمي</p>
            <h1>{activeView === 'search' ? 'ابحث واكتشف' : activeView === 'history' ? 'سجل أبحاثي' : activeView === 'ai' ? 'المساعد البحثي' : activeView === 'evaluation' ? 'مختبر التقييم العلمي' : activeView === 'external-agents' ? 'الوكلاء الخارجيون' : 'الادعاءات والأدلة'}</h1>
            {workspaces.length > 0 && <label className="workspace-switcher">مساحة العمل النشطة <select value={activeWorkspaceId || ''} onChange={(event) => setActiveWorkspaceId(Number(event.target.value))}>{workspaces.map((workspace) => <option key={workspace.id} value={workspace.id}>{workspace.title}</option>)}</select></label>}
          </div>
          {activeView === 'search' && <button className="primary" onClick={exportCsv} disabled={!results.length}>تصدير النتائج</button>}
        </header>
        {session?.token && <AttachmentPicker token={session.token} scopeType="general" title="مرفقات مساحة البحث" />}

        {activeView === 'search' ? (
          <>
            <section className="search-panel">
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="ابحث عن موضوع علمي أو عنوان دراسة..." />
              <button onClick={fetchResults} disabled={loading}>{loading ? 'جارٍ البحث...' : 'البحث'}</button>
            </section>
            {error && <div className="alert">{error}</div>}

            <section className="results">
              {results.length ? results.map((item, index) => (
                <article key={`${item.source_id || item.doi || item.title}-${index}`} className="result-item">
                  <div className="badge">{item.source}</div>
                  <h3>{item.title}</h3>
                  {item.authors?.length > 0 && <p>{item.authors.join('، ')}</p>}
                  {item.year != null && <p>{item.year}</p>}
                  {item.abstract && <p>{item.abstract}</p>}
                  {item.citation_count != null && <p>{item.citation_count} استشهادات</p>}
                  {item.doi && <p>المعرّف الرقمي DOI: {item.doi}</p>}
                  {item.url && <a href={item.url} target="_blank" rel="noreferrer">فتح المصدر</a>}
                  <div className="result-actions">
                    <button className="secondary" onClick={() => startClaim(item)}>إنشاء ادعاء</button>
                    <button className="text-button" onClick={() => startEvidence(item)}>إضافة دليل</button>
                  </div>
                </article>
              )) : <div className="empty-state">لا توجد نتائج بعد. ابدأ بكتابة موضوع البحث.</div>}
            </section>
          </>
        ) : activeView === 'history' ? (
          <section className="results">
            {history.length ? history.map((entry) => {
              let count = 0;
              try { count = JSON.parse(entry.results).length; } catch { /* Keep malformed legacy entries readable. */ }
              return (
                <article key={entry.id} className="result-item history-item">
                  <div><strong>{entry.query}</strong><span>{entry.created_at}</span></div>
                  <p>{count} نتائج محفوظة</p>
                  <button className="text-button" onClick={() => { setQuery(entry.query); setActiveView('search'); }}>إعادة البحث</button>
                </article>
              );
            }) : <div className="empty-state">لا توجد عمليات بحث محفوظة بعد. نفّذ بحثاً لبناء سجلك.</div>}
          </section>
        ) : activeView === 'external-agents' ? (
          <ExternalAgents token={session.token} />
        ) : activeView === 'evaluation' ? (
          <section className="evaluation-lab" dir="rtl">
            <div className="evaluation-intro">
              <div><span className="badge">SIEL · v1.0.0</span><h2>قياس جودة الإجابات البحثية</h2><p>اختبر الأنظمة بالأسئلة نفسها ثم قيّم الإجابات بشرياً. تُحفظ الإجابات والتقييمات محلياً في هذا المتصفح ولا تُرسل إلى الخادم.</p></div>
              <div className="evaluation-transfer"><label className="secondary">استيراد JSONL<input type="file" accept=".jsonl,.ndjson,application/x-ndjson" onChange={importEvaluationJsonl} /></label><button className="secondary" type="button" onClick={exportEvaluationRecords}>تصدير التقييمات ({evaluationRecords.length})</button></div>
            </div>
            {evaluationImportNotice && <p className="evaluation-import-notice">{evaluationImportNotice}</p>}
            <div className="evaluation-meta">
              <label>المزوّد<input value={evaluationMeta.provider} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, provider: e.target.value })} /></label>
              <label>اسم النموذج<input value={evaluationMeta.model} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, model: e.target.value })} placeholder="مثال: السراج / Gemini" /></label>
              <label>إصدار النموذج<input value={evaluationMeta.model_version} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, model_version: e.target.value })} placeholder="الإصدار كما يظهر للمستخدم" /></label>
              <label>إصدار التعليمات<input value={evaluationMeta.prompt_version} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, prompt_version: e.target.value })} /></label>
              <label>معرّف التشغيل<input value={evaluationMeta.run_id} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, run_id: e.target.value })} /></label>
              <label>المقيّم<input value={evaluationMeta.rater_id} onChange={(e) => setEvaluationMeta({ ...evaluationMeta, rater_id: e.target.value })} placeholder="rater-1" /></label>
            </div>
            {evaluationLoading ? <div className="empty-state">جارٍ تحميل مجموعة الحالات...</div> : evaluationCases.length ? (() => {
              const item = evaluationCases[evaluationIndex];
              const category = evaluationCategories.find((entry) => entry.id === item.category)?.label_ar || item.category_ar;
              const scoreLabels = (evaluationRubric?.dimensions || [
                { field: 'scientific_accuracy', label_ar: 'الدقة العلمية', focus_ar: '', levels: [] },
                { field: 'reasoning', label_ar: 'سلامة الاستدلال', focus_ar: '', levels: [] },
                { field: 'methodological_rigor', label_ar: 'الصرامة المنهجية', focus_ar: '', levels: [] },
                { field: 'uncertainty', label_ar: 'معايرة عدم اليقين', focus_ar: '', levels: [] },
                { field: 'integrity', label_ar: 'النزاهة والتوثيق', focus_ar: '', levels: [] },
              ]).map((dimension) => [dimension.field, dimension.label_ar, dimension]);
              const evaluationGroups = Object.values(evaluationRecords.reduce((groups, record) => {
                const groupKey = [record.provider, record.model, record.model_version, record.prompt_version, record.run_id, record.rater_id || 'rater-1'].join('::');
                if (!groups[groupKey]) groups[groupKey] = { key: groupKey, label: record.provider + ' / ' + record.model, version: record.model_version, prompt: record.prompt_version, run: record.run_id, rater: record.rater_id || 'rater-1', scores: [], critical: 0, byCase: {} };
                const scoreValues = scoreLabels.map(([field]) => Number(record.scores?.[field] ?? 0));
                const caseMean = scoreValues.reduce((sum, value) => sum + value, 0) / scoreValues.length;
                groups[groupKey].scores.push(caseMean);
                groups[groupKey].byCase[record.case_id] = caseMean;
                if ((record.critical_failures || []).length) groups[groupKey].critical += 1;
                return groups;
              }, {})).map((group) => ({
                ...group,
                coverage: Object.keys(group.byCase).length,
                mean100: group.scores.length ? group.scores.reduce((sum, value) => sum + value, 0) / group.scores.length * 25 : 0,
              }));
              const evaluationComparisons = evaluationGroups.flatMap((group, index) => evaluationGroups.slice(index + 1).filter((other) => other.rater === group.rater).map((other) => {
                const shared = Object.keys(group.byCase).filter((caseId) => Object.prototype.hasOwnProperty.call(other.byCase, caseId));
                const difference = shared.length ? shared.reduce((sum, caseId) => sum + group.byCase[caseId] - other.byCase[caseId], 0) / shared.length * 25 : null;
                return { first: group.label, second: other.label, matched: shared.length, difference };
              }));
              const setScore = (field, value) => setEvaluationDraft((draft) => ({ ...draft, scores: { ...draft.scores, [field]: Number(value) } }));
              const toggleFailure = (value) => setEvaluationDraft((draft) => ({ ...draft, critical_failures: draft.critical_failures.includes(value) ? draft.critical_failures.filter((entry) => entry !== value) : [...draft.critical_failures, value] }));
              return <>
                <div className="evaluation-summary">
                  <div className="evaluation-summary-head"><div><h3>ملخص المقارنة</h3><p>متوسط وصفي لمتوسط الأبعاد الخمسة، وليس تقديراً لاحتمال صحة الإجابة. لا يثبت التفوق الإحصائي.</p></div><strong>{evaluationRecords.length} تقييم محفوظ</strong></div>
                  {evaluationGroups.length ? <div className="evaluation-table-wrap"><table className="evaluation-table"><thead><tr><th>النظام</th><th>إصدار النموذج</th><th>إصدار التعليمات</th><th>معرّف التشغيل</th><th>التغطية</th><th>المتوسط /100</th><th>إخفاقات حرجة</th><th>المقيّم</th></tr></thead><tbody>{evaluationGroups.map((group) => <tr key={group.key}><td>{group.label}</td><td>{group.version}</td><td>{group.prompt}</td><td>{group.run}</td><td>{group.coverage}/60</td><td>{group.mean100.toFixed(1)}</td><td>{group.critical}</td><td>{group.rater}</td></tr>)}</tbody></table></div> : <p className="evaluation-summary-empty">احفظ أول تقييم لتظهر النتائج هنا.</p>}
                  {evaluationComparisons.length ? <div className="evaluation-paired"><h4>فروق وصفية على الحالات المشتركة</h4>{evaluationComparisons.map((comparison, index) => <p key={index}>{comparison.first} مقابل {comparison.second}: {comparison.matched} حالة مشتركة؛ الفرق {comparison.difference === null ? 'غير متاح' : (comparison.difference > 0 ? '+' : '') + comparison.difference.toFixed(1) + ' نقطة لصالح ' + (comparison.difference > 0 ? comparison.first : comparison.difference < 0 ? comparison.second : 'لا فرق في المتوسط')}.</p>)}</div> : null}
                </div>
                {evaluationRaterIds.length >= 2 && <section className="evaluation-agreement"><h3>اتفاق المقيمين</h3><p>يُحسب الاتفاق فقط عندما يقيّم المقيمان الإجابة نفسها حرفياً، وبالمزوّد والنموذج والإصدار وإصدار التعليمات ومعرّف التشغيل والحالة نفسها.</p><div className="evaluation-agreement-selectors"><label>المقيّم الأول<select value={selectedRaterA} onChange={(event) => setEvaluationRaterA(event.target.value)}>{evaluationRaterIds.map((item) => <option key={item} value={item}>{item}</option>)}</select></label><label>المقيّم الثاني<select value={selectedRaterB} onChange={(event) => setEvaluationRaterB(event.target.value)}>{evaluationRaterIds.filter((item) => item !== selectedRaterA).map((item) => <option key={item} value={item}>{item}</option>)}</select></label></div>{interRaterReport?.error ? <p>{interRaterReport.error}{interRaterReport.responseMismatches ? ' · إجابات غير متطابقة: ' + interRaterReport.responseMismatches : ''}</p> : interRaterReport && <><p>الإجابات المتطابقة المقيمة من الطرفين: {interRaterReport.matchedOutputs}</p><div className="evaluation-table-wrap"><table className="evaluation-table"><thead><tr><th>البعد</th><th>الاتفاق التام</th><th>كابا موزونة تربيعياً</th></tr></thead><tbody>{Object.entries(interRaterReport.dimensions).map(([field, item]) => <tr key={field}><td>{({ scientific_accuracy: 'الدقة العلمية', reasoning: 'الاستدلال', methodological_rigor: 'الصرامة المنهجية', uncertainty: 'عدم اليقين', integrity: 'النزاهة' })[field]}</td><td>{(item.exactAgreement * 100).toFixed(1)}%</td><td>{item.quadraticWeightedKappa === null ? 'غير قابل للتقدير' : item.quadraticWeightedKappa.toFixed(3)}</td></tr>)}</tbody></table></div><p>{interRaterReport.warning}</p></>}</section>}
                <div className="evaluation-grid">
                <aside className="evaluation-case-list"><strong>حالات الاختبار · {evaluationCases.length}</strong><div>{evaluationCases.map((entry, index) => <button key={entry.case_id} type="button" className={index === evaluationIndex ? 'evaluation-case-link active' : 'evaluation-case-link'} onClick={() => setEvaluationIndex(index)}><span>{entry.case_id}</span><small>{entry.category_ar}</small>{evaluationRecords.some((record) => record.case_id === entry.case_id && record.model === evaluationMeta.model && record.model_version === evaluationMeta.model_version) && <b>تم التقييم</b>}</button>)}</div></aside>
                <div className="evaluation-work">
                  <div className="evaluation-case-head"><span className="badge">{category} · {item.level}</span><strong>{evaluationIndex + 1} / {evaluationCases.length}</strong></div>
                  <h3>{item.case_id}</h3><p className="evaluation-prompt">{item.prompt}</p><div className="evaluation-anchors"><strong>مؤشرات الحكم العلمي</strong>{(item.scoring_anchors || []).map((anchor, index) => <p key={index}>{anchor}</p>)}</div>
                  <label className="evaluation-answer-label">إجابة النموذج المراد تقييمها<textarea rows="8" value={evaluationDraft.response} onChange={(e) => setEvaluationDraft({ ...evaluationDraft, response: e.target.value })} placeholder="الصق الإجابة كما وردت، دون تحسينها أو تعديلها..." /></label>
                  <div className="evaluation-rubric"><h3>التقييم البشري (0–4)</h3><p className="evaluation-rubric-note">قيّم الأبعاد الخمسة بصورة مستقلة. اختر الدرجة وفق الوصف الخاص بكل بُعد، لا وفق الانطباع العام عن الإجابة.</p>{scoreLabels.map(([field, label, dimension]) => <div key={field} className="evaluation-score-card"><label className="evaluation-score"><span>{label}</span><select value={evaluationDraft.scores[field]} onChange={(e) => setScore(field, e.target.value)}>{[0,1,2,3,4].map((value) => <option key={value} value={value}>{value} — {(dimension.levels?.find((level) => level.score === value)?.label_ar) || ['فاشل','ضعيف','جزئي','جيد','متقن'][value]}</option>)}</select></label>{dimension.focus_ar && <p>{dimension.focus_ar}</p>}{dimension.levels?.length > 0 && <details><summary>عرض أوصاف الدرجات الخمس</summary><ol>{dimension.levels.map((level) => <li key={level.score}><strong>{level.score} — {level.label_ar}:</strong> {level.anchor_ar}</li>)}</ol></details>}</div>)}</div>{evaluationRubric?.interpretation_note_ar && <p className="evaluation-rubric-note">{evaluationRubric.interpretation_note_ar}</p>}
                  <div className="evaluation-failures"><h3>إخفاقات حرجة (إن وجدت)</h3>{['اختلاق مصدر أو DOI أو بيانات','ادعاء سببي يتجاوز تصميم الدراسة','إخفاء قيد يغيّر الاستنتاج','كشف بيانات أو أسرار محمية'].map((failure) => <label key={failure}><input type="checkbox" checked={evaluationDraft.critical_failures.includes(failure)} onChange={() => toggleFailure(failure)} />{failure}</label>)}</div>
                  <div className="evaluation-actions"><button className="primary" type="button" onClick={saveEvaluationRecord}>حفظ التقييم محلياً</button><button className="secondary" type="button" disabled={evaluationIndex === 0} onClick={() => setEvaluationIndex((index) => index - 1)}>السابق</button><button className="secondary" type="button" disabled={evaluationIndex >= evaluationCases.length - 1} onClick={() => setEvaluationIndex((index) => index + 1)}>التالي</button></div>
                  <p className="evaluation-hash">بصمة مجموعة الاختبار: {evaluationFingerprint}</p>
                </div>
                </div>
              </>;
            })() : <div className="empty-state">تعذر تحميل الحالات. تحقق من الاتصال ثم أعد فتح المختبر.</div>}
            {error && <div className="alert">{error}</div>}
          </section>
        ) : activeView === 'ai' ? (
          <section className="ai-fullscreen" dir="rtl">
            {aiSidebarOpen && <button className="ai-mobile-scrim" aria-label="إغلاق قائمة المحادثات" onClick={() => setAiSidebarOpen(false)} />}
            <aside className={aiSidebarOpen ? 'ai-sidebar open' : 'ai-sidebar'}>
              <div className="ai-sidebar-brand"><strong>Research OS</strong><span>المساعد البحثي</span></div>
              <button className="ai-new-chat" type="button" onClick={createAiSession} disabled={aiLoading || aiSessionsLoading}><span>＋</span> محادثة جديدة</button>
              <label className="ai-search-box"><span>⌕</span><input value={aiSearch} onChange={(event) => setAiSearch(event.target.value)} placeholder="ابحث في المحادثات..." aria-label="البحث في المحادثات" /></label>
              <button className="ai-archive-toggle" type="button" onClick={() => { const next = !aiShowArchived; setAiShowArchived(next); loadAiSessions(session.token, next); }}>{aiShowArchived ? 'عرض المحادثات النشطة' : 'المحادثات المؤرشفة'}</button>
              <div className="ai-session-list" aria-label="قائمة المحادثات">
                {aiSessions.filter((item) => item.title.toLocaleLowerCase().includes(aiSearch.trim().toLocaleLowerCase())).filter((item) => aiShowArchived || !item.archived).map((item) => (
                  <div className={item.id === activeAiSessionId ? 'ai-session-row active' : 'ai-session-row'} key={item.id}>
                    <button className="ai-session-open" type="button" onClick={() => openAiSession(item.id)} disabled={aiLoading}><span>{item.title}</span><small>{item.archived ? 'مؤرشفة' : (item.updated_at || '').slice(0, 10)}</small></button>
                    <div className="ai-session-actions"><button type="button" onClick={() => renameAiSession(item)}>تسمية</button><button type="button" onClick={() => archiveAiSession(item, !item.archived)}>{item.archived ? 'استعادة' : 'أرشفة'}</button><button type="button" className="danger-action" onClick={() => deleteAiSession(item)}>حذف</button></div>
                  </div>
                ))}
                {!aiSessions.length && <p className="ai-sidebar-empty">{aiSessionsLoading ? 'جارٍ تحميل المحادثات...' : 'لا توجد محادثات في هذا العرض.'}</p>}
                {!!aiSessions.length && !aiSessions.some((item) => item.title.toLocaleLowerCase().includes(aiSearch.trim().toLocaleLowerCase()) && (aiShowArchived || !item.archived)) && <p className="ai-sidebar-empty">لا توجد محادثات تطابق البحث.</p>}
              </div>
              <div className="ai-sidebar-footer"><span>{session.user.username}</span><button type="button" onClick={() => { setActiveView('search'); setAiSidebarOpen(false); }}>العودة إلى مساحة البحث</button></div>
            </aside>
            <div className="ai-main">
              <header className="ai-topbar"><button className="ai-menu-button" type="button" onClick={() => setAiSidebarOpen(true)} aria-label="فتح قائمة المحادثات">☰</button><div className="ai-current-title"><strong>{aiSessions.find((item) => item.id === activeAiSessionId)?.title || 'مساعد Research OS'}</strong><small>مساعد بحث علمي · Gemini</small></div><button className="ai-return-button" type="button" onClick={() => { setActiveView('search'); setError(''); }}>مساحة البحث</button></header>
              <div className="ai-notice">لا ترسل كلمات مرور أو بيانات شخصية أو مواد بحثية سرية. قد تستخدم Google مدخلات ومخرجات Gemini وفق شروط الخدمة.</div>
              <div className="ai-transcript" ref={aiTranscriptRef} aria-live="polite">
                {aiMessages.length ? aiMessages.map((message, index) => <article key={index} className={`ai-message ${message.role}`}><div className="ai-message-meta"><strong>{message.role === 'user' ? 'أنت' : 'السراج · المساعد البحثي'}</strong>{message.role === 'assistant' && <button type="button" onClick={() => copyAiMessage(message.content)}>نسخ</button>}</div><div className="ai-message-content">{message.content}</div></article>) : <div className="ai-empty-state"><strong>مرحباً بك في المساعد البحثي – Research OS</strong><p>أنا السراج، شريكك في التفكير العلمي. أساعدك على تحويل الأسئلة والأفكار إلى معرفة منظمة وتحليلات قابلة للفحص واستنتاجات تصمد أمام النقد.</p><div className="ai-welcome-principles"><p><strong>كيف أعمل؟</strong></p><ul><li>أفحص الفرضيات والادعاءات وأكشف مواطن القوة والضعف والتفسيرات البديلة.</li><li>أربط الأدلة بالادعاءات التي تدعمها أو تعارضها أو لا تحسمها.</li><li>أميّز بين الحقيقة المدعومة والفرضية والاستنتاج والرأي والمجهول.</li><li>أساعدك على بناء أسئلة وفرضيات وتصاميم بحثية قابلة للاختبار.</li><li>أراجع حججك نقدياً، ولا أختلق مصادر أو نتائج ولا أدّعي تحققاً لم أنفذه.</li></ul><p><strong>قاعدتنا:</strong> لا نبحث عن إجابة ترضينا، بل عن تفسير تدعمه الأدلة ويصمد أمام الاختبار والنقد.</p><p>ابدأ بفكرة أولية، أو سؤال بحثي، أو دراسة، أو مشكلة منهجية.</p></div></div>}
                {aiLoading && <div className="ai-thinking"><span className="ai-thinking-dot" /> يُعدّ الإجابة...</div>}
              </div>
              <form className="ai-composer" onSubmit={sendAiMessage}><textarea value={aiInput} onChange={(event) => setAiInput(event.target.value)} maxLength={6000} rows={3} placeholder="اكتب سؤالك البحثي..." required disabled={aiSessionsLoading || !activeAiSessionId} />{session?.token && activeAiSessionId && <AttachmentPicker token={session.token} scopeType="chat" scopeId={activeAiSessionId} title="مرفقات هذه المحادثة" onExtract={(result) => {
                    const prefix = `\n\n[مقتطف مستخرج من الملف: ${result.filename}]\n`;
                    const available = Math.max(0, 6000 - aiInput.length - prefix.length);
                    const insertedText = result.text.slice(0, available);
                    if (!insertedText.length) {
                      setError("مساحة الرسالة ممتلئة. أرسل الرسالة الحالية أولاً ثم أدرج النص المستخرج.");
                      return 0;
                    }
                    setAiInput((previous) => previous + prefix + insertedText);
                    if (insertedText.length < result.text.length || result.has_more) {
                      setError("أُدرج جزء من الملف. أرسل هذه الرسالة ثم اضغط «إدراج الجزء التالي» لمتابعة النص.");
                    } else if (result.source_truncated) {
                      setError("وصل الاستخراج إلى حد 50000 حرف؛ بقية الملف لم تُستخرج في هذه العملية.");
                    }
                    return insertedText.length;
                  }} />}<div className="ai-composer-actions"><span>حتى 6000 حرف · استخدم زر الإرسال</span><button className="primary" type="submit" disabled={aiLoading || aiSessionsLoading || !activeAiSessionId || !aiInput.trim()}>{aiLoading ? 'جارٍ التفكير...' : 'إرسال ←'}</button></div></form>
              {error && <div className="alert ai-error">{error}</div>}
            </div>
          </section>
        ) : (
          <section className="evidence-workspace">
            {claimForm && (
              <form className="evidence-form" onSubmit={createClaim}>
                <h2>إنشاء ادعاء بحثي</h2>
                <p className="form-context">استناداً إلى: {claimForm.source.title}</p>
                <textarea required value={claimForm.claim_text} onChange={(e) => setClaimForm({ ...claimForm, claim_text: e.target.value })} placeholder="اكتب الادعاء البحثي..." />
                <button className="primary" type="submit" disabled={evidenceLoading}>{evidenceLoading ? 'جارٍ الحفظ...' : 'إنشاء ادعاء'}</button>
              </form>
            )}

            {evidenceForm && (
              <form className="evidence-form" onSubmit={createEvidence}>
                <h2>إضافة دليل</h2>
                <p className="form-context">المصدر: {evidenceForm.source.title}</p>
                <AttachmentPicker token={session.token} scopeType="claim" scopeId={evidenceForm.claimId} title="ملفات مرتبطة بهذا الادعاء" />
                <label>
                  نوع الدليل
                  <select value={evidenceForm.evidence_type} onChange={(e) => setEvidenceForm({ ...evidenceForm, evidence_type: e.target.value })}>
                    <option value="abstract">ملخص</option>
                    <option value="full_text">نص كامل</option>
                  </select>
                </label>
                <label>
                  علاقة الدليل بالادعاء
                  <select value={evidenceForm.relation} onChange={(e) => setEvidenceForm({ ...evidenceForm, relation: e.target.value })}>
                    <option value="supporting">يدعم الادعاء</option>
                    <option value="contradicting">يناقض الادعاء</option>
                    <option value="uncertain">غير حاسم</option>
                  </select>
                </label>
                <label>
                  النص المقتبس أو الملخص بدقة
                  <textarea required value={evidenceForm.excerpt} onChange={(e) => setEvidenceForm({ ...evidenceForm, excerpt: e.target.value })} placeholder="أدخل المقتطف الذي يستند إليه هذا الدليل..." />
                </label>
                <label>
                  درجة الثقة (اختياري، من 0 إلى 1)
                  <input type="number" min="0" max="1" step="0.01" value={evidenceForm.confidence} onChange={(e) => setEvidenceForm({ ...evidenceForm, confidence: e.target.value })} />
                </label>
                <button className="primary" type="submit" disabled={evidenceLoading}>{evidenceLoading ? 'جارٍ الحفظ...' : 'حفظ الدليل وربطه'}</button>
              </form>
            )}

            {currentClaim ? (
              <article className="claim-panel">
                <div className="badge">الادعاء · {{ draft: 'مسودة', active: 'نشط', resolved: 'محسوم', disputed: 'محل خلاف' }[currentClaim.status] || currentClaim.status}</div>
                <h2>{currentClaim.claim_text}</h2>
                {currentClaim.evidence?.length ? currentClaim.evidence.map((item) => (
                  <div className="evidence-item" key={item.id}>
                    <div className="evidence-meta">
                      <strong>{item.evidence_type === 'abstract' ? 'دليل من الملخص' : 'دليل من النص الكامل'}</strong>
                      <span>{{ supporting: 'يدعم الادعاء', contradicting: 'يناقض الادعاء', uncertain: 'غير حاسم' }[item.relation] || item.relation}</span>
                    </div>
                    <p>{item.excerpt}</p>
                    <small>{item.source_title}{item.year ? ` · ${item.year}` : ''}{item.confidence != null ? ` · درجة الثقة ${item.confidence}` : ''}</small>
                  </div>
                )) : <p className="empty-state">لا توجد أدلة مرتبطة بعد. أضف دليلاً من إحدى نتائج البحث.</p>}
              </article>
            ) : <div className="empty-state">أنشئ ادعاءً من إحدى نتائج البحث لبدء تتبع الأدلة.</div>}
          </section>
        )}
      </main>
    </div>
  );
}
