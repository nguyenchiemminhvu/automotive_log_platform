import { useEffect, useState } from 'react';
import type { DeliveryConfig } from './api';

type Graph = NonNullable<DeliveryConfig['graph']>;

export interface GraphSignIn {
  /** The signed-in account, if any. */
  account?: string;
  /** May open the Microsoft sign-in window, so call it directly from a click or submit. */
  token: (scopes: string[]) => Promise<string>;
}

// MSAL is loaded on demand so people who never send a report do not download it.
async function createSignIn(graph: Graph): Promise<GraphSignIn> {
  const { PublicClientApplication, InteractionRequiredAuthError } = await import('@azure/msal-browser');
  const client = new PublicClientApplication({
    auth: {
      clientId: graph.client_id,
      authority: `https://login.microsoftonline.com/${encodeURIComponent(graph.tenant_id)}`,
      redirectUri: new URL(`${import.meta.env.BASE_URL}redirect.html`, window.location.origin).href,
    },
    cache: { cacheLocation: 'sessionStorage' },
  });
  await client.initialize();
  return {
    get account() {
      return client.getAllAccounts()[0]?.username;
    },
    async token(scopes) {
      const account = client.getAllAccounts()[0];
      if (account) {
        try {
          return (await client.acquireTokenSilent({ scopes, account })).accessToken;
        } catch (error) {
          if (!(error instanceof InteractionRequiredAuthError)) throw error;
        }
      }
      return (await client.acquireTokenPopup({ scopes, account })).accessToken;
    },
  };
}

let cached: { key: string; signIn: Promise<GraphSignIn> } | undefined;

/** Prepares sign-in ahead of the click, so the browser does not block its pop-up. */
export function useGraphSignIn(graph: Graph | null | undefined) {
  const [signIn, setSignIn] = useState<GraphSignIn>();
  const [error, setError] = useState('');
  const tenant = graph?.tenant_id;
  const client = graph?.client_id;

  useEffect(() => {
    if (!tenant || !client) return;
    let active = true;
    const key = `${tenant}/${client}`;
    if (cached?.key !== key) cached = { key, signIn: createSignIn({ tenant_id: tenant, client_id: client }) };
    cached.signIn.then(
      (value) => { if (active) setSignIn(value); },
      (err: unknown) => {
        cached = undefined;
        if (active) setError(`Microsoft sign-in is unavailable: ${err instanceof Error ? err.message : String(err)}`);
      },
    );
    return () => { active = false; };
  }, [tenant, client]);

  return { signIn, error };
}
