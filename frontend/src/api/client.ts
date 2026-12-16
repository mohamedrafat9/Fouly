const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000/api/v1';

export type BackendStatus = 'checking' | 'online' | 'offline';

export type ProviderInfo = {
  llm: string;
  llm_model: string;
  llm_ready: boolean;
  embeddings: string;
  embedding_model: string;
  embeddings_ready: boolean;
};

export type HealthInfo = {
  status: string;
  service: string;
  version: string;
  environment: string;
  providers?: ProviderInfo;
};

export const PROVIDER_LABELS: Record<string, string> = {
  groq: 'Groq',
  'openai-compatible': 'OpenAI-compatible',
  'dev-extractive': 'وضع تجريبي (بدون نموذج لغوي)',
  cohere: 'Cohere',
  hashing: 'وضع تجريبي (بلا متجهات دلالية)',
};

export type VerificationStatus = 'confirmed' | 'tentative' | 'unscheduled' | 'needs_review' | string;

export type Citation = {
  kind: 'structured' | 'document' | 'status' | string;
  document_id?: string;
  chunk_id?: string;
  title?: string;
  source_uri?: string;
  locator?: string | null;
  page_number?: number | null;
  quote?: string | null;
  verification_status?: VerificationStatus;
  occurrence_id?: string;
  note?: string;
};

export type Message = {
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  citations?: Citation[] | null;
  retrieval_mode?: string | null;
  status?: string;
  created_at?: string;
};

export type ConversationSummary = {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  last_message?: string | null;
};

export type ConversationDetail = ConversationSummary & {
  messages: Message[];
};

export type User = {
  id: string;
  email: string;
  display_name?: string | null;
  created_at: string;
};

export type ChatMeta = {
  conversation_id: string;
  user_message_id: string;
  mode: string;
  confidence: 'low' | 'medium' | 'high' | string;
};

export class ApiError extends Error {
  code: string;
  status: number;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, options: RequestInit = {}, apiKey?: string): Promise<T> {
  const headers = new Headers(options.headers);
  if (apiKey) headers.set('Authorization', `Bearer ${apiKey}`);
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { ...options, headers });
  } catch {
    throw new ApiError(0, 'network_error', 'تعذّر الوصول إلى الخادم. تحقّق من تشغيل الخدمة.');
  }

  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const error = body?.error;
    throw new ApiError(
      response.status,
      error?.code ?? 'request_failed',
      error?.message ?? 'فشل الطلب. حاول مرة أخرى.',
    );
  }
  return body as T;
}

export async function checkHealth(signal?: AbortSignal): Promise<HealthInfo | null> {
  try {
    const response = await fetch(`${API_BASE_URL}/health`, { signal });
    if (!response.ok) return null;
    return (await response.json()) as HealthInfo;
  } catch {
    return null;
  }
}

export function registerUser(email: string): Promise<{ user: User; api_key: string }> {
  return request('/auth/users', { method: 'POST', body: JSON.stringify({ email }) });
}

export function fetchMe(apiKey: string): Promise<User> {
  return request('/auth/me', {}, apiKey);
}

export function listConversations(apiKey: string): Promise<ConversationSummary[]> {
  return request('/conversations', {}, apiKey);
}

export function getConversation(id: string, apiKey: string): Promise<ConversationDetail> {
  return request(`/conversations/${id}`, {}, apiKey);
}

export function deleteConversation(id: string, apiKey: string): Promise<void> {
  return request(`/conversations/${id}`, { method: 'DELETE' }, apiKey);
}

type StreamHandlers = {
  onMeta?: (meta: ChatMeta) => void;
  onToken?: (text: string) => void;
  onCitations?: (citations: Citation[]) => void;
  onDone?: (payload: { message_id: string; status: string }) => void;
};

function parseEvent(block: string): { event: string; data: string } | null {
  let event = '';
  let data = '';
  for (const line of block.split('\n')) {
    if (line.startsWith('event: ')) event = line.slice(7);
    else if (line.startsWith('data: ')) data = line.slice(6);
  }
  return event && data ? { event, data } : null;
}

/**
 * POST /chat and consume the server-sent event stream with fetch.
 * EventSource cannot POST, so the stream is parsed by hand.
 */
export async function streamChat(options: {
  apiKey: string;
  message: string;
  conversationId?: string | null;
  signal?: AbortSignal;
  handlers: StreamHandlers;
}): Promise<void> {
  const { apiKey, message, conversationId, signal, handlers } = options;
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/chat`, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${apiKey}`,
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
      },
      body: JSON.stringify({ message, conversation_id: conversationId ?? null }),
      signal,
    });
  } catch (error) {
    if ((error as Error).name === 'AbortError') return;
    throw new ApiError(0, 'network_error', 'تعذّر الوصول إلى الخادم. تحقّق من تشغيل الخدمة.');
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      response.status,
      body?.error?.code ?? 'chat_failed',
      body?.error?.message ?? 'تعذّر إرسال الرسالة.',
    );
  }
  if (!response.body) throw new ApiError(0, 'stream_missing', 'لم يصل رد من الخادم.');

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    buffer = buffer.replace(/\r\n/g, '\n');

    let boundary = buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const parsed = parseEvent(block);
      if (parsed) {
        const data = JSON.parse(parsed.data);
        if (parsed.event === 'meta') handlers.onMeta?.(data as ChatMeta);
        else if (parsed.event === 'token') handlers.onToken?.(data.text as string);
        else if (parsed.event === 'citations') handlers.onCitations?.(data.citations as Citation[]);
        else if (parsed.event === 'done') handlers.onDone?.(data);
      }
      boundary = buffer.indexOf('\n\n');
    }
  }
}

export { API_BASE_URL };
