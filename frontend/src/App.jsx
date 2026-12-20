import { useEffect, useState } from 'react';

const API_ROOT = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');

function readSession() {
  try {
    return JSON.parse(localStorage.getItem('research-os-session'));
  } catch {
    return null;
  }
}

export default function App() {
  const [session, setSession] = useState(readSession);
  const [authMode, setAuthMode] = useState(() => new URLالبحثParams(window.location.search).has('reset_token') ? 'reset' : 'login');
  const [resetToken, setResetToken] = useState(() => new URLالبحثParams(window.location.search).get('reset_token') || '');
  const [resetالبريد الإلكتروني, setResetالبريد الإلكتروني] = useState('');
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
  const [error, setError] = useState('');

  const loadHistory = async (token = session?.token) => {
    if (!token) return;
    const response = await fetch(`${API_ROOT}/search-history`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (response.ok) setHistory(await response.json());
  };

  useEffect(() => {
    if (session?.token) loadHistory();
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
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Authentication failed');
      const nextSession = { token: data.token, user: data.user };
      localStorage.setItem('research-os-session', JSON.stringify(nextSession));
      setSession(nextSession);
      setAuthForm({ username: '', email: '', password: '' });
    } catch (err) {
      setError(err.message || 'Authentication failed');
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
        body: JSON.stringify({ email: resetالبريد الإلكتروني }),
      });
      const data = await response.json();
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
      const data = await response.json();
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
      const data = await response.json();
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
      setError('Create a claim before adding evidence.');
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
      const evidence = await evidenceResponse.json();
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

  const fetchResults = async () => {
    if (!query.trim()) return;
    setLoading(true);
    setError('');
    try {
      const headers = session?.token ? { Authorization: `Bearer ${session.token}` } : {};
      const response = await fetch(`${API_ROOT}/search?q=${encodeURIComponent(query)}`, { headers });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Failed to fetch results');
      setResults(data.results || []);
      if (session?.token) await loadHistory();
    } catch (err) {
      setError(err.message || 'Unexpected error');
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
              <input required type="email" value={resetالبريد الإلكتروني} onChange={(e) => setResetالبريد الإلكتروني(e.target.value)} placeholder="البريد الإلكتروني" />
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
          {authMode === 'login' && <button type="button" className="text-button" style={{ display: 'block', width: '100%', margin: '12px 0', padding: '12px 14px', border: '1px solid #60a5fa', borderRadius: '10px', background: 'rgba(37, 99, 235, 0.18)', color: '#bfdbfe', fontWeight: 700, textAlign: 'center', cursor: 'pointer' }} onClick={() => { setAuthMode('forgot'); setError(''); }}>نسيت كلمة المرور؟ · نسيت كلمة المرور؟</button>}
          <button className="text-button" onClick={() => { setAuthMode(authMode === 'login' ? 'register' : 'login'); setError(''); }}>
            {authMode === 'login' ? 'Need an account? إنشاء حساب' : authMode === 'register' ? 'Already have an account? تسجيل الدخول' : 'Back to login'}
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
            <h1>{activeView === 'search' ? 'البحث and discover' : activeView === 'history' ? 'سجل أبحاثي' : 'الادعاءات والأدلة'}</h1>
          </div>
          {activeView === 'search' && <button className="primary" onClick={exportCsv} disabled={!results.length}>تصدير النتائج</button>}
        </header>

        {activeView === 'search' ? (
          <>
            <section className="search-panel">
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="البحث for a topic..." />
              <button onClick={fetchResults} disabled={loading}>{loading ? 'البحثing...' : 'البحث'}</button>
            </section>

            {error && <div className="alert">{error}</div>}

            <section className="results">
              {results.length ? results.map((item, index) => (
                <article key={`${item.source_id || item.doi || item.title}-${index}`} className="result-item">
                  <div className="badge">{item.source}</div>
                  <h3>{item.title}</h3>
                  {item.authors?.length > 0 && <p>{item.authors.join(', ')}</p>}
                  {item.year != null && <p>{item.year}</p>}
                  {item.abstract && <p>{item.abstract}</p>}
                  {item.citation_count != null && <p>{item.citation_count} citations</p>}
                  {item.doi && <p>DOI: {item.doi}</p>}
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
                  <p>{count} results saved</p>
                  <button className="text-button" onClick={() => { setQuery(entry.query); setActiveView('search'); }}>البحث again</button>
                </article>
              );
            }) : <div className="empty-state">لا توجد عمليات بحث محفوظة بعد. نفّذ بحثاً لبناء سجلك.</div>}
          </section>
        ) : (
          <section className="evidence-workspace">
            {claimForm && (
              <form className="evidence-form" onSubmit={createClaim}>
                <h2>Create a claim</h2>
                <p className="form-context">استناداً إلى: {claimForm.source.title}</p>
                <textarea required value={claimForm.claim_text} onChange={(e) => setClaimForm({ ...claimForm, claim_text: e.target.value })} placeholder="اكتب الادعاء البحثي..." />
                <button className="primary" type="submit" disabled={evidenceLoading}>{evidenceLoading ? 'Saving...' : 'إنشاء ادعاء'}</button>
              </form>
            )}

            {evidenceForm && (
              <form className="evidence-form" onSubmit={createEvidence}>
                <h2>إضافة دليل</h2>
                <p className="form-context">Source: {evidenceForm.source.title}</p>
                <label>
                  Evidence type
                  <select value={evidenceForm.evidence_type} onChange={(e) => setEvidenceForm({ ...evidenceForm, evidence_type: e.target.value })}>
                    <option value="abstract">Abstract</option>
                    <option value="full_text">Full text</option>
                  </select>
                </label>
                <label>
                  Relation to claim
                  <select value={evidenceForm.relation} onChange={(e) => setEvidenceForm({ ...evidenceForm, relation: e.target.value })}>
                    <option value="supporting">Supporting</option>
                    <option value="contradicting">Contradicting</option>
                    <option value="uncertain">Uncertain</option>
                  </select>
                </label>
                <label>
                  النص المقتبس أو الملخص بدقة
                  <textarea required value={evidenceForm.excerpt} onChange={(e) => setEvidenceForm({ ...evidenceForm, excerpt: e.target.value })} placeholder="Paste the text that actually supports this evidence..." />
                </label>
                <label>
                  Confidence (optional, 0 to 1)
                  <input type="number" min="0" max="1" step="0.01" value={evidenceForm.confidence} onChange={(e) => setEvidenceForm({ ...evidenceForm, confidence: e.target.value })} />
                </label>
                <button className="primary" type="submit" disabled={evidenceLoading}>{evidenceLoading ? 'Saving...' : 'حفظ الدليل وربطه'}</button>
              </form>
            )}

            {currentClaim ? (
              <article className="claim-panel">
                <div className="badge">Claim · {currentClaim.status}</div>
                <h2>{currentClaim.claim_text}</h2>
                {currentClaim.evidence?.length ? currentClaim.evidence.map((item) => (
                  <div className="evidence-item" key={item.id}>
                    <div className="evidence-meta">
                      <strong>{item.evidence_type === 'abstract' ? 'Abstract evidence' : 'Full-text evidence'}</strong>
                      <span>{item.relation}</span>
                    </div>
                    <p>{item.excerpt}</p>
                    <small>{item.source_title}{item.year ? ` · ${item.year}` : ''}{item.confidence != null ? ` · confidence ${item.confidence}` : ''}</small>
                  </div>
                )) : <p className="empty-state">No evidence linked yet. Create evidence from a search result.</p>}
              </article>
            ) : <div className="empty-state">أنشئ ادعاءً من إحدى نتائج البحث لبدء تتبع الأدلة.</div>}
          </section>
        )}
      </main>
    </div>
  );
}
