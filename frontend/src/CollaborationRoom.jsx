import { useCallback, useEffect, useRef, useState } from 'react';

const API_ROOT = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');

async function apiRequest(path, token, options = {}) {
  const response = await fetch(`${API_ROOT}${path}`, {
    ...options,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...(options.headers || {}),
    },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `تعذر تنفيذ الطلب (HTTP ${response.status})`);
  return data;
}

const STATUS_LABELS = {
  queued: 'في قائمة الانتظار',
  running: 'قيد التنفيذ',
  awaiting_review: 'بانتظار المراجعة',
  succeeded: 'اكتملت',
  failed: 'فشلت',
  cancelled: 'أُلغيت',
  expired: 'انتهت صلاحيتها',
  rejected: 'مرفوضة',
};

function makeIdempotencyKey() {
  return globalThis.crypto?.randomUUID?.() || `handoff-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

export default function CollaborationRoom({ token }) {
  const [tasks, setTasks] = useState([]);
  const [selectedTaskId, setSelectedTaskId] = useState('');
  const [room, setRoom] = useState(null);
  const [message, setMessage] = useState('');
  const [newObjective, setNewObjective] = useState('');
  const [followupObjective, setFollowupObjective] = useState('');
  const [taskType, setTaskType] = useState('general_research');
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [handoffing, setHandoffing] = useState(false);
  const [decisionDrafts, setDecisionDrafts] = useState({});
  const [decisionSaving, setDecisionSaving] = useState({});
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const handoffRequestRef = useRef(null);
  const userSelectedTaskRef = useRef(false);
  const roomRequestRef = useRef(0);

  const loadTasks = useCallback(async (preferredId = selectedTaskId) => {
    if (!token) return;
    const rows = await apiRequest('/agent-tasks?limit=50', token);
    setTasks(rows);
    const nextId = rows.some((item) => item.id === preferredId)
      ? preferredId
      : (rows[0]?.id || '');
    setSelectedTaskId(nextId);
    return nextId;
  }, [token, selectedTaskId]);

  const loadRoom = useCallback(async (taskId = selectedTaskId) => {
    if (!token || !taskId) { setRoom(null); return; }
    const requestId = ++roomRequestRef.current;
    setLoading(true);
    setError('');
    try {
      const data = await apiRequest(`/agent-tasks/${encodeURIComponent(taskId)}/collaboration`, token);
      // Ignore stale responses so a slower request cannot replace the room
      // selected most recently by the researcher.
      if (requestId === roomRequestRef.current && taskId === selectedTaskId) {
        setRoom(data);
      }
    } catch (err) {
      if (requestId === roomRequestRef.current) {
        setError(err.message || 'تعذر تحميل غرفة التعاون');
      }
    } finally {
      if (requestId === roomRequestRef.current) setLoading(false);
    }
  }, [token, selectedTaskId]);

  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const rows = await apiRequest('/agent-tasks?limit=50', token);
        if (!active) return;
        setTasks(rows);
        const first = rows[0]?.id || '';
        // Do not override a task selected while the initial task list is loading.
        if (!userSelectedTaskRef.current) {
          setSelectedTaskId(first);
          if (first) {
            const data = await apiRequest(`/agent-tasks/${encodeURIComponent(first)}/collaboration`, token);
            if (active && !userSelectedTaskRef.current) setRoom(data);
          }
        }
      } catch (err) {
        if (active) setError(err.message || 'تعذر تحميل مهام التعاون');
      }
    })();
    return () => { active = false; };
  }, [token]);

  useEffect(() => {
    if (selectedTaskId) loadRoom(selectedTaskId);
    else {
      roomRequestRef.current += 1;
      setRoom(null);
    }
    return () => { roomRequestRef.current += 1; };
  }, [selectedTaskId, loadRoom]);

  const createTask = async (event) => {
    event.preventDefault();
    if (!newObjective.trim() || sending) return;
    setSending(true); setError('');
    try {
      const task = await apiRequest('/agent-tasks', token, {
        method: 'POST',
        body: JSON.stringify({
          agent_id: 'research_orchestrator',
          task_type: taskType,
          objective: newObjective.trim(),
          context: { created_from: 'collaboration_room' },
          idempotency_key: makeIdempotencyKey(),
        }),
      });
      setNewObjective('');
      await loadTasks(task.id);
      setSelectedTaskId(task.id);
    } catch (err) {
      setError(err.message || 'تعذر إنشاء جلسة التعاون');
    } finally { setSending(false); }
  };

  const sendMessage = async (event) => {
    event.preventDefault();
    const content = message.trim();
    if (!content || !selectedTaskId || sending) return;
    setSending(true); setError('');
    try {
      await apiRequest(`/agent-tasks/${encodeURIComponent(selectedTaskId)}/messages`, token, {
        method: 'POST', body: JSON.stringify({ content }),
      });
      setMessage('');
      await loadRoom(selectedTaskId);
    } catch (err) {
      setError(err.message || 'تعذر حفظ الرسالة');
    } finally { setSending(false); }
  };

  const submitHumanDecision = async (event, reviewRunId) => {
    event.preventDefault();
    const draft = decisionDrafts[reviewRunId] || {};
    const rationale = (draft.rationale || '').trim();
    if (rationale.length < 20 || rationale.length > 4000) {
      setError('يجب أن يتراوح تبرير القرار بين 20 و4000 حرف.');
      return;
    }
    setDecisionSaving((previous) => ({ ...previous, [reviewRunId]: true }));
    setError('');
    try {
      await apiRequest(
        `/agent-tasks/${encodeURIComponent(selectedTaskId)}/reviews/${encodeURIComponent(reviewRunId)}/decision`,
        token,
        {
          method: 'POST',
          body: JSON.stringify({
            decision: draft.decision || 'request_revision',
            rationale,
          }),
        },
      );
      setDecisionDrafts((previous) => ({ ...previous, [reviewRunId]: { ...previous[reviewRunId], rationale: '' } }));
      await loadRoom(selectedTaskId);
    } catch (err) {
      setError(err.message || 'تعذر حفظ قرار الباحث');
    } finally {
      setDecisionSaving((previous) => ({ ...previous, [reviewRunId]: false }));
    }
  };

  const requestHandoff = async (event) => {
    event.preventDefault();
    const objective = followupObjective.trim();
    if (!objective || !selectedTaskId || handoffing) return;
    setHandoffing(true); setError(''); setNotice('');
    try {
      // Reuse the same key when the same request is retried after a timeout.
      // A changed objective receives a fresh key and is treated as a new handoff.
      const storageKey = `research-os-handoff:${selectedTaskId}`;
      let savedRequest = handoffRequestRef.current;
      if (!savedRequest || savedRequest.taskId !== selectedTaskId || savedRequest.objective !== objective) {
        try {
          const stored = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
          savedRequest = stored?.objective === objective && typeof stored.key === 'string'
            ? { taskId: selectedTaskId, objective, key: stored.key }
            : null;
        } catch {
          savedRequest = null;
        }
      }
      if (!savedRequest) {
        savedRequest = { taskId: selectedTaskId, objective, key: makeIdempotencyKey() };
      }
      handoffRequestRef.current = savedRequest;
      try {
        sessionStorage.setItem(storageKey, JSON.stringify({
          objective: savedRequest.objective,
          key: savedRequest.key,
        }));
      } catch {
        // Backend idempotency still protects retries within the current component lifetime.
      }
      const result = await apiRequest(`/agent-tasks/${encodeURIComponent(selectedTaskId)}/handoff`, token, {
        method: 'POST',
        body: JSON.stringify({ objective, idempotency_key: savedRequest.key }),
      });
      handoffRequestRef.current = null;
      try { sessionStorage.removeItem(storageKey); } catch { /* Storage may be unavailable. */ }
      setFollowupObjective('');
      await loadTasks(result.task.id);
      setSelectedTaskId(result.task.id);
      setNotice('تم إنشاء مهمة متابعة في قائمة الانتظار. لم يُثبت تنفيذ العامل لها بعد.');
    } catch (err) {
      setError(err.message || 'تعذر تسليم المهمة');
    } finally { setHandoffing(false); }
  };

  const feed = room?.feed || [];
  return (
    <section className="collaboration-room" dir="rtl">
      <div className="collab-intro">
        <div>
          <span className="badge">سجل تعاون قابل للتدقيق</span>
          <h2>غرفة التعاون البحثي</h2>
          <p>مساحة موحدة لرسائل الباحث ومراجعات الوكلاء وتسليم مهام المتابعة. لا تُعرض أي إجابة آلية ما لم تُسجّل فعلياً.</p>
        </div>
        <button type="button" className="secondary" onClick={() => loadRoom()} disabled={loading || !selectedTaskId}>تحديث السجل</button>
      </div>

      <div className="collab-layout">
        <aside className="collab-task-panel">
          <h3>جلسات ومهام البحث</h3>
          <form onSubmit={createTask} className="collab-new-task">
            <label>نوع المهمة
              <select value={taskType} onChange={(event) => setTaskType(event.target.value)}>
                <option value="general_research">بحث عام</option>
                <option value="research_design">تصميم بحث</option>
                <option value="evidence_assessment">تقييم الأدلة</option>
              </select>
            </label>
            <textarea rows={3} maxLength={4000} required value={newObjective} onChange={(event) => setNewObjective(event.target.value)} placeholder="اكتب سؤال البحث أو المهمة الأولى..." />
            <button className="primary" type="submit" disabled={sending || !newObjective.trim()}>{sending ? 'جارٍ الإنشاء...' : 'بدء جلسة بحث'}</button>
          </form>
          <div className="collab-task-list">
            {tasks.map((task) => (
              <button type="button" key={task.id} className={task.id === selectedTaskId ? 'collab-task active' : 'collab-task'} onClick={() => { userSelectedTaskRef.current = true; setSelectedTaskId(task.id); }}>
                <strong>{task.objective}</strong>
                <span>{STATUS_LABELS[task.status] || task.status}</span>
                <small>{task.task_type} · {(task.created_at || '').slice(0, 16)}</small>
              </button>
            ))}
            {!tasks.length && <p className="collab-muted">لا توجد مهام بعد. ابدأ جلسة بحث جديدة.</p>}
          </div>
        </aside>

        <div className="collab-main">
          {!selectedTaskId ? (
            <div className="empty-state">أنشئ جلسة بحث لبدء غرفة التعاون.</div>
          ) : (
            <>
              <div className="collab-session-head">
                <div><h3>{room?.task?.objective || 'تحميل المهمة...'}</h3><span className={`collab-status status-${room?.task?.status || 'unknown'}`}>{STATUS_LABELS[room?.task?.status] || room?.task?.status || '...'}</span></div>
                <small>المهمة: {selectedTaskId}</small>
              </div>
              <div className="collab-participants">
                {(room?.participants || []).map((person) => <span key={person.id}>{person.label}</span>)}
              </div>
              <div className="collab-feed" aria-live="polite">
                {loading && <p className="collab-muted">جارٍ تحديث السجل...</p>}
                {feed.map((item, index) => (
                  <article key={`${item.kind}-${item.created_at}-${index}`} className={`collab-entry collab-${item.kind}`}>
                    <div className="collab-entry-head"><strong>{item.actor_label || item.actor}</strong><time>{item.created_at ? new Date(item.created_at).toLocaleString('ar-IQ') : ''}</time></div>
                    <p>{item.content || (item.kind === 'event' ? 'تغيرت حالة المهمة' : '')}</p>
                    {item.kind === 'handoff' && <small>مهمة متابعة: {item.metadata?.child_task_id} · {item.metadata?.handoff_status === 'queued_not_executed' ? 'في الانتظار، لم يثبت التنفيذ' : item.metadata?.handoff_status}</small>}
                    {item.kind === 'review_checkpoint' && <small>{item.metadata?.provider || 'المزوّد غير مسجل'} / {item.metadata?.model || 'النموذج غير مسجل'} · {item.metadata?.status || ''}</small>}
                    {item.kind === 'event' && <small>{item.metadata?.from_status || ''} {item.metadata?.to_status ? `← ${item.metadata.to_status}` : ''}</small>}
                  </article>
                ))}
                {!feed.length && !loading && <p className="collab-muted">لا توجد رسائل أو مراجعات مسجلة لهذه المهمة بعد.</p>}
              </div>

              {!!room?.review_runs?.length && (
                <section className="collab-decisions">
                  <h4>مراجعات الوكلاء والتحكيم البشري</h4>
                  {room.review_runs.map((run) => (
                    <article className="collab-review-run" key={run.id}>
                      <div className="collab-entry-head">
                        <strong>جولة المراجعة {run.attempt_number} · {run.status}</strong>
                        <small>{run.workflow_version}</small>
                      </div>
                      <p>اكتمال الأدوار المطلوبة: {run.arbitration?.status === 'ready_for_human_review' ? 'مكتملة' : 'غير مكتملة'}</p>
                      <p>علاقة النماذج: {run.arbitration?.model_relationship || 'غير متاحة'} · الاتفاق الدلالي: لم يُقيّم.</p>
                      {run.current_decision ? (
                        <div className="collab-human-decision">
                          <strong>آخر قرار للباحث: {({ approve: 'اعتماد المراجعة إجرائياً', reject: 'رفض المراجعة', request_revision: 'طلب مراجعة جديدة' })[run.current_decision.decision] || run.current_decision.decision}</strong>
                          <p>{run.current_decision.rationale}</p>
                          <small>هذا القرار يخص سير المراجعة فقط، ولا يثبت صحة الادعاء العلمي.</small>
                        </div>
                      ) : run.status === 'completed' && run.arbitration?.status === 'ready_for_human_review' ? (
                        <form className="collab-decision-form" onSubmit={(event) => submitHumanDecision(event, run.id)}>
                          <label>قرار الباحث
                            <select
                              value={decisionDrafts[run.id]?.decision || 'request_revision'}
                              onChange={(event) => setDecisionDrafts((previous) => ({
                                ...previous,
                                [run.id]: { ...previous[run.id], decision: event.target.value },
                              }))}
                            >
                              <option value="approve">اعتماد المراجعة إجرائياً</option>
                              <option value="reject">رفض المراجعة</option>
                              <option value="request_revision">طلب مراجعة جديدة</option>
                            </select>
                          </label>
                          <textarea
                            rows={3}
                            minLength={20}
                            maxLength={4000}
                            required
                            value={decisionDrafts[run.id]?.rationale || ''}
                            onChange={(event) => setDecisionDrafts((previous) => ({
                              ...previous,
                              [run.id]: { ...previous[run.id], rationale: event.target.value },
                            }))}
                            placeholder="اكتب مبررات القرار (20 حرفاً على الأقل)..."
                          />
                          <button className="secondary" type="submit" disabled={Boolean(decisionSaving[run.id]) || (decisionDrafts[run.id]?.rationale || '').trim().length < 20}>
                            {decisionSaving[run.id] ? 'جارٍ حفظ القرار...' : 'حفظ قرار الباحث'}
                          </button>
                        </form>
                      ) : (
                        <p className="collab-muted">لا يمكن إصدار قرار قبل اكتمال المراجعتين المنهجية والنقدية.</p>
                      )}
                    </article>
                  ))}
                </section>
              )}

              <form className="collab-composer" onSubmit={sendMessage}>
                <label htmlFor="collab-message">رسالة الباحث</label>
                <textarea id="collab-message" rows={3} maxLength={6000} value={message} onChange={(event) => setMessage(event.target.value)} placeholder="أضف ملاحظة أو توجيهاً أو سؤالاً إلى سجل هذه المهمة..." required />
                <div><small>تُحفظ الرسالة كسجل تدقيق دائم؛ لا تُرسل تلقائياً إلى نموذج ذكاء اصطناعي.</small><button className="primary" type="submit" disabled={sending || !message.trim()}>{sending ? 'جارٍ الحفظ...' : 'حفظ الرسالة'}</button></div>
              </form>

              <form className="collab-handoff" onSubmit={requestHandoff}>
                <h4>تسليم مهمة متابعة إلى قائمة الوكلاء</h4>
                <p>ينشئ هذا الإجراء مهمة جديدة مرتبطة بالمهمة الحالية. التنفيذ يعتمد على وجود عامل مهام فعّال.</p>
                <textarea rows={3} maxLength={4000} value={followupObjective} onChange={(event) => setFollowupObjective(event.target.value)} placeholder="حدد ما ينبغي على المنسق/المراجع فحصه في الجولة التالية..." required />
                <button className="secondary" type="submit" disabled={handoffing || !followupObjective.trim()}>{handoffing ? 'جارٍ التسليم...' : 'إنشاء مهمة متابعة'}</button>
              </form>

              {room?.collaboration_limits && <div className="collab-limits"><strong>حدود التعاون المسجلة</strong><p>تسلسل المراجعة: {room.collaboration_limits.workflow === 'sequential_role_review' ? 'مراجعة متتابعة حسب الدور' : room.collaboration_limits.workflow}</p><p>التحقق المستقل بين النماذج: غير مثبت · الاتفاق الدلالي: غير مقيم · صحة الادعاء: لم تُقيّم.</p></div>}
            </>
          )}
        </div>
      </div>
      {notice && <div className="alert" role="status">{notice}</div>}
      {error && <div className="alert" role="alert">{error}</div>}
    </section>
  );
}
