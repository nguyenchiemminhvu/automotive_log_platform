import { useState, type FormEvent } from 'react';
import { Eye, EyeOff, Plus, Trash2, X } from 'lucide-react';
import { aiApi } from './api';
import { apiKeyFor, isKeyRemembered, saveApiKey } from './storage';
import type { Endpoint, EndpointConfig } from './types';

const NEW_ENDPOINT: EndpointConfig = {
  name: '', base_url: '', model: '', vision: true, verify_tls: true,
  temperature: 0.2, max_tokens: 8192, timeout: 300, system_prompt: '',
};

interface Props {
  endpoints: Endpoint[];
  selectedId: string;
  /** False for share links: they may choose an endpoint and enter their own key only. */
  canManage: boolean;
  onSaved: (endpoint: Endpoint) => void;
  onDeleted: (id: string) => void;
  onClose: () => void;
}

export function EndpointDialog({ endpoints, selectedId, canManage, onSaved, onDeleted, onClose }: Props) {
  const initial = endpoints.find((e) => e.id === selectedId) ?? endpoints[0];
  const [id, setId] = useState(initial?.id ?? '');
  const [form, setForm] = useState<EndpointConfig>(initial ?? NEW_ENDPOINT);
  const [apiKey, setApiKey] = useState(initial ? apiKeyFor(initial) : '');
  const [remember, setRemember] = useState(initial ? isKeyRemembered(initial.id) : true);
  const [showKey, setShowKey] = useState(false);
  const [models, setModels] = useState<string[]>([]);
  const [status, setStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const set = <K extends keyof EndpointConfig>(key: K, value: EndpointConfig[K]) => setForm((f) => ({ ...f, [key]: value }));

  const choose = (endpoint?: Endpoint) => {
    setId(endpoint?.id ?? '');
    setForm(endpoint ?? NEW_ENDPOINT);
    setApiKey(endpoint ? apiKeyFor(endpoint) : '');
    setRemember(endpoint ? isKeyRemembered(endpoint.id) : true);
    setModels([]);
    setStatus(null);
  };

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setStatus(null);
    try {
      await action();
    } catch (err) {
      setStatus({ ok: false, text: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };

  const test = () => run(async () => {
    const result = await aiApi.test(form.base_url, apiKey, form.verify_tls);
    setModels(result.models);
    if (!form.model && result.models.length) set('model', result.models[0]);
    setStatus({ ok: true, text: `Connected to ${result.base_url} · ${result.models.length} model(s)` });
  });

  const save = (event: FormEvent) => {
    event.preventDefault();
    run(async () => {
      const name = form.name.trim() || form.model;
      const endpoint = canManage
        ? await aiApi.saveEndpoint(id || null, { ...form, name })
        : endpoints.find((e) => e.id === id)!;
      saveApiKey(endpoint, apiKey, remember);
      onSaved(endpoint);
    });
  };

  const remove = () => {
    if (!window.confirm(`Delete the shared endpoint "${form.name}" for everyone?`)) return;
    run(async () => {
      await aiApi.deleteEndpoint(id);
      onDeleted(id);
      choose(endpoints.find((e) => e.id !== id));
    });
  };

  return (
    <div className="modal-backdrop">
      <form className="modal modal-sm" onSubmit={save} role="dialog" aria-modal="true" aria-label="LLM connection">
        <div className="modal-head">
          <b>LLM connection</b>
          <button type="button" className="btn btn-icon" aria-label="Close" onClick={onClose}><X size={12} /></button>
        </div>
        <div className="modal-body ai-form">
          <div className="ai-field"><span>Saved</span>
            <div className="ai-row">
              <select className="select" aria-label="Saved endpoint" value={id} onChange={(e) => choose(endpoints.find((x) => x.id === e.target.value))}>
                {canManage && <option value="">New endpoint</option>}
                {endpoints.map((e) => <option key={e.id} value={e.id}>{e.name} ({e.base_url})</option>)}
              </select>
              {canManage && <button type="button" className="btn btn-icon" title="New endpoint" onClick={() => choose()}><Plus size={12} /></button>}
              {canManage && <button type="button" className="btn btn-icon btn-danger" title="Delete endpoint" disabled={!id || busy} onClick={remove}><Trash2 size={12} /></button>}
            </div>
          </div>
          <fieldset disabled={!canManage}>
            <label><span>Name</span>
              <input className="input" value={form.name} maxLength={100} placeholder="Lab vLLM" onChange={(e) => set('name', e.target.value)} />
            </label>
            <label><span>Endpoint</span>
              <input className="input" required value={form.base_url} placeholder="10.0.0.5:1234 or https://host/v1"
                onChange={(e) => set('base_url', e.target.value)} />
            </label>
          </fieldset>
          <div className="ai-field"><span>API key</span>
            <div className="ai-row">
              <input className="input" aria-label="API key" type={showKey ? 'text' : 'password'} value={apiKey} autoComplete="off"
                placeholder="Leave empty if not required" onChange={(e) => setApiKey(e.target.value)} />
              <button type="button" className="btn btn-icon" aria-label={showKey ? 'Hide key' : 'Show key'} onClick={() => setShowKey(!showKey)}>
                {showKey ? <EyeOff size={12} /> : <Eye size={12} />}
              </button>
            </div>
          </div>
          <label className="ai-check"><input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
            Remember the key in this browser
          </label>
          <fieldset disabled={!canManage}>
            <label><span>Model</span>
              <input className="input" required list="ai-models" value={form.model} placeholder="Model ID"
                onChange={(e) => set('model', e.target.value)} />
              <datalist id="ai-models">{models.map((m) => <option key={m} value={m} />)}</datalist>
            </label>
            <label className="ai-check"><input type="checkbox" checked={form.vision} onChange={(e) => set('vision', e.target.checked)} />
              Model accepts images
            </label>
            <label className="ai-check"><input type="checkbox" checked={form.verify_tls} onChange={(e) => set('verify_tls', e.target.checked)} />
              Verify TLS certificate
            </label>
            <details>
              <summary>Advanced</summary>
              <div className="ai-grid">
                <label><span>Temperature</span>
                  <input className="input" type="number" min={0} max={2} step={0.1} required value={form.temperature} onChange={(e) => set('temperature', Number(e.target.value))} />
                </label>
                <label><span>Max output tokens</span>
                  <input className="input" type="number" min={1} max={1000000} required value={form.max_tokens} onChange={(e) => set('max_tokens', Number(e.target.value))} />
                </label>
                <label><span>Timeout (s)</span>
                  <input className="input" type="number" min={10} max={3600} required value={form.timeout} onChange={(e) => set('timeout', Number(e.target.value))} />
                </label>
              </div>
              <label><span>System prompt</span>
                <textarea className="input" rows={4} value={form.system_prompt} placeholder="Leave empty for the built-in automotive log prompt"
                  onChange={(e) => set('system_prompt', e.target.value)} />
              </label>
            </details>
          </fieldset>
          <p className="ai-hint">
            Endpoints are shared with the team. API keys are not saved on the server.
            {apiKey && !form.base_url.startsWith('https://') && ' Over plain HTTP the key travels unencrypted.'}
          </p>
          {status && <p className={status.ok ? 'ai-ok' : 'ai-error'} role="status">{status.text}</p>}
          <div className="ai-actions">
            <button type="button" className="btn" disabled={busy || !form.base_url} onClick={test}>Test &amp; list models</button>
            <span className="topbar-spacer" />
            <button type="button" className="btn" onClick={onClose}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={busy || (!canManage && !id)}>Save &amp; use</button>
          </div>
        </div>
      </form>
    </div>
  );
}
