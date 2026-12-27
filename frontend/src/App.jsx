import { useEffect, useState } from 'react';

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
  const [aiInput, setAiInput] = useState('');
  const [aiLoading, setAiLoading] = useState(false);
  const [error, setError] = useState('');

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
  };

  const loadAiSessions = async (token = session?.token) => {
    if (!token) return;
    setAiSessionsLoading(true);
    try {
      const response = await fetch(`${API_ROOT}/ai/sessions`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await readApiResponse(response);
      if (!response.ok) throw new Error(data.detail || 'تعذر تحميل سجل المحادثات');
      setAiSessions(data);
      if (data.length) {
        await openAiSession(data[0].id, token);
      } else {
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
      setAiSessions((previous) => [data, ...previous]);
      setActiveAiSessionId(data.id);
      setAiMessages([]);
      setAiInput('');
    } catch (err) {
      setError(err.message || 'تعذر إنشاء محادثة جديدة');
    }
  };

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

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand">Research OS</div>
        <nav>
          <button className={`nav-item ${activeView === 'search' ? 'active' : ''}`} onClick={() => setActiveView('search')}>البحث</button>
          <button className={`nav-item ${activeView === 'history' ? 'active' : ''}`} onClick={() => setActiveView('history')}>سجل أبحاثي</button>
          <button className={`nav-item ${activeView === 'claims' ? 'active' : ''}`} onClick={() => setActiveView('claims')}>الادعاءات والأدلة</button>
          <button className={`nav-item ${activeView === 'ai' ? 'active' : ''}`} onClick={() => { setActiveView('ai'); setError(''); }}>المساعد البحثي</button>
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
            <h1>{activeView === 'search' ? 'ابحث واكتشف' : activeView === 'history' ? 'سجل أبحاثي' : activeView === 'ai' ? 'المساعد البحثي' : 'الادعاءات والأدلة'}</h1>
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
        ) : activeView === 'ai' ? (
          <section className="ai-workspace">
            <div className="ai-notice">المساعد يعتمد على Gemini. لا ترسل كلمات مرور أو بيانات شخصية أو مواد بحثية سرية؛ قد تستخدم Google المدخلات والمخرجات وفق شروط الخدمة.</div>
            <div className="ai-session-bar">
              <div className="ai-session-list">
                {aiSessions.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={item.id === activeAiSessionId ? 'ai-session active' : 'ai-session'}
                    onClick={() => openAiSession(item.id)}
                    disabled={aiLoading || item.id === activeAiSessionId}
                  >{item.title}</button>
                ))}
              </div>
              <button className="secondary" type="button" onClick={createAiSession} disabled={aiLoading || aiSessionsLoading}>محادثة جديدة</button>
            </div>
            <div className="ai-transcript" aria-live="polite">
              {aiMessages.length ? aiMessages.map((message, index) => (
                <article key={index} className={`ai-message ${message.role}`}>
                  <strong>{message.role === 'user' ? 'أنت' : 'المساعد البحثي'}</strong>
                  <p>{message.content}</p>
                </article>
              )) : <div className="empty-state">ابدأ بسؤال بحثي: حلّل فرضية، ناقش منهجية، أو اختبر تفسيراً علمياً.</div>}
              {aiLoading && <div className="ai-thinking">يُعدّ الإجابة...</div>}
            </div>
            <form className="ai-composer" onSubmit={sendAiMessage}>
              <textarea value={aiInput} onChange={(event) => setAiInput(event.target.value)} maxLength={6000} rows={3} placeholder="اكتب سؤالك البحثي هنا..." required />
              <div className="ai-composer-actions">
                <button className="secondary" type="button" onClick={() => { setAiMessages([]); setError(''); }} disabled={aiLoading || !aiMessages.length}>محادثة جديدة</button>
                <button className="primary" type="submit" disabled={aiLoading || !aiInput.trim()}>{aiLoading ? 'جارٍ الإرسال...' : 'إرسال'}</button>
              </div>
            </form>
            {error && <div className="alert">{error}</div>}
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
