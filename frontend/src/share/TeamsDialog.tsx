import { useState } from 'react';
import { useGraphSignIn } from './auth';
import type { TeamsDestination } from './api';
import { DialogNotice, ShareDialog, useDeliveryConfig, useSubmit, type ShareDialogProps } from './ShareDialog';

const KIND_LABEL: Record<TeamsDestination['kind'], string> = { channel: 'Channel', chat: 'Chat', webhook: 'Link card' };

export function TeamsDialog({ fileName, draft, onSend, onClose }: ShareDialogProps) {
  const previous = draft?.channel === 'teams' ? draft : undefined;
  const { config, error: configError } = useDeliveryConfig();
  const { signIn, error: signInError } = useGraphSignIn(config?.graph);
  const [name, setName] = useState(previous?.destination);
  const [message, setMessage] = useState(previous?.message ?? '');

  const destination = config?.teams.find((item) => item.name === name) ?? config?.teams[0];
  const needsSignIn = Boolean(destination && destination.kind !== 'webhook');

  const { busy, error, onSubmit } = useSubmit(async () => {
    const token = needsSignIn ? await signIn!.token(destination!.scopes) : undefined;
    onSend({ channel: 'teams', destination: destination!.name, message }, token);
  });

  if (!config) return <DialogNotice title="Send to Teams" message={configError || 'Loading…'} onClose={onClose} />;
  if (!destination) {
    return <DialogNotice title="Send to Teams" onClose={onClose}
      message="No Teams destination is set up on this server. An administrator can add channels, chats or webhooks; see the README." />;
  }

  const failure = (needsSignIn && signInError) || error;

  return (
    <ShareDialog title="Send to Teams" onClose={onClose}>
      <form className="modal-body share-form" onSubmit={onSubmit}>
        <label><span>Destination</span>
          <select className="select" data-autofocus value={destination.name} onChange={(e) => setName(e.target.value)}>
            {config.teams.map((item) => <option key={item.name} value={item.name}>{item.name} ({KIND_LABEL[item.kind]})</option>)}
          </select>
        </label>
        <label><span>Message (optional, plain text)</span>
          <textarea className="input" rows={3} value={message} maxLength={4000} onChange={(e) => setMessage(e.target.value)} />
        </label>
        <p className="share-hint">
          {needsSignIn
            ? `Attaches ${fileName}. ${signIn?.account ? `Posted as ${signIn.account}.` : 'You will be asked to sign in with your Microsoft account.'}`
            : `Posts a card with a download link that works for ${config.link_days} day${config.link_days === 1 ? '' : 's'}. Anyone with the link can download the report.`}
        </p>
        {failure && <p className="share-error" role="alert">{failure}</p>}
        <div className="share-actions">
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy || (needsSignIn && !signIn)}>
            {busy ? 'Signing in…' : 'Send'}
          </button>
        </div>
      </form>
    </ShareDialog>
  );
}
