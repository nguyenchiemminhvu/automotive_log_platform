import { useId, useState, type ChangeEvent } from 'react';
import { useGraphSignIn } from './auth';
import type { EmailMethod } from './api';
import { DialogNotice, ShareDialog, useDeliveryConfig, useSubmit, type ShareDialogProps } from './ShareDialog';

const ADDRESS = /^[^@\s<>()[\]\\,;:"]+@[^@\s<>()[\]\\,;:"]+$/;

const splitAddresses = (text: string) => text.split(/[,;\n]+/).map((part) => part.trim()).filter(Boolean);

function addressError(addresses: string[], allowed: string[]) {
  const invalid = addresses.find((address) => !ADDRESS.test(address));
  if (invalid) return `"${invalid}" is not an email address.`;
  const outside = allowed.length && addresses.find((address) => !allowed.includes(address.split('@')[1].toLowerCase()));
  return outside ? `${outside} is outside the allowed domains: ${allowed.join(', ')}.` : '';
}

const METHOD_LABEL = (method: EmailMethod) =>
  method.id === 'graph' ? 'My Microsoft 365 account' : `Server mail (${method.sender})`;

export function EmailDialog({ sessionName, fileName, draft, onSend, onClose }: ShareDialogProps) {
  const previous = draft?.channel === 'email' ? draft : undefined;
  const { config, error: configError } = useDeliveryConfig();
  const { signIn, error: signInError } = useGraphSignIn(config?.graph);
  const [methodId, setMethodId] = useState(previous?.method);
  const [to, setTo] = useState(previous?.to.join(', ') ?? '');
  const [cc, setCc] = useState(previous?.cc.join(', ') ?? '');
  const [subject, setSubject] = useState(previous?.subject ?? `Tracebay report: ${sessionName}`.slice(0, 255));
  const [body, setBody] = useState(previous?.body ?? '');
  const [invalid, setInvalid] = useState<{ field: 'to' | 'cc'; message: string }>();
  const errorId = useId();

  const method = config?.email.find((item) => item.id === methodId) ?? config?.email[0];

  const { busy, error, onSubmit } = useSubmit(async () => {
    const recipients = { to: splitAddresses(to), cc: splitAddresses(cc) };
    for (const field of ['to', 'cc'] as const) {
      const message = field === 'to' && !recipients.to.length
        ? 'Add at least one recipient.'
        : addressError(recipients[field], method!.allowed_domains);
      if (message) return setInvalid({ field, message });
    }
    setInvalid(undefined);
    const token = method!.id === 'graph' ? await signIn!.token(method!.scopes!) : undefined;
    onSend({ channel: 'email', method: method!.id, ...recipients, subject, body }, token);
  });

  if (!config) return <DialogNotice title="Send by email" message={configError || 'Loading…'} onClose={onClose} />;
  if (!method) {
    return <DialogNotice title="Send by email" onClose={onClose}
      message="Email is not set up on this server. An administrator can enable Microsoft 365 or SMTP; see the README." />;
  }

  const fieldProps = (field: 'to' | 'cc', set: (value: string) => void) => ({
    'aria-invalid': invalid?.field === field,
    'aria-describedby': invalid?.field === field ? errorId : undefined,
    onChange: (e: ChangeEvent<HTMLInputElement>) => {
      set(e.target.value);
      if (invalid?.field === field) setInvalid(undefined);
    },
  });
  const failure = (method.id === 'graph' && signInError) || error;

  return (
    <ShareDialog title="Send by email" onClose={onClose}>
      <form className="modal-body share-form" onSubmit={onSubmit} noValidate>
        {config.email.length > 1 && (
          <label><span>Send from</span>
            <select className="select" value={method.id} onChange={(e) => setMethodId(e.target.value as EmailMethod['id'])}>
              {config.email.map((item) => <option key={item.id} value={item.id}>{METHOD_LABEL(item)}</option>)}
            </select>
          </label>
        )}
        <label><span>To (separate addresses with commas)</span>
          <input className="input" data-autofocus required value={to} placeholder="name@company.com" {...fieldProps('to', setTo)} />
        </label>
        <label><span>Cc (optional)</span>
          <input className="input" value={cc} {...fieldProps('cc', setCc)} />
        </label>
        {invalid && <p className="share-error" id={errorId} role="alert">{invalid.message}</p>}
        <label><span>Subject</span>
          <input className="input" value={subject} maxLength={255} onChange={(e) => setSubject(e.target.value)} />
        </label>
        <label><span>Message (optional, plain text)</span>
          <textarea className="input" rows={4} value={body} maxLength={20000} onChange={(e) => setBody(e.target.value)} />
        </label>
        <p className="share-hint">
          Attaches {fileName}.{' '}
          {method.id === 'smtp'
            ? `Sent by the server from ${method.sender}.`
            : signIn?.account ? `Sent as ${signIn.account}.` : 'You will be asked to sign in with your Microsoft account.'}
        </p>
        {failure && <p className="share-error" role="alert">{failure}</p>}
        <div className="share-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || (method.id === 'graph' && !signIn)}>
            {busy ? 'Signing in…' : 'Send'}
          </button>
        </div>
      </form>
    </ShareDialog>
  );
}
