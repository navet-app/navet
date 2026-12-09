import { downloadDashboardConfig } from '@navet/app/utils/dashboard-config';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;
const originalCanShare = Object.getOwnPropertyDescriptor(navigator, 'canShare');
const originalShare = Object.getOwnPropertyDescriptor(navigator, 'share');

function stubWebShare(share: Navigator['share'] | undefined) {
  Object.defineProperty(navigator, 'canShare', {
    configurable: true,
    value: share ? () => true : undefined,
  });
  Object.defineProperty(navigator, 'share', {
    configurable: true,
    value: share,
  });
}

function restoreNavigatorProperty(
  name: 'canShare' | 'share',
  descriptor: PropertyDescriptor | undefined
) {
  if (descriptor) {
    Object.defineProperty(navigator, name, descriptor);
    return;
  }
  Reflect.deleteProperty(navigator, name);
}

describe('downloadDashboardConfig', () => {
  const clickAnchor = vi.fn();

  beforeEach(() => {
    localStorage.clear();
    vi.useFakeTimers();
    clickAnchor.mockReset();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(clickAnchor);
    URL.createObjectURL = vi.fn(() => 'blob:dashboard-config');
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    vi.runOnlyPendingTimers();
    vi.useRealTimers();
    vi.restoreAllMocks();
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    restoreNavigatorProperty('canShare', originalCanShare);
    restoreNavigatorProperty('share', originalShare);
  });

  it('downloads the file when the Web Share API is unavailable', async () => {
    stubWebShare(undefined);

    await expect(downloadDashboardConfig()).resolves.toBe('downloaded');

    expect(clickAnchor).toHaveBeenCalledTimes(1);
  });

  it('shares the file without downloading it when sharing succeeds', async () => {
    stubWebShare(vi.fn().mockResolvedValue(undefined));

    await expect(downloadDashboardConfig()).resolves.toBe('shared');

    expect(clickAnchor).not.toHaveBeenCalled();
  });

  it('downloads the file when the browser refuses to share it', async () => {
    const share = vi
      .fn()
      .mockRejectedValue(new DOMException('Permission denied', 'NotAllowedError'));
    stubWebShare(share);

    await expect(downloadDashboardConfig()).resolves.toBe('downloaded');

    expect(share).toHaveBeenCalledTimes(1);
    expect(clickAnchor).toHaveBeenCalledTimes(1);
  });

  it('does not download the file when the user dismisses the share sheet', async () => {
    stubWebShare(vi.fn().mockRejectedValue(new DOMException('Share canceled', 'AbortError')));

    await expect(downloadDashboardConfig()).rejects.toMatchObject({ name: 'AbortError' });

    expect(clickAnchor).not.toHaveBeenCalled();
  });
});
