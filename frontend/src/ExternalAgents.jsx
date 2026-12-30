import { useEffect, useState } from 'react';

const API_ROOT = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');
const NETWORK_ROOT = `${API_ROOT}/agent-network/v1`;
const CAPABILITIES = [
  ['research.literature_review', 'مراجعة الأدبيات'],
  ['research.methodology_review', 'مراجعة المنهجية'],
  ['research.evidence_audit', 'تدقيق الأدلة'],
];
const TASK_TYPES = [
  ['general_research', 'مراجعة بحثية عامة', 'research.literature_review'],
  ['research_design', 'مراجعة تصميم البحث', 'research.methodology_review'],
  ['evidence_assessment', 'تقييم الأدلة', 'research.evidence_audit'],
];

async function apiRequest(path, token, options = {}) {
  const response = await fetch(`${NETWORK_ROOT}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...options.headers,
    },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `فشل الطلب (HTTP ${response.status})`);
  return data;
}

export default function ExternalAgents({ token }) {
  const [agents, setAgents] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [oneTimeToken, setOneTimeToken] = useState('');
  const [form, setForm] = useState({
    display_name: '',
    provider_name: '',
    provider_kind: 'local_open_source',
    model_name: '',
    agent_version: '1.0.0',
    capabilities: ['research.methodology_review', 'research.evidence_audit'],
  });
  const [taskForms, setTaskForms] = useState({});
  const [tasks, setTasks] = useState([]);

  const loadAgents = async () => {
    setLoading(true);
    setError('');
    try {
      const data = await apiRequest('/agents', token);
      setAgents(data.agents || []);
    } catch (err) {
      setError(err.message || 'تعذر تحميل الوكلاء الخارجيين');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { loadAgents(); }, [token]);

  const toggleCapability = (capability) => {
    setForm((current) => ({
      ...current,
      capabilities: current.capabilities.includes(capability)
        ? current.capabilities.filter((item) => item !== capability)
        : [...current.capabilities, capability],
    }));
  };

  const createAgent = async (event) => {
    event.preventDefault();
    setSaving(true);
    setError('');
    setNotice('');
    setOneTimeToken('');
    try {
      const data = await apiRequest('/agents', token, {
        method: 'POST',
        body: JSON.stringify({
          ...form,
          provider_kind: form.provider_kind,
          model_name: form.model_name || null,
        }),
      });
      setAgents((current) => [data.agent, ...current.filter((item) => item.id !== data.agent.id)]);
      setOneTimeToken(data.token);
      setNotice('أُنشئت هوية الوكيل. انسخ رمز الدخول الآن؛ لن يعرضه النظام مرة أخرى.');
      setForm((current) => ({ ...current, display_name: '' }));
    } catch (err) {
      setError(err.message || 'تعذر إنشاء هوية الوكيل');
    } finally {
      setSaving(false);
    }
  };

  const changeStatus = async (agent, action) => {
    if (action === 'revoke' && !window.confirm('سيُبطل هذا الإجراء هوية الوكيل نهائياً. هل تريد المتابعة؟')) return;
    setError('');
    try {
      const updated = await apiRequest(`/agents/${agent.id}/${action}`, token, { method: 'POST' });
      setAgents((current) => current.map((item) => item.id === agent.id ? { ...item, ...updated } : item));
      setNotice(action === 'revoke' ? 'أُبطل اعتماد الوكيل.' : 'حُدثت حالة الوكيل.');
    } catch (err) {
      setError(err.message || 'تعذر تحديث حالة الوكيل');
    }
  };

  const rotateToken = async (agent) => {
    if (!window.confirm('سيُبطل الرمز الحالي فوراً. هل تريد تدويره؟')) return;
    setError('');
    setOneTimeToken('');
    try {
      const data = await apiRequest(`/agents/${agent.id}/rotate-token`, token, { method: 'POST' });
      setAgents((current) => current.map((item) => item.id === agent.id ? data.agent : item));
      setOneTimeToken(data.token);
      setNotice('دُوّر الرمز. انسخ الرمز الجديد الآن؛ لن يعرض مرة أخرى.');
    } catch (err) {
      setError(err.message || 'تعذر تدوير الرمز');
    }
  };

  const createTask = async (agent) => {
    const permittedTasks = TASK_TYPES.filter(([, , capability]) => (agent.capabilities || []).includes(capability));
    const draft = taskForms[agent.id] || { task_type: permittedTasks[0]?.[0] || '', objective: '' };
    if (!draft.objective.trim()) return;
    setError('');
    try {
      const data = await apiRequest(`/agents/${agent.id}/tasks`, token, {
        method: 'POST',
        body: JSON.stringify({
          task_type: draft.task_type,
          objective: draft.objective.trim(),
          context: { requested_by: 'Research OS owner', output_format: 'structured_review' },
        }),
      });
      setTasks((current) => [data, ...current]);
      setTaskForms((current) => ({ ...current, [agent.id]: { ...draft, objective: '' } }));
      setNotice(`أُسندت المهمة ${data.id} إلى الوكيل. ينتظر النظام سحب الوكيل لها من بيئته.`);
    } catch (err) {
      setError(err.message || 'تعذر إسناد المهمة');
    }
  };

  return (
    <section className="results" dir="rtl">
      <article className="result-item">
        <h2>بوابة الوكلاء الخارجيين</h2>
        <p>أنشئ هوية مستقلة لوكيل خارجي، امنحه أقل صلاحيات لازمة، ثم أسند إليه مهمة بحثية. لا ينفذ Research OS الوكيل نيابةً عنه؛ يجب أن يتصل الوكيل من بيئته عبر بروتوكول السحب.</p>
        <p><strong>تنبيه أمني:</strong> رمز الدخول سرّ كامل الصلاحية ضمن نطاق الوكيل. لا تشاركه إلا مع الوكيل المقصود، ولا تضعه في مستودع أو رسالة عامة.</p>
        {error && <div className="alert" role="alert">{error}</div>}
        {notice && <p role="status">{notice}</p>}
        {oneTimeToken && <div className="evidence-form">
          <strong>رمز الدخول — يظهر مرة واحدة</strong>
          <code style={{ display: 'block', overflowWrap: 'anywhere', margin: '12px 0' }}>{oneTimeToken}</code>
          <button type="button" className="primary" onClick={() => navigator.clipboard.writeText(oneTimeToken).then(() => setNotice('نُسخ الرمز إلى الحافظة.'))}>نسخ الرمز</button>
          <button type="button" className="secondary" onClick={() => setOneTimeToken('')}>إخفاء الرمز</button>
        </div>}
      </article>

      <form className="evidence-form" onSubmit={createAgent}>
        <h3>تسجيل وكيل خارجي</h3>
        <label>اسم الوكيل<input required minLength={2} maxLength={100} value={form.display_name} onChange={(event) => setForm({ ...form, display_name: event.target.value })} /></label>
        <label>نوع المزوّد<select value={form.provider_kind} onChange={(event) => setForm({ ...form, provider_kind: event.target.value })}><option value="local_open_source">محلي / مفتوح المصدر</option><option value="hosted">مستضاف خارجياً (يتطلب تفعيلاً إدارياً)</option></select></label>
        <label>اسم المزوّد<input required minLength={2} maxLength={100} value={form.provider_name} onChange={(event) => setForm({ ...form, provider_name: event.target.value })} placeholder="Gemini / OpenAI / Ollama" /></label>
        <label>النموذج<input maxLength={120} value={form.model_name} onChange={(event) => setForm({ ...form, model_name: event.target.value })} placeholder="اسم النموذج وإصداره" /></label>
        <label>إصدار الوكيل<input required maxLength={40} value={form.agent_version} onChange={(event) => setForm({ ...form, agent_version: event.target.value })} /></label>
        <fieldset><legend>الصلاحيات البحثية</legend>
          {CAPABILITIES.map(([value, label]) => <label key={value}><input type="checkbox" checked={form.capabilities.includes(value)} onChange={() => toggleCapability(value)} /> {label}</label>)}
        </fieldset>
        <button className="primary" type="submit" disabled={saving || !form.capabilities.length}>{saving ? 'جارٍ التسجيل...' : 'إنشاء هوية الوكيل'}</button>
      </form>

      <div className="result-item">
        <div className="result-actions"><h3>الوكلاء المسجلون</h3><button type="button" className="secondary" onClick={loadAgents}>تحديث</button></div>
        {loading ? <p>جارٍ التحميل...</p> : agents.length ? agents.map((agent) => {
          const permittedTasks = TASK_TYPES.filter(([, , capability]) => (agent.capabilities || []).includes(capability));
          const draft = taskForms[agent.id] || { task_type: permittedTasks[0]?.[0] || '', objective: '' };
          return <article className="result-item" key={agent.id}>
            <h4>{agent.display_name}</h4>
            <p>{agent.provider_name} · {agent.model_name || 'نموذج غير محدد'} · {agent.agent_version}</p>
            <p>الحالة: <strong>{agent.status}</strong> · الصلاحيات: {(agent.capabilities || []).join('، ')}</p>
            <div className="result-actions">
              {agent.status === 'active' ? <button type="button" className="secondary" onClick={() => changeStatus(agent, 'suspend')}>تعليق</button> : agent.status === 'suspended' ? <button type="button" className="secondary" onClick={() => changeStatus(agent, 'activate')}>تفعيل</button> : null}
              {agent.status !== 'revoked' && <><button type="button" className="secondary" onClick={() => rotateToken(agent)}>تدوير الرمز</button><button type="button" className="text-button" onClick={() => changeStatus(agent, 'revoke')}>إبطال نهائي</button></>}
            </div>
            {agent.status === 'active' && permittedTasks.length > 0 && <div className="evidence-form">
              <h4>إسناد مهمة بحثية</h4>
              <label>نوع المهمة<select value={draft.task_type} onChange={(event) => setTaskForms((current) => ({ ...current, [agent.id]: { ...draft, task_type: event.target.value } }))}>{permittedTasks.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
              <label>المطلوب<textarea rows={3} maxLength={4000} value={draft.objective} onChange={(event) => setTaskForms((current) => ({ ...current, [agent.id]: { ...draft, objective: event.target.value } }))} placeholder="اكتب المهمة بوضوح، ولا تضع أسراراً أو بيانات حساسة." /></label>
              <button type="button" className="primary" disabled={!draft.objective.trim()} onClick={() => createTask(agent)}>إسناد المهمة</button>
            </div>}
          </article>;
        }) : <p>لا توجد هويات خارجية مسجلة.</p>}
      </div>

      {tasks.length > 0 && <div className="result-item"><h3>المهام المسندة في هذه الجلسة</h3>{tasks.map((task) => <p key={task.id}>{task.id} · {task.status || 'queued'} · {task.task_type}</p>)}</div>}
    </section>
  );
}
