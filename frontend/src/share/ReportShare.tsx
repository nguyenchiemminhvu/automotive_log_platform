import { useRef, useState } from 'react';
import { downloadBlob } from '../download';
import { reportFileName } from '../report';
import { deliveryApi, type DeliveryRequest } from './api';
import { ReportMenu } from './ReportMenu';
import type { SendTarget } from './targets';
import './share.css';

interface Props {
  sessionId: string;
  sessionName: string;
  viewOnly: boolean;
  disabled: boolean;
  /** Why a report cannot be built yet, if it cannot. */
  blocker: () => string | null;
  build: () => Promise<{ file: File; warning: string }>;
  notify: (message: string) => void;
}

const reason = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** The topbar's Report menu: download the session report, or send it somewhere. */
export function ReportShare({ sessionId, sessionName, viewOnly, disabled, blocker, build, notify }: Props) {
  const [busy, setBusy] = useState<string | null>(null);
  const [target, setTarget] = useState<SendTarget>();
  const drafts = useRef<Record<string, DeliveryRequest>>({});
  // A sign-in that finishes after its dialog was closed must not send anything.
  const opening = useRef(0);

  const openDialog = (next?: SendTarget) => {
    const blocked = next ? blocker() : null;
    if (blocked) return notify(blocked);
    opening.current += 1;
    setTarget(next);
  };

  const download = async () => {
    const blocked = blocker();
    if (blocked) return notify(blocked);
    setBusy('download');
    try {
      const { file, warning } = await build();
      downloadBlob(file, file.name);
      notify(warning ? `HTML report downloaded ${warning}` : 'HTML report downloaded');
    } catch (error) {
      notify(reason(error));
    } finally {
      setBusy(null);
    }
  };

  const send = async (id: string, delivery: DeliveryRequest, graphToken?: string) => {
    drafts.current[id] = delivery;
    openDialog(undefined);
    setBusy(id);
    try {
      const { file, warning } = await build();
      const { job_id } = await deliveryApi.send(sessionId, delivery, file, graphToken);
      notify('Report queued for sending…');
      const job = await deliveryApi.wait(job_id);
      if (job.status === 'done') {
        delete drafts.current[id];
        notify(warning ? `${job.message} ${warning}` : job.message);
      } else if (job.status === 'error') notify(`Sending failed: ${job.message}`);
      else if (job.status === 'cancelled') notify('Sending was cancelled');
      else notify('Still sending. Check the audit trail for the result.');
    } catch (error) {
      notify(`Sending failed: ${reason(error)}`);
    } finally {
      setBusy(null);
    }
  };

  const attempt = opening.current;

  return (
    <>
      <ReportMenu busy={busy} disabled={disabled && !busy} onDownload={download} onSend={openDialog}
        sendBlocked={viewOnly ? 'View-only share links cannot send reports' : undefined} />
      <span className="sr-only" role="status">
        {busy === 'download' ? 'Preparing the report' : busy ? 'Sending the report' : ''}
      </span>
      {target && (
        <target.Dialog sessionName={sessionName} fileName={reportFileName(sessionName, 'report')}
          draft={drafts.current[target.id]} onClose={() => openDialog(undefined)}
          onSend={(delivery, graphToken) => {
            if (opening.current === attempt) send(target.id, delivery, graphToken);
          }} />
      )}
    </>
  );
}
