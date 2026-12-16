import { MODE_LABELS, STATUS_LABELS, type Citation, type ChatMessage } from '../types';

function isExternal(uri?: string) {
  return Boolean(uri && /^https?:\/\//i.test(uri));
}

// The model writes light Markdown and sometimes pads citation refs ("[ D1 ]").
// The bubble renders plain text, so normalize those markers for display only.
function formatAnswer(text: string) {
  return text
    .replace(/\[\s*\*{0,2}(D\d+)\*{0,2}\s*\]/g, '[$1]')
    .replace(/\*\*(.+?)\*\*/g, '$1');
}

function hostOf(uri?: string) {
  if (!uri) return '';
  try {
    return new URL(uri).host;
  } catch {
    return uri;
  }
}

function CitationCard({ citation }: { citation: Citation }) {
  if (citation.kind === 'status') {
    return <p className="citation-note">{citation.note}</p>;
  }
  const status = citation.verification_status;
  return (
    <li className="citation">
      <div className="citation-head">
        <span className="citation-title">{citation.title ?? 'مصدر'}</span>
        {status && status !== 'confirmed' && (
          <span className={`badge ${status}`}>{STATUS_LABELS[status] ?? status}</span>
        )}
      </div>
      <div className="citation-meta">
        {citation.page_number ? <span>صفحة {citation.page_number}</span> : null}
        {citation.locator ? <span>{citation.locator}</span> : null}
        {isExternal(citation.source_uri) ? (
          <a href={citation.source_uri} target="_blank" rel="noreferrer">
            فتح المصدر ({hostOf(citation.source_uri)})
          </a>
        ) : citation.source_uri ? (
          <span className="citation-path" title={citation.source_uri}>
            {citation.source_uri.split('/').pop()}
          </span>
        ) : null}
      </div>
      {citation.quote ? <blockquote className="citation-quote">{citation.quote}</blockquote> : null}
    </li>
  );
}

function MessageBubble({ message }: { message: ChatMessage }) {
  const statuses = new Set(
    (message.citations ?? [])
      .map((citation) => citation.verification_status)
      .filter((status): status is string => Boolean(status)),
  );
  const hasTentative = statuses.has('tentative');
  const hasReview = statuses.has('needs_review');
  const noteCount = (message.citations ?? []).filter((citation) => citation.kind === 'status').length;
  const sourceCount = (message.citations ?? []).length - noteCount;

  return (
    <article className={`message ${message.role}`}>
      <div className="message-head">
        <span className="message-role">{message.role === 'user' ? 'أنت' : 'Uniboot'}</span>
        {message.role === 'assistant' && message.mode ? (
          <span className="mode-chip">{MODE_LABELS[message.mode] ?? message.mode}</span>
        ) : null}
        {hasTentative ? <span className="badge tentative">مبدئي</span> : null}
        {hasReview ? <span className="badge needs_review">يحتاج مراجعة</span> : null}
      </div>

      <div className={`message-body${message.failed ? ' failed' : ''}`}>
        {message.content || message.streaming ? (
          <p className="message-text">{formatAnswer(message.content)}</p>
        ) : null}
        {message.streaming ? (
          <span className="typing" aria-label="جارٍ الكتابة">
            <i />
            <i />
            <i />
          </span>
        ) : null}
      </div>

      {sourceCount > 0 ? (
        <details className="citations" open={message.streaming ? false : undefined}>
          <summary>المصادر ({sourceCount})</summary>
          <ul>
            {(message.citations ?? [])
              .filter((citation) => citation.kind !== 'status')
              .map((citation, index) => (
                <CitationCard key={`${citation.chunk_id ?? citation.document_id ?? index}`} citation={citation} />
              ))}
          </ul>
          {(message.citations ?? [])
            .filter((citation) => citation.kind === 'status')
            .map((citation, index) => (
              <CitationCard key={`note-${index}`} citation={citation} />
            ))}
        </details>
      ) : null}

      {message.status === 'partial' ? (
        <p className="message-warning">
          الإجابة غير مكتملة: تعذّر إكمال الاتصال بمزوّد النموذج، فقد تكون المعلومات ناقصة.
        </p>
      ) : null}

      {message.failed ? <p className="message-error">تعذّر إكمال الإجابة.</p> : null}
    </article>
  );
}

type MessageListProps = {
  messages: ChatMessage[];
  onSuggestion: (text: string) => void;
};

const SUGGESTIONS = [
  'إمتى امتحان الرؤية بالحاسب؟',
  'ما مواعيد مناقشة مشروع معالجة اللغات الطبيعية؟',
  'ما متطلبات التخرج في اللائحة؟',
  'ما مواعيد محاضرات هذا الأسبوع؟',
];

export function MessageList({ messages, onSuggestion }: MessageListProps) {
  if (messages.length === 0) {
    return (
      <section className="empty-state">
        <h1>كيف أساعدك اليوم؟</h1>
        <p>اسأل عن مواعيد الامتحانات والمشاريع، الجدول الأسبوعي، أو ما تقوله اللائحة.</p>
        <div className="suggestions">
          {SUGGESTIONS.map((suggestion) => (
            <button
              key={suggestion}
              type="button"
              className="suggestion"
              onClick={() => onSuggestion(suggestion)}
            >
              {suggestion}
            </button>
          ))}
        </div>
        <p className="empty-hint">
          الإجابات تعتمد على البيانات والوثائق المحفوظة فقط. المواعيد المبدئية تظهر بوسم واضح.
        </p>
      </section>
    );
  }

  return (
    <section className="message-list" aria-live="polite">
      {messages.map((message) => (
        <MessageBubble key={message.id} message={message} />
      ))}
    </section>
  );
}
