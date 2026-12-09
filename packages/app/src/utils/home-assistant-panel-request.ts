import { getProviderRuntimeRegistration } from '@navet/app/provider-runtime-registry';
import { isHomeAssistantPanelMode } from '@navet/app/runtime/app-mode';

const SIGNED_REQUEST_EXPIRY_SECONDS = 30;

export async function authorizeHomeAssistantPanelRequest(requestUrl: string): Promise<string> {
  if (!isHomeAssistantPanelMode()) {
    return requestUrl;
  }

  const url = new URL(requestUrl);
  const signedPath = await getProviderRuntimeRegistration('home_assistant').signPath?.(
    `${url.pathname}${url.search}`,
    SIGNED_REQUEST_EXPIRY_SECONDS
  );
  // Home Assistant returns a partly decoded query, so only its signature is safe to reuse.
  const signature = signedPath?.match(/[?&]authSig=([^&#]+)$/)?.[1];
  if (!signature) {
    throw new Error('Unable to authorize the Home Assistant request');
  }

  url.searchParams.set('authSig', signature);
  return url.toString();
}
