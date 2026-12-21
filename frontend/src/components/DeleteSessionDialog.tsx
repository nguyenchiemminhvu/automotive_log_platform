import { useEffect, useRef } from 'react';
import { AlertTriangle, Loader2, Trash2, X } from 'lucide-react';
import type { SessionDetail } from '../types';

interface Props {
  session: Pick<SessionDetail, 'name' | 'files' | 'profiles' | 'bookmarks'>;
  deleting: boolean;
  error: string;
  onConfirm: () => void;
  onCancel: () => void;
}

const count = (value: number, one: string, many: string) => `${value.toLocaleString()} ${value === 1 ? one : many}`;

export function DeleteSessionDialog({ session, deleting, error, onConfirm, onCancel }: Props) {
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);

  // Declared first so it records the opener before focus moves into the dialog.
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    return () => opener?.focus();
  }, []);

  useEffect(() => {
    if (deleting) dialogRef.current?.focus();
    else cancelRef.current?.focus();
  }, [deleting]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // Keep workspace shortcuts from firing behind the dialog.
      if (event.key !== 'Enter' && event.key !== ' ') event.stopPropagation();
      if (event.key === 'Escape') {
        event.preventDefault();
        if (!deleting) onCancel();
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>('button:not([disabled])');
      if (!focusable?.length) {
        event.preventDefault();
        dialogRef.current?.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [deleting, onCancel]);

  const summary = [
    session.files.length > 0 && count(session.files.length, 'log file', 'log files'),
    session.profiles.length > 0 && count(session.profiles.length, 'extraction', 'extractions'),
    session.bookmarks.length > 0 && count(session.bookmarks.length, 'pinned note', 'pinned notes'),
  ].filter(Boolean) as string[];

  return (
    <div
      className="modal-backdrop delete-backdrop"
      onClick={(event) => { if (event.target === event.currentTarget && !deleting) onCancel(); }}
    >
      <div
        ref={dialogRef}
        className="modal modal-xs delete-dialog"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="delete-session-title"
        aria-describedby="delete-session-desc"
        aria-busy={deleting || undefined}
        tabIndex={-1}
      >
        <div className="modal-head">
          <span className="delete-title">
            <span className={`delete-icon${deleting ? ' busy' : ''}`} aria-hidden="true">
              {deleting ? <Loader2 size={14} className="spin" /> : <AlertTriangle size={14} />}
            </span>
            <span id="delete-session-title">{deleting ? 'Deleting session…' : 'Delete this session?'}</span>
          </span>
          <button type="button" className="btn btn-icon btn-xs" aria-label="Close" disabled={deleting} onClick={onCancel}>
            <X size={12} />
          </button>
        </div>
        <div className="modal-body delete-body">
          {deleting ? (
            <>
              <p className="delete-lead">
                Deleting <b>{session.name}</b>. This can take a moment — please keep this window open.
              </p>
              <div className="delete-progress" role="progressbar" aria-label="Deleting session">
                <div className="delete-progress-bar" />
              </div>
              <p className="delete-detail" role="status">
                Removing uploaded files, extracted analysis, pinned notes, share links and AI Insight results…
              </p>
            </>
          ) : (
            <>
              <p className="delete-lead" id="delete-session-desc">
                Permanently delete <b>{session.name}</b>? This cannot be undone.
              </p>
              <p className="delete-detail">
                All uploaded log files, extracted analysis, pinned notes, share links and the AI Insight conversation will be removed.
              </p>
              {summary.length > 0 && (
                <ul className="delete-summary" aria-label="Data to be deleted">
                  {summary.map((item) => <li key={item}>{item}</li>)}
                </ul>
              )}
            </>
          )}
          {error && (
            <div className="delete-error" role="alert">
              <b>Delete failed:</b> {error}
            </div>
          )}
          {!deleting && (
            <div className="delete-actions">
              <button ref={cancelRef} type="button" className="btn" onClick={onCancel}>Cancel</button>
              <span className="topbar-spacer" />
              <button type="button" className="btn btn-danger-solid" onClick={onConfirm}>
                <Trash2 size={12} /> {error ? 'Try again' : 'Delete permanently'}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
