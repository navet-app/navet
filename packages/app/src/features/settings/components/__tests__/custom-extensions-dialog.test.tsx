import { useSettingsStore } from '@navet/app/stores/settings-store';
import { renderWithProviders } from '@navet/app/test/render';
import { resetAppStores } from '@navet/app/test/store-reset';
import { cleanup, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CustomExtensionsDialog } from '../custom-extensions-dialog';

function renderDialog() {
  renderWithProviders(<CustomExtensionsDialog isOpen mode="sidebar" onOpenChange={vi.fn()} />);
}

const getNameInput = () => screen.getByLabelText('Sidebar action label');
const getTypeSelect = () => screen.getByLabelText('Sidebar action target');
const getSectionSelect = () => screen.getByLabelText('Sidebar action section');
const getUrlInput = () => screen.getByLabelText('Sidebar action URL');
const getAddButton = () => screen.getByRole('button', { name: 'Add sidebar action' });

function change(element: HTMLElement, value: string) {
  fireEvent.change(element, { target: { value } });
}

describe('CustomExtensionsDialog', () => {
  beforeEach(async () => {
    await resetAppStores();
  });

  afterEach(() => {
    cleanup();
  });

  it('stays open with iframe selected when the type changes after a name is typed', () => {
    renderDialog();

    change(getNameInput(), 'Clima');
    change(getTypeSelect(), 'iframe');

    expect(getTypeSelect()).toHaveValue('iframe');
  });

  it('stores an iframe action with the entered URL when it is saved', () => {
    renderDialog();

    change(getNameInput(), 'Clima');
    change(getTypeSelect(), 'iframe');
    change(getUrlInput(), 'https://example.com/clima');
    fireEvent.click(getAddButton());

    expect(useSettingsStore.getState().customSidebarActions).toEqual([
      expect.objectContaining({
        label: 'Clima',
        targetType: 'iframe',
        targetUrl: 'https://example.com/clima',
      }),
    ]);
  });

  it('selects another section when the type is section', () => {
    renderDialog();

    change(getTypeSelect(), 'section');
    change(getSectionSelect(), 'energy');

    expect(getSectionSelect()).toHaveValue('energy');
  });

  it('shows an error and keeps saving disabled when the iframe URL is invalid', () => {
    renderDialog();

    change(getNameInput(), 'Clima');
    change(getTypeSelect(), 'iframe');
    change(getUrlInput(), 'javascript:alert(1)');

    expect(screen.getByText('Enter a valid link.')).toBeInTheDocument();
    expect(getAddButton()).toBeDisabled();
  });
});
