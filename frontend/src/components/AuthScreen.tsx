import { useState, type FormEvent } from 'react';

import { ApiError } from '../api/client';

type AuthScreenProps = {
  onAuthenticated: (apiKey: string, email: string) => void;
  register: (email: string) => Promise<{ api_key: string; user: { email: string } }>;
};

function guestEmail() {
  const suffix = Math.random().toString(36).slice(2, 10);
  return `guest-${suffix}@local.uniboot`;
}

export function AuthScreen({ onAuthenticated, register }: AuthScreenProps) {
  const [email, setEmail] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent | null, value?: string) => {
    event?.preventDefault();
    const target = (value ?? email).trim();
    if (!target) {
      setError('اكتب بريدًا إلكترونيًا لبدء المحادثة.');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await register(target);
      onAuthenticated(result.api_key, result.user.email);
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught.message
          : 'تعذّر إنشاء الجلسة. تحقّق من اتصال الخادم.',
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-shell">
      <div className="auth-card">
        <span className="brand-mark large">U</span>
        <h1>Uniboot AI</h1>
        <p className="auth-lead">
          مساعد أكاديمي يجيب من بياناتك ووثائقك، مع ذكر المصدر وتمييز المواعيد المبدئية.
        </p>

        <form onSubmit={(event) => submit(event)}>
          <label htmlFor="email">البريد الإلكتروني</label>
          <input
            id="email"
            type="email"
            autoComplete="email"
            placeholder="you@example.com"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            disabled={busy}
            dir="ltr"
          />
          <button type="submit" className="primary" disabled={busy}>
            {busy ? 'جارٍ الدخول…' : 'ابدأ المحادثة'}
          </button>
        </form>

        <button
          type="button"
          className="ghost"
          disabled={busy}
          onClick={() => submit(null, guestEmail())}
        >
          الدخول كضيف
        </button>

        {error ? <p className="auth-error">{error}</p> : null}
        <p className="auth-note">
          تُحفظ المحادثات لحسابك فقط. لا تُرسل بياناتك الأكاديمية إلى خدمات خارجية إلا لصياغة
          الإجابة عند تفعيل مزوّد اللغة.
        </p>
      </div>
    </div>
  );
}
