import { useCallback, useEffect, useRef, useState } from 'react';

import {
  ApiError,
  checkHealth,
  deleteConversation as deleteConversationRequest,
  fetchMe,
  getConversation,
  listConversations,
  registerUser,
  streamChat,
  type BackendStatus,
  type HealthInfo,
  type Citation,
  type ConversationSummary,
  type User,
} from './api/client';
import { AuthScreen } from './components/AuthScreen';
import { Composer } from './components/Composer';
import { MessageList } from './components/MessageList';
import { Sidebar } from './components/Sidebar';
import type { ChatMessage } from './types';

const KEY_STORAGE = 'uniboot.apiKey';
const EMAIL_STORAGE = 'uniboot.email';

function newMessage(role: ChatMessage['role'], content: string): ChatMessage {
  return {
    id: `${role}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`,
    role,
    content,
  };
}

function toChatMessage(message: {
  id: string;
  role: string;
  content: string;
  citations?: Citation[] | null;
  retrieval_mode?: string | null;
}): ChatMessage {
  return {
    id: message.id,
    role: message.role === 'user' ? 'user' : 'assistant',
    content: message.content,
    citations: message.citations ?? undefined,
    mode: message.retrieval_mode ?? undefined,
  };
}

export default function App() {
  const [backendStatus, setBackendStatus] = useState<BackendStatus>('checking');
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [apiKey, setApiKey] = useState<string | null>(() => localStorage.getItem(KEY_STORAGE));
  const [email, setEmail] = useState<string | null>(() => localStorage.getItem(EMAIL_STORAGE));
  const [checkingSession, setCheckingSession] = useState(Boolean(localStorage.getItem(KEY_STORAGE)));

  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    checkHealth(controller.signal).then((info) => {
      setHealth(info);
      setBackendStatus(info ? 'online' : 'offline');
    });
    return () => controller.abort();
  }, []);

  const signOut = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    localStorage.removeItem(KEY_STORAGE);
    localStorage.removeItem(EMAIL_STORAGE);
    setApiKey(null);
    setEmail(null);
    setConversations([]);
    setActiveId(null);
    setMessages([]);
    setStreaming(false);
    setError(null);
  }, []);

  const handleApiError = useCallback(
    (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 401) {
        signOut();
        setError('انتهت الجلسة. سجّل الدخول مرة أخرى.');
        return;
      }
      setError(
        caught instanceof ApiError ? caught.message : 'حدث خطأ غير متوقع. حاول مرة أخرى.',
      );
    },
    [signOut],
  );

  const loadConversations = useCallback(
    async (key: string) => {
      try {
        setConversations(await listConversations(key));
      } catch (caught) {
        handleApiError(caught);
      }
    },
    [handleApiError],
  );

  // Validate a stored key once, then load the conversation list.
  useEffect(() => {
    if (!apiKey) {
      setCheckingSession(false);
      return;
    }
    let alive = true;
    fetchMe(apiKey)
      .then((user: User) => {
        if (!alive) return;
        setEmail(user.email);
        localStorage.setItem(EMAIL_STORAGE, user.email);
        return loadConversations(apiKey);
      })
      .catch((caught) => {
        if (!alive) return;
        if (caught instanceof ApiError && caught.status === 401) {
          signOut();
          setError('انتهت الجلسة. سجّل الدخول مرة أخرى.');
        } else {
          setError(
            caught instanceof ApiError
              ? caught.message
              : 'تعذّر التحقق من الجلسة. تحقّق من تشغيل الخادم.',
          );
        }
      })
      .finally(() => {
        if (alive) setCheckingSession(false);
      });
    return () => {
      alive = false;
    };
  }, [apiKey, loadConversations, signOut]);

  const handleAuthenticated = (key: string, userEmail: string) => {
    localStorage.setItem(KEY_STORAGE, key);
    localStorage.setItem(EMAIL_STORAGE, userEmail);
    setApiKey(key);
    setEmail(userEmail);
    setCheckingSession(false);
    setMessages([]);
    setActiveId(null);
  };

  const openConversation = async (id: string) => {
    if (!apiKey || streaming) return;
    setSidebarOpen(false);
    setError(null);
    try {
      const detail = await getConversation(id, apiKey);
      setActiveId(detail.id);
      setMessages(detail.messages.map(toChatMessage));
    } catch (caught) {
      handleApiError(caught);
    }
  };

  const startNewConversation = () => {
    if (streaming) return;
    setActiveId(null);
    setMessages([]);
    setError(null);
    setSidebarOpen(false);
  };

  const removeConversation = async (id: string) => {
    if (!apiKey || streaming) return;
    if (!window.confirm('حذف هذه المحادثة نهائيًا؟')) return;
    try {
      await deleteConversationRequest(id, apiKey);
      setConversations((current) => current.filter((item) => item.id !== id));
      if (activeId === id) {
        setActiveId(null);
        setMessages([]);
      }
    } catch (caught) {
      handleApiError(caught);
    }
  };

  const send = async (text: string) => {
    const key = apiKey;
    if (!key || streaming) return;
    const clean = text.trim();
    if (!clean) return;

    setError(null);
    setStreaming(true);
    const assistantId = `${Date.now()}-assistant`;
    setMessages((current) => [
      ...current,
      newMessage('user', clean),
      {
        id: assistantId,
        role: 'assistant',
        content: '',
        streaming: true,
      },
    ]);

    const controller = new AbortController();
    abortRef.current = controller;
    let conversationId = activeId;
    let failed = false;

    try {
      await streamChat({
        apiKey: key,
        message: clean,
        conversationId,
        signal: controller.signal,
        handlers: {
          onMeta: (meta) => {
            conversationId = meta.conversation_id;
            setActiveId((current) => current ?? meta.conversation_id);
            setMessages((current) =>
              current.map((message) =>
                message.id === assistantId
                  ? { ...message, mode: meta.mode, confidence: meta.confidence }
                  : message,
              ),
            );
          },
          onToken: (token) => {
            setMessages((current) =>
              current.map((message) =>
                message.id === assistantId
                  ? { ...message, content: message.content + token }
                  : message,
              ),
            );
          },
          onCitations: (citations) => {
            setMessages((current) =>
              current.map((message) =>
                message.id === assistantId ? { ...message, citations } : message,
              ),
            );
          },
          onDone: (payload) => {
            setMessages((current) =>
              current.map((message) =>
                message.id === assistantId
                  ? { ...message, streaming: false, status: payload.status }
                  : message,
              ),
            );
          },
        },
      });
    } catch (caught) {
      failed = true;
      handleApiError(caught);
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setMessages((current) =>
        current.map((message) =>
          message.id === assistantId
            ? {
                ...message,
                streaming: false,
                failed: failed || (!message.content && !failed),
              }
            : message,
        ),
      );
      if (conversationId) {
        void loadConversations(key);
      }
    }
  };

  if (!apiKey) {
    return <AuthScreen onAuthenticated={handleAuthenticated} register={registerUser} />;
  }

  if (checkingSession) {
    return (
      <div className="boot-screen">
        <span className="brand-mark large">U</span>
        <p>جارٍ تحميل محادثاتك…</p>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <Sidebar
        backendStatus={backendStatus}
        providers={health?.providers}
        conversations={conversations}
        activeId={activeId}
        email={email}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onSelect={openConversation}
        onDelete={removeConversation}
        onNewConversation={startNewConversation}
        onSignOut={signOut}
      />

      <main className="workspace">
        <header className="workspace-header">
          <button
            type="button"
            className="icon-button menu-button"
            onClick={() => setSidebarOpen(true)}
            aria-label="فتح المحادثات"
          >
            ☰
          </button>
          <div className="workspace-title">
            <p className="eyebrow">جامعتك، في محادثة واحدة</p>
            <h2>المساعد الأكاديمي</h2>
          </div>
          <span className="scope-chip">برنامج الذكاء الاصطناعي</span>
        </header>

        {error ? (
          <div className="error-banner" role="alert">
            <span>{error}</span>
            <button type="button" onClick={() => setError(null)} aria-label="إغلاق التنبيه">
              ✕
            </button>
          </div>
        ) : null}

        <div className="workspace-body">
          <MessageList messages={messages} onSuggestion={send} />
        </div>

        <footer className="workspace-footer">
          <Composer onSend={send} disabled={streaming} />
          <p className="disclaimer">
            الإجابات مبنية على البيانات والوثائق المحفوظة، مع ذكر المصدر. المواعيد المبدئية
            موسومة بوضوح — تحقّق دائمًا من القرارات الرسمية مع القسم المختص.
          </p>
        </footer>
      </main>
    </div>
  );
}
