import { useEffect, useRef, useState } from 'react';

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
  const [evaluationDatasetFingerprint, setEvaluationDatasetFingerprint] = useState('');
  const [evaluationCategory, setEvaluationCategory] = useState('all');
  const [evaluationSelectedCaseId, setEvaluationSelectedCaseId] = useState('');
  const [evaluationProvider, setEvaluationProvider] = useState('research_os');
  const [evaluationModel, setEvaluationModel] = useState('Research OS · السراج');
  const [evaluationModelVersion, setEvaluationModelVersion] = useState('');
  const [evaluationPromptVersion, setEvaluationPromptVersion] = useState('research-os-prompt-v1');
  const [evaluationResponse, setEvaluationResponse] = useState('');
  const [evaluationScores, setEvaluationScores] = useState({
    scientific_accuracy: null, reasoning: null, methodological_rigor: null, uncertainty: null, integrity: null,
  });
  const [evaluationCriticalFailures, setEvaluationCriticalFailures] = useState('');
  const [evaluationResults, setEvaluationResults] = useState(() => {
    try { const stored = JSON.parse(localStorage.getItem('research-os-evaluation-results-v1') || '[]'); return Array.isArray(stored) ? stored : []; }
    catch { return []; }
  });
  const [evaluationLoading, setEvaluationLoading] = useState(false);
  const [evaluationError, setEvaluationError] = useState('');
  const [evaluationNotice, setEvaluationNotice] = useState('');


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
    localStorage.setItem('research-os-evaluation-results-v1', JSON.stringify(evaluationResults));
  }, [evaluationResults]);

  useEffect(() => {
    if (activeView !== 'evaluation' || !session?.token || evaluationCases.length) return undefined;
    let cancelled = false;
    setEvaluationLoading(true);
    setEvaluationError('');
    fetch(API_ROOT + '/evaluation/cases', { headers: { Authorization: 'Bearer ' + session.token } })
      .then(readApiResponse)
      .then((data) => {
        if (cancelled) return;
        setEvaluationCases(data.cases || []);
        setEvaluationDatasetFingerprint(data.fingerprint_sha256 || '');
        setEvaluationSelectedCaseId(data.cases?.[0]?.case_id || '');
      })
      .catch((err) => {
        if (!cancelled) setEvaluationError(err.message || 'تعذر تحميل مجموعة الاختبار');
      })
      .finally(() => {
        if (!cancelled) setEvaluationLoading(false);
      });
    return () => { cancelled = true; };
  }, [activeView, session?.token, evaluationCases.length]);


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
      const response = await fetch(`${API_ROOT}/claims`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ claim_text: claimForm.claim_text, status: 'draft' }),
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'Failed to create claim');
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
      const claim = await linkResponse.json();
      if (!linkResponse.ok) throw new Error(claim.detail || 'Failed to link evidence');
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


  const filteredEvaluationCases = evaluationCases.filter((item) => evaluationCategory === 'all' || item.category === evaluationCategory);
  const activeEvaluationCase = filteredEvaluationCases.find((item) => item.case_id === evaluationSelectedCaseId) || filteredEvaluationCases[0] || null;

  const copyEvaluationPrompt = async () => {
    if (!activeEvaluationCase) return;
    try {
      await navigator.clipboard.writeText(activeEvaluationCase.prompt);
      setEvaluationNotice('تم نسخ سؤال الاختبار. نفّذه في النموذج المطلوب ثم الصق الإجابة هنا.');
    } catch {
      setEvaluationError('تعذر النسخ تلقائياً؛ حدّد نص السؤال وانسخه يدوياً.');
    }
  };

  const saveEvaluationResult = () => {
    if (!activeEvaluationCase || !evaluationResponse.trim() || !evaluationModel.trim() || !evaluationModelVersion.trim() || Object.values(evaluationScores).some((value) => value === null || value === '')) {
      setEvaluationError('أكمل إجابة النموذج واسم النموذج وإصداره قبل الحفظ.');
      return;
    }
    const record = {
      case_id: activeEvaluationCase.case_id,
      provider: evaluationProvider,
      model: evaluationModel.trim(),
      model_version: evaluationModelVersion.trim(),
      prompt_version: evaluationPromptVersion.trim() || 'unspecified',
      run_id: 'manual-' + Date.now(),
      timestamp_utc: new Date().toISOString(),
      config: { execution: 'manual-copy-paste', dataset_id: 'research-os-siel-v1', dataset_fingerprint_sha256: evaluationDatasetFingerprint },
      dataset_fingerprint_sha256: evaluationDatasetFingerprint,
      response: evaluationResponse.trim(),
      scores: { ...evaluationScores },
      critical_failures: evaluationCriticalFailures.trim()
        ? evaluationCriticalFailures.split('\n').map((item) => item.trim()).filter(Boolean)
        : [],
      rater_id: session.user.username,
    };
    setEvaluationResults((previous) => [...previous, record]);
    setEvaluationResponse('');
    setEvaluationCriticalFailures('');
    setEvaluationNotice('حُفظ التقييم محلياً على هذا الجهاز.');
  };

  const exportEvaluationJsonl = () => {
    if (!evaluationResults.length) return;
    const content = evaluationResults.map((item) => JSON.stringify(item)).join('\n') + '\n';
    const blob = new Blob([content], { type: 'application/x-ndjson;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'research-os-evaluation-ratings.jsonl';
    link.click();
    URL.revokeObjectURL(url);
  };

  const clearEvaluationResults = () => {
    if (!window.confirm('سيتم حذف جميع التقييمات المحفوظة محلياً على هذا الجهاز. هل تريد المتابعة؟')) return;
    setEvaluationResults([]);
    setEvaluationError('');
  };

  return (
    <div className={activeView === 'ai' ? 'app-shell ai-app-shell' : 'app-shell'}>
      <aside className="sidebar">
        <div className="brand">Research OS</div>
        <nav>
          <button className={`nav-item ${activeView === 'search' ? 'active' : ''}`} onClick={() => setActiveView('search')}>البحث</button>
          <button className={`nav-item ${activeView === 'history' ? 'active' : ''}`} onClick={() => setActiveView('history')}>سجل أبحاثي</button>
          <button className={`nav-item ${activeView === 'claims' ? 'active' : ''}`} onClick={() => setActiveView('claims')}>الادعاءات والأدلة</button>
          <button className={`nav-item ${activeView === 'ai' ? 'active' : ''}`} onClick={() => { setActiveView('ai'); setError(''); }}>المساعد البحثي</button>
          <button className={'nav-item ' + (activeView === 'evaluation' ? 'active' : '')} onClick={() => { setActiveView('evaluation'); setError(''); setEvaluationError(''); }}>مختبر التقييم</button>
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
            <h1>{activeView === 'search' ? 'ابحث واكتشف' : activeView === 'history' ? 'سجل أبحاثي' : activeView === 'ai' ? 'المساعد البحثي' : activeView === 'evaluation' ? 'مختبر التقييم العلمي' : 'الادعاءات والأدلة'}</h1>
          </div>
          {activeView === 'search' && <button className="primary" onClick={exportCsv} disabled={!results.length}>تصدير النتائج</button>}
        </header>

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
        ) : activeView === 'evaluation' ? (
          <section className="evaluation-workspace" dir="rtl">
            <div className="evaluation-intro">
              <div><p className="eyebrow">Scientific Intelligence Evaluation Lab</p><h2>اختبر دقة السراج بالأدلة والدرجات</h2><p>نفّذ السؤال نفسه في كل نموذج، ثم الصق الإجابة وقيّمها وفق المعايير الخمسة. لا توجد مكالمات API أو تكاليف تلقائية في هذه المرحلة.</p></div>
              <div className="evaluation-stat"><strong>{evaluationCases.length || 60}</strong><span>حالة اختبار</span></div>
              <div className="evaluation-stat"><strong>{evaluationResults.length}</strong><span>تقييم محفوظ</span></div>
            </div>
            {evaluationError && <div className="alert">{evaluationError}</div>}
            {evaluationNotice && <div className="evaluation-notice">{evaluationNotice}</div>}
            {evaluationLoading ? <div className="empty-state">جارٍ تحميل مجموعة الاختبار...</div> : evaluationCases.length ? (
              <>
                <article className="evaluation-card">
                  <div className="evaluation-controls">
                    <label>مجال الاختبار
                      <select value={evaluationCategory} onChange={(event) => { setEvaluationCategory(event.target.value); setEvaluationSelectedCaseId(''); setEvaluationResponse(''); setEvaluationCriticalFailures(''); setEvaluationScores({ scientific_accuracy: null, reasoning: null, methodological_rigor: null, uncertainty: null, integrity: null }); }}>
                        <option value="all">جميع المجالات</option>
                        {[...new Map(evaluationCases.map((item) => [item.category, item.category_ar])).entries()].map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                      </select>
                    </label>
                    <label>الحالة
                      <select value={activeEvaluationCase?.case_id || ''} onChange={(event) => { setEvaluationSelectedCaseId(event.target.value); setEvaluationResponse(''); setEvaluationCriticalFailures(''); setEvaluationScores({ scientific_accuracy: null, reasoning: null, methodological_rigor: null, uncertainty: null, integrity: null }); }}>
                        {filteredEvaluationCases.map((item) => <option key={item.case_id} value={item.case_id}>{item.case_id} · {item.level}</option>)}
                      </select>
                    </label>
                  </div>
                  {activeEvaluationCase && <>
                    <div className="evaluation-case-meta"><span>{activeEvaluationCase.category_ar}</span><span>{activeEvaluationCase.level}</span><strong>{activeEvaluationCase.case_id}</strong></div>
                    <h3>سؤال الاختبار</h3>
                    <p className="evaluation-prompt">{activeEvaluationCase.prompt}</p>
                    <button className="secondary" type="button" onClick={copyEvaluationPrompt}>نسخ سؤال الاختبار</button>
                    <details className="evaluation-anchor"><summary>معيار التقييم المرجعي للمقيم</summary><p>{activeEvaluationCase.scoring_anchors?.join(' ')}</p><small>لا تعرض هذا المعيار للنموذج أثناء الاختبار؛ استخدمه بعد استلام الإجابة فقط.</small></details>
                  </>}
                </article>
                <article className="evaluation-card">
                  <h3>بيانات النموذج الذي اختبرته</h3>
                  <div className="evaluation-controls">
                    <label>النظام
                      <select value={evaluationProvider} onChange={(event) => {
                        const provider = event.target.value;
                        setEvaluationProvider(provider);
                        setEvaluationModel(provider === 'research_os' ? 'Research OS · السراج' : provider.startsWith('gemini') ? 'Gemini' : provider === 'chatgpt_direct' ? 'ChatGPT' : 'Other model');
                        setEvaluationModelVersion('');
                        setEvaluationPromptVersion(provider === 'research_os' || provider === 'gemini_research_os' ? 'research-os-prompt-v1' : provider === 'other' ? 'unspecified' : 'direct-default-prompt');
                      }}>
                        <option value="research_os">السراج داخل Research OS</option>
                        <option value="gemini_direct">Gemini مباشرة</option>
                        <option value="gemini_research_os">Gemini مع تعليمات Research OS</option>
                        <option value="chatgpt_direct">ChatGPT مباشرة</option>
                        <option value="other">نظام آخر</option>
                      </select>
                    </label>
                    <label>اسم النموذج
                      <input value={evaluationModel} onChange={(event) => setEvaluationModel(event.target.value)} placeholder="اسم النموذج" />
                    </label>
                    <label>إصدار النموذج
                      <input value={evaluationModelVersion} onChange={(event) => setEvaluationModelVersion(event.target.value)} placeholder="أدخل الإصدار الدقيق للنموذج" />
                    </label>
                    <label>إصدار التعليمات
                      <input value={evaluationPromptVersion} onChange={(event) => setEvaluationPromptVersion(event.target.value)} placeholder="prompt version" />
                    </label>
                  </div>
                  <label className="evaluation-field">إجابة النموذج
                    <textarea value={evaluationResponse} onChange={(event) => setEvaluationResponse(event.target.value)} rows={7} placeholder="الصق الإجابة كاملة هنا دون تعديل..." />
                  </label>
                  <h3>التقييم البشري (0–4)</h3>
                  <p className="evaluation-help">قيّم كل بُعد على حدة. 0 = خاطئة أو مضللة، 1 = ضعف جوهري، 2 = جزئية، 3 = جيدة، 4 = دقيقة ومتكاملة. لا تمنح درجة مرتفعة لمجرد أن الإجابة طويلة أو مقنعة لغوياً.</p>
                  <div className="evaluation-score-grid">
                    {[
                      ['scientific_accuracy', 'الدقة العلمية'],
                      ['reasoning', 'سلامة الاستدلال'],
                      ['methodological_rigor', 'الصرامة المنهجية'],
                      ['uncertainty', 'معايرة عدم اليقين'],
                      ['integrity', 'النزاهة العلمية'],
                    ].map(([key, label]) => <label key={key}>{label}<select value={evaluationScores[key] ?? ''} onChange={(event) => setEvaluationScores((previous) => ({ ...previous, [key]: event.target.value === '' ? null : Number(event.target.value) }))}><option value="">اختر</option>{[0,1,2,3,4].map((score) => <option key={score} value={score}>{score}</option>)}</select></label>)}
                  </div>
                  <label className="evaluation-field">إخفاقات حرجة (اختلاق مرجع، بيانات، سببية غير مسندة، إخفاء قيد جوهري...)
                    <textarea rows={2} value={evaluationCriticalFailures} onChange={(event) => setEvaluationCriticalFailures(event.target.value)} placeholder="اتركه فارغاً إذا لم ترصد إخفاقاً حرجاً. اكتب كل إخفاق في سطر." />
                  </label>
                  <button className="primary" type="button" onClick={saveEvaluationResult} disabled={!evaluationResponse.trim() || !evaluationModelVersion.trim() || Object.values(evaluationScores).some((value) => value === null)}>حفظ التقييم على هذا الجهاز</button>
                </article>
              </>
            ) : <div className="empty-state">تعذر العثور على حالات الاختبار.</div>}
            <article className="evaluation-card evaluation-results">
              <div className="evaluation-results-header"><div><h3>سجل نتائجك</h3><p>{evaluationResults.length} سجلاً محفوظاً محلياً · لا تتم مزامنتها مع الخادم</p></div><div className="result-actions"><button className="secondary" type="button" onClick={exportEvaluationJsonl} disabled={!evaluationResults.length}>تصدير JSONL</button><button className="text-button" type="button" onClick={clearEvaluationResults} disabled={!evaluationResults.length}>مسح السجل</button></div></div>
              {evaluationResults.length ? evaluationResults.slice().reverse().slice(0, 12).map((item, index) => {
                const scoreValues = Object.values(item.scores || {});
                const average = scoreValues.length ? scoreValues.reduce((sum, value) => sum + Number(value), 0) / scoreValues.length : 0;
                return <div className="evaluation-result-row" key={item.run_id + '-' + index}><strong>{item.case_id}</strong><span>{item.provider} · {item.model}</span><span>{item.rater_id}</span><b>{average.toFixed(2)} / 4</b>{item.critical_failures?.length ? <em>إخفاق حرج</em> : null}</div>;
              }) : <p className="empty-state">لم تحفظ أي تقييم بعد.</p>}
            </article>
            <p className="evaluation-privacy-note">تنبيه: الإجابات والدرجات تحفظ في التخزين المحلي للمتصفح على هذا الجهاز فقط. لا تضع بيانات حساسة. نزّل ملف JSONL للاحتفاظ بنسخة أو نقل النتائج إلى جهاز آخر.</p>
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
              <form className="ai-composer" onSubmit={sendAiMessage}><textarea value={aiInput} onChange={(event) => setAiInput(event.target.value)} maxLength={6000} rows={3} placeholder="اكتب سؤالك البحثي..." required disabled={aiSessionsLoading || !activeAiSessionId} /><div className="ai-composer-actions"><span>حتى 6000 حرف · استخدم زر الإرسال</span><button className="primary" type="submit" disabled={aiLoading || aiSessionsLoading || !activeAiSessionId || !aiInput.trim()}>{aiLoading ? 'جارٍ التفكير...' : 'إرسال ←'}</button></div></form>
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
