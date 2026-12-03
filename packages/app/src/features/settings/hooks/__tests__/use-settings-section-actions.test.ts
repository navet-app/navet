import { renderHook } from '@testing-library/react';
import { toast } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useSettingsSectionActions } from '../use-settings-section-actions';

vi.mock('@navet/app/hooks/use-logout', () => ({ useLogout: () => vi.fn() }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;
const originalCanShare = Object.getOwnPropertyDescriptor(navigator, 'canShare');
const originalShare = Object.getOwnPropertyDescriptor(navigator, 'share');

function stubWebShare(share: Navigator['share'], canShare = true) {
  Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => canShare });
  Object.defineProperty(navigator, 'share', { configurable: true, value: share });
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

function renderActions() {
  return renderHook(() =>
    useSettingsSectionActions({
      t: (key) => key,
      activeProviderId: 'home_assistant',
      setWallpaper: vi.fn(),
      setActiveSection: vi.fn(),
      setCurrentRoom: vi.fn(),
      reopenOnboarding: vi.fn(),
      connectProvider: vi.fn(),
      disconnectProvider: vi.fn(),
    })
  ).result;
}

describe('useSettingsSectionActions dashboard config export', () => {
  const clickAnchor = vi.fn();

  beforeEach(() => {
    localStorage.clear();
    clickAnchor.mockReset();
    vi.mocked(toast.success).mockReset();
    vi.mocked(toast.error).mockReset();
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(clickAnchor);
    URL.createObjectURL = vi.fn(() => 'blob:dashboard-config');
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    restoreNavigatorProperty('canShare', originalCanShare);
    restoreNavigatorProperty('share', originalShare);
  });

  it('ignores another export while the share sheet is open', async () => {
    let completeShare: () => void = () => {};
    const share = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            completeShare = resolve;
          })
      )
      .mockRejectedValue(new DOMException('Share already in progress', 'InvalidStateError'));
    stubWebShare(share);
    const actions = renderActions();

    const firstExport = actions.current.handleExportDashboardConfig();
    await actions.current.handleExportDashboardConfig();
    await vi.waitFor(() => expect(share).toHaveBeenCalled());
    completeShare();
    await firstExport;

    expect(share).toHaveBeenCalledTimes(1);
    expect(clickAnchor).not.toHaveBeenCalled();
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('exports again after the user dismisses the share sheet', async () => {
    const share = vi
      .fn()
      .mockRejectedValueOnce(new DOMException('Share canceled', 'AbortError'))
      .mockResolvedValueOnce(undefined);
    stubWebShare(share);
    const actions = renderActions();

    await actions.current.handleExportDashboardConfig();
    expect(toast.success).not.toHaveBeenCalled();
    await actions.current.handleExportDashboardConfig();

    expect(share).toHaveBeenCalledTimes(2);
    expect(toast.success).toHaveBeenCalledTimes(1);
  });

  it('exports again after an export fails', async () => {
    stubWebShare(vi.fn(), false);
    vi.mocked(URL.createObjectURL).mockImplementationOnce(() => {
      throw new Error('Download failed');
    });
    const actions = renderActions();

    await actions.current.handleExportDashboardConfig();
    expect(toast.error).toHaveBeenCalledTimes(1);
    await actions.current.handleExportDashboardConfig();

    expect(clickAnchor).toHaveBeenCalledTimes(1);
    expect(toast.success).toHaveBeenCalledTimes(1);
  });
});
