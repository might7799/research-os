import { useEffect, useRef, useState } from 'react';

const API_ROOT = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '');
const ACCEPTED = '.pdf,.docx,.txt,.md,.csv,.png,.jpg,.jpeg,.gif,.webp';
const MAX_BYTES = 2 * 1024 * 1024;

export default function AttachmentPicker({ token, scopeType = 'general', scopeId = null, title = 'الملفات والصور', onExtract = null }) {
  const inputRef = useRef(null);
  const [items, setItems] = useState([]);
  const [busy, setBusy] = useState(false);
  const [extractingId, setExtractingId] = useState(null);
  const [verifyingId, setVerifyingId] = useState(null);
  const [verificationResults, setVerificationResults] = useState({});
  const [extractOffsets, setExtractOffsets] = useState({});
  const [extractTotals, setExtractTotals] = useState({});
  const [previews, setPreviews] = useState({});
  const previewUrlsRef = useRef({});
  const [error, setError] = useState('');

  const query = new URLSearchParams({ scope_type: scopeType });
  if (scopeId != null) query.set('scope_id', String(scopeId));

  const load = async () => {
    if (!token) return;
    try {
      const response = await fetch(`${API_ROOT}/attachments?${query.toString()}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'تعذر تحميل المرفقات');
      setItems(data);
    } catch (err) {
      setError(err.message || 'تعذر تحميل المرفقات');
    }
  };

  useEffect(() => {
    Object.values(previewUrlsRef.current).forEach((url) => URL.revokeObjectURL(url));
    previewUrlsRef.current = {};
    setPreviews({});
    load();
  }, [token, scopeType, scopeId]);
  useEffect(() => () => {
    Object.values(previewUrlsRef.current).forEach((url) => URL.revokeObjectURL(url));
  }, []);

  const upload = async (event) => {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    if (!files.length || !token) return;
    setBusy(true);
    setError('');
    try {
      for (const file of files) {
        if (file.size > MAX_BYTES) throw new Error(`الملف ${file.name} يتجاوز حد 2 ميغابايت.`);
        const params = new URLSearchParams({ scope_type: scopeType });
        if (scopeId != null) params.set('scope_id', String(scopeId));
        const response = await fetch(`${API_ROOT}/attachments?${params.toString()}`, {
          method: 'POST',
          headers: {
            Authorization: `Bearer ${token}`,
            'Content-Type': file.type || 'application/octet-stream',
            'X-File-Name': encodeURIComponent(file.name),
          },
          body: file,
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || `تعذر رفع ${file.name}`);
      }
      await load();
    } catch (err) {
      await load();
      setError(err.message || 'تعذر رفع الملف');
    } finally {
      setBusy(false);
    }
  };

  const togglePreview = async (item) => {
    if (previews[item.id]) {
      URL.revokeObjectURL(previewUrlsRef.current[item.id]);
      delete previewUrlsRef.current[item.id];
      setPreviews((previous) => {
        const next = { ...previous };
        delete next[item.id];
        return next;
      });
      return;
    }
    try {
      const response = await fetch(API_ROOT + '/attachments/' + item.id, {
        headers: { Authorization: 'Bearer ' + token },
      });
      if (!response.ok) throw new Error('تعذر تحميل معاينة الصورة');
      const blob = await response.blob();
      if (!blob.type.startsWith('image/')) throw new Error('نوع الصورة غير مدعوم للمعاينة');
      const url = URL.createObjectURL(blob);
      previewUrlsRef.current[item.id] = url;
      setPreviews((previous) => ({ ...previous, [item.id]: url }));
    } catch (err) {
      setError(err.message || 'تعذر معاينة الصورة');
    }
  };

  const extract = async (item) => {
    setExtractingId(item.id);
    setError('');
    try {
      const offset = extractOffsets[item.id] || 0;
      const response = await fetch(API_ROOT + '/attachments/' + item.id + '/extract?offset=' + offset, {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + token },
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'تعذر استخراج النص');
      if (onExtract) {
        const inserted = onExtract(data);
        if (Number.isInteger(inserted) && inserted > 0) {
          setExtractOffsets((previous) => ({ ...previous, [item.id]: data.offset + inserted }));
          setExtractTotals((previous) => ({ ...previous, [item.id]: data.total_characters }));
        }
      } else setError('تم استخراج النص، لكن لا توجد وجهة لإدراجه في هذه الواجهة.');
    } catch (err) {
      setError(err.message || 'تعذر استخراج النص');
    } finally {
      setExtractingId(null);
    }
  };

  const verifyExcerpt = async (item) => {
    setVerifyingId(item.id);
    setError('');
    try {
      const response = await fetch(API_ROOT + '/attachments/' + item.id + '/verify-excerpt', {
        method: 'POST',
        headers: { Authorization: 'Bearer ' + token },
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'تعذر التحقق من الاقتباس');
      setVerificationResults((previous) => ({ ...previous, [item.id]: data }));
    } catch (err) {
      setError(err.message || 'تعذر التحقق من الاقتباس');
    } finally {
      setVerifyingId(null);
    }
  };

  const download = async (item) => {
    try {
      const response = await fetch(`${API_ROOT}/attachments/${item.id}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) throw new Error("تعذر تنزيل الملف");
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = item.filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError(err.message || "تعذر تنزيل الملف");
    }
  };

  const remove = async (id) => {
    setError('');
    try {
      const response = await fetch(`${API_ROOT}/attachments/${id}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!response.ok) {
        const data = await response.json();
        throw new Error(data.detail || 'تعذر حذف الملف');
      }
      if (previewUrlsRef.current[id]) {
        URL.revokeObjectURL(previewUrlsRef.current[id]);
        delete previewUrlsRef.current[id];
      }
      setPreviews((previous) => {
        const next = { ...previous };
        delete next[id];
        return next;
      });
      setItems((previous) => previous.filter((item) => item.id !== id));
    } catch (err) {
      setError(err.message || 'تعذر حذف الملف');
    }
  };

  return (
    <section className="attachment-picker" aria-label={title}>
      <div className="attachment-picker-heading">
        <strong>{title}</strong>
        <span>PDF · Word · TXT · صور · حد 2MB للملف</span>
      </div>
      <input ref={inputRef} className="attachment-input" type="file" accept={ACCEPTED} multiple onChange={upload} disabled={busy || !token} />
      <button type="button" className="secondary attachment-select" onClick={() => inputRef.current?.click()} disabled={busy || !token}>
        {busy ? 'جارٍ رفع الملفات...' : 'اختيار صور أو ملفات'}
      </button>
      {items.length > 0 && (
        <ul className="attachment-list">
          {items.map((item) => (
            <li key={item.id}>
              <span>{item.filename} <small>{Math.ceil(item.size_bytes / 1024)} KB</small></span>
              <div className="attachment-item-actions">
                {item.mime_type.startsWith('image/') && <button type="button" className="attachment-preview-toggle" onClick={() => togglePreview(item)}>{previews[item.id] ? 'إخفاء المعاينة' : 'معاينة'}</button>}
                {scopeType === 'evidence' && !item.mime_type.startsWith('image/') && <button type="button" className="attachment-verify" onClick={() => verifyExcerpt(item)} disabled={verifyingId === item.id}>{verifyingId === item.id ? 'فحص الاقتباس...' : 'التحقق من الاقتباس'}</button>}
                {onExtract && !item.mime_type.startsWith('image/') && <button type="button" className="attachment-extract" onClick={() => extract(item)} disabled={extractingId === item.id || (extractTotals[item.id] != null && (extractOffsets[item.id] || 0) >= extractTotals[item.id])}>{extractingId === item.id ? 'استخراج...' : extractTotals[item.id] != null && (extractOffsets[item.id] || 0) >= extractTotals[item.id] ? 'اكتمل الإدراج' : (extractOffsets[item.id] || 0) > 0 ? 'إدراج الجزء التالي' : 'إدراج النص'}</button>}
                <button type="button" className="attachment-download" onClick={() => download(item)}>تنزيل</button>
                <button type="button" className="attachment-remove" onClick={() => remove(item.id)} aria-label={`حذف ${item.filename}`}>حذف</button>
              </div>
              {verificationResults[item.id] && (
                <div className="attachment-verification-result" role="status">
                  <strong>نتيجة فحص الاقتباس: {
                    ({
                      exact_match: 'مطابقة حرفية واحدة',
                      exact_match_multiple: 'مطابقة حرفية متكررة؛ الموضع ملتبس',
                      normalized_match: 'مطابقة بعد توحيد Unicode والمسافات',
                      normalized_match_multiple: 'مطابقة موحّدة متكررة؛ الموضع ملتبس',
                      not_found: 'لم يُعثر على الاقتباس في النص المستخرج',
                      not_verifiable: 'تعذر التحقق من النص المتاح',
                    })[verificationResults[item.id].verification.status] || verificationResults[item.id].verification.status
                  }</strong>
                  <small>هذه النتيجة تفحص وجود النص فقط، ولا تثبت أصالة المصدر أو صحة الاستنتاج. حُفظ سجل الفحص رقم {verificationResults[item.id].verification_id} بتاريخ {verificationResults[item.id].verified_at}.</small>
                  {verificationResults[item.id].page != null && <small>صفحة مستخرجة: {verificationResults[item.id].page} (موضع مشتق من علامات استخراج PDF).</small>}
                </div>
              )}
              {previews[item.id] && <img className="attachment-image-preview" src={previews[item.id]} alt={item.filename} loading="lazy" />}
            </li>
          ))}
        </ul>
      )}
      {error && <p className="attachment-error" role="alert">{error}</p>}
      <p className="attachment-note">تُخزّن الملفات في حسابك ولا تُرسل تلقائياً إلى أي نموذج ذكاء اصطناعي.</p>
    </section>
  );
}
