import { useState, type FormEvent, type KeyboardEvent } from 'react';

type ComposerProps = {
  onSend: (text: string) => void;
  disabled?: boolean;
};

export function Composer({ onSend, disabled = false }: ComposerProps) {
  const [value, setValue] = useState('');

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    const text = value.trim();
    if (!text || disabled) return;
    onSend(text);
    setValue('');
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <form className="composer" onSubmit={submit}>
      <textarea
        value={value}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={handleKeyDown}
        rows={1}
        placeholder="اكتب سؤالك الأكاديمي…"
        aria-label="سؤالك"
        disabled={disabled}
      />
      <button type="submit" className="send" disabled={disabled || !value.trim()}>
        إرسال
      </button>
    </form>
  );
}
