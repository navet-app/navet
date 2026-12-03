import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchUrlProviderItems, getRSSProxyRequestUrl } from '../rss-feed-fetcher';
import type { RSSProvider } from '../types';

const mocks = vi.hoisted(() => ({ panelMode: vi.fn(), signPath: vi.fn() }));

vi.mock('@navet/app/runtime/app-mode', () => ({ isHomeAssistantPanelMode: mocks.panelMode }));
vi.mock('@navet/app/provider-runtime-registry', () => ({
  getProviderRuntimeRegistration: () => ({ signPath: mocks.signPath }),
}));

const provider: RSSProvider = {
  id: 'feed',
  name: 'Feed',
  type: 'url',
  feedUrl: 'https://feeds.example.com/a%20b?x=1&y=2#top',
};

const load = () => fetchUrlProviderItems(provider, 'Recently', () => '');

describe('fetchUrlProviderItems', () => {
  beforeEach(() => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('<rss version="2.0"><channel></channel></rss>')
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    mocks.panelMode.mockReset();
    mocks.signPath.mockReset();
  });

  it('loads a feed with a signed link in the panel', async () => {
    mocks.panelMode.mockReturnValue(true);
    mocks.signPath.mockResolvedValue(
      '/__navet_rss_proxy__?url=https://feeds.example.com/a%20b?x%3D1%26y%3D2#top&authSig=aa.bb-c.dd_e'
    );

    await load();

    const requested = new URL(String(vi.mocked(fetch).mock.calls[0]?.[0]));
    expect(requested.searchParams.get('url')).toBe(provider.feedUrl);
    expect(requested.searchParams.get('authSig')).toBe('aa.bb-c.dd_e');
  });

  it('sends no request when signing fails in the panel', async () => {
    mocks.panelMode.mockReturnValue(true);
    mocks.signPath.mockRejectedValue(new Error('not connected'));

    await expect(load()).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('sends no request when the signed link has no signature', async () => {
    mocks.panelMode.mockReturnValue(true);
    mocks.signPath.mockResolvedValue('/__navet_rss_proxy__?url=x');

    await expect(load()).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled();
  });

  it('leaves the request unchanged outside the panel', async () => {
    mocks.panelMode.mockReturnValue(false);

    await load();

    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe(getRSSProxyRequestUrl(provider.feedUrl ?? ''));
    expect(mocks.signPath).not.toHaveBeenCalled();
  });
});
