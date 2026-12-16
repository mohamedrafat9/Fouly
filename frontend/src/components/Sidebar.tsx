import { PROVIDER_LABELS, type BackendStatus, type ConversationSummary, type ProviderInfo } from '../api/client';

type SidebarProps = {
  backendStatus: BackendStatus;
  providers?: ProviderInfo;
  conversations: ConversationSummary[];
  activeId: string | null;
  email: string | null;
  open: boolean;
  onClose: () => void;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
  onNewConversation: () => void;
  onSignOut: () => void;
};

const STATUS_LABEL: Record<BackendStatus, string> = {
  checking: 'جارٍ التحقق…',
  online: 'الخدمة متصلة',
  offline: 'الخدمة غير متصلة',
};

function relativeDate(value: string) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return new Intl.DateTimeFormat('ar-EG', { day: 'numeric', month: 'short' }).format(date);
}

export function Sidebar({
  backendStatus,
  providers,
  conversations,
  activeId,
  email,
  open,
  onClose,
  onSelect,
  onDelete,
  onNewConversation,
  onSignOut,
}: SidebarProps) {
  return (
    <>
      <div
        className={`sidebar-backdrop${open ? ' open' : ''}`}
        role="presentation"
        onClick={onClose}
      />
      <aside className={`sidebar${open ? ' open' : ''}`}>
        <div className="brand">
          <span className="brand-mark">U</span>
          <div>
            <strong>Uniboot AI</strong>
            <span className="brand-subtitle">مساعدك الأكاديمي</span>
          </div>
          <button type="button" className="icon-button close-sidebar" onClick={onClose} aria-label="إغلاق القائمة">
            ✕
          </button>
        </div>

        <button type="button" className="new-chat" onClick={onNewConversation}>
          <span aria-hidden="true">＋</span>
          محادثة جديدة
        </button>

        <nav className="conversation-list" aria-label="المحادثات">
          <p className="sidebar-heading">المحادثات</p>
          {conversations.length === 0 ? (
            <p className="sidebar-empty">لا توجد محادثات محفوظة بعد.</p>
          ) : (
            conversations.map((conversation) => (
              <div
                key={conversation.id}
                className={`conversation-row${conversation.id === activeId ? ' active' : ''}`}
              >
                <button
                  type="button"
                  className="conversation-item"
                  onClick={() => onSelect(conversation.id)}
                  title={conversation.title}
                >
                  <span className="conversation-title">{conversation.title}</span>
                  <span className="conversation-meta">
                    {relativeDate(conversation.updated_at)}
                    {conversation.message_count > 0 ? ` · ${conversation.message_count} رسالة` : ''}
                  </span>
                </button>
                <button
                  type="button"
                  className="delete-conversation"
                  onClick={() => onDelete(conversation.id)}
                  aria-label={`حذف ${conversation.title}`}
                >
                  حذف
                </button>
              </div>
            ))
          )}
        </nav>

        <div className="sidebar-footer">
          {email ? (
            <div className="account">
              <span className="account-email" title={email}>
                {email}
              </span>
              <button type="button" className="link-button" onClick={onSignOut}>
                خروج
              </button>
            </div>
          ) : null}
          <div className={`backend-status ${backendStatus}`}>
            <span className="status-dot" aria-hidden="true" />
            {STATUS_LABEL[backendStatus]}
            {providers ? (
              <span
                className="provider-label"
                title={`${providers.llm_model} · ${providers.embedding_model}`}
              >
                {PROVIDER_LABELS[providers.llm] ?? providers.llm} ·{' '}
                {PROVIDER_LABELS[providers.embeddings] ?? providers.embeddings}
                {!providers.llm_ready || !providers.embeddings_ready ? ' (غير مهيأ)' : ''}
              </span>
            ) : null}
          </div>
        </div>
      </aside>
    </>
  );
}
