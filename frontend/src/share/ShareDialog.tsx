import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { deliveryApi, type DeliveryConfig, type DeliveryRequest } from './api';

export interface ShareDialogProps {
  sessionName: string;
  fileName: string;
  /** The last unsent request for this target, to refill the form. */
  draft?: DeliveryRequest;
  onSend: (request: DeliveryRequest, graphToken?: string) => void;
  onClose: () => void;
}

export function ShareDialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const dialog = ref.current!;
    const opener = document.activeElement as HTMLElement | null;
    dialog.showModal();
    // React's autoFocus runs before the dialog is open, so focus the marked field here.
    dialog.querySelector<HTMLElement>('[data-autofocus]')?.focus();
    return () => {
      dialog.close();
      opener?.focus();
    };
  }, []);

  // A native modal dialog traps focus and stays above the charts and maps.
  return createPortal(
    <dialog ref={ref} className="modal modal-sm share-dialog" aria-labelledby={titleId}
      onCancel={(e) => { e.preventDefault(); onClose(); }}>
      <div className="modal-head">
        <b id={titleId}>{title}</b>
        <button type="button" className="btn btn-icon" aria-label="Close" onClick={onClose}><X size={12} /></button>
      </div>
      {children}
    </dialog>,
    document.body,
  );
}

export function useDeliveryConfig() {
  const [config, setConfig] = useState<DeliveryConfig>();
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    deliveryApi.config().then(
      (value) => { if (active) setConfig(value); },
      (err: unknown) => { if (active) setError(err instanceof Error ? err.message : String(err)); },
    );
    return () => { active = false; };
  }, []);

  return { config, error };
}

/** Runs the form's submit handler once at a time and shows why it failed. */
export function useSubmit(submit: () => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await submit();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, onSubmit };
}

export function DialogNotice({ title, message, onClose }: { title: string; message: string; onClose: () => void }) {
  return (
    <ShareDialog title={title} onClose={onClose}>
      <div className="modal-body">
        <p role="status">{message}</p>
        <div className="share-actions"><button type="button" className="btn" onClick={onClose}>Close</button></div>
      </div>
    </ShareDialog>
  );
}
