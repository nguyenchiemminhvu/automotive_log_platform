import { useEffect, useState, type KeyboardEvent } from 'react';
import { Copy } from 'lucide-react';

// Plain HTTP deployments may not expose the async Clipboard API.
export async function writeClipboard(text: string) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (error) {
      if (!(error instanceof DOMException && error.name === 'NotAllowedError')) throw error;
    }
  }
  const previous = document.activeElement;
  const input = document.createElement('textarea');
  input.style.cssText = 'position:fixed;left:-10000px;top:0';
  input.value = text;
  document.body.append(input);
  try {
    input.select();
    if (!document.execCommand('copy')) throw new Error('Clipboard unavailable. Check browser permissions.');
  } finally {
    input.remove();
    if (previous instanceof HTMLElement) previous.focus({ preventScroll: true });
  }
}

export function copyShortcut(event: KeyboardEvent<HTMLElement>) {
  if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== 'c' || event.shiftKey || event.altKey) return;
  if (!window.getSelection()?.isCollapsed || (event.target as Element).matches('input:not([type=checkbox],[type=range]), textarea, select')) return;
  const button = event.currentTarget.querySelector<HTMLButtonElement>('[data-copy-logs]:enabled');
  if (button) {
    event.preventDefault();
    button.click();
  }
}

interface Props {
  count?: number;
  unit?: 'log' | 'epoch' | 'sample';
  read: () => string | Promise<string>;
}

export function CopyLogs({ count = 1, unit = 'log', read }: Props) {
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    if (!status || status === 'Copying…') return;
    const timer = window.setTimeout(() => { setStatus(''); setError(''); }, 2000);
    return () => window.clearTimeout(timer);
  }, [status]);

  async function copy() {
    setStatus('Copying…');
    setError('');
    try {
      await writeClipboard(await read());
      setStatus('Copied');
    } catch (err) {
      setStatus('Copy failed');
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  const label = count === 1 ? `Copy ${unit}` : `Copy ${count} ${unit}s`;
  const hint = unit === 'sample' ? 'Copy extracted samples as JSON (Ctrl/Cmd+C).'
    : unit === 'epoch' ? 'Copy complete decoded epochs as JSON (Ctrl/Cmd+C).'
    : 'Copy source logs (Ctrl/Cmd+C). DLT and packet timestamps use your local time.';
  return (
    <button type="button" className="btn btn-xs" data-copy-logs disabled={!count || status === 'Copying…'}
      title={error || hint} aria-label={label} onClick={copy}>
      <Copy size={12} /><span aria-live="polite">{status || label}</span>
    </button>
  );
}
