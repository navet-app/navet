import { integrationStore } from '@navet/app/stores/integration-store';
import { renderWithProviders } from '@navet/app/test/render';
import { resetAppStores } from '@navet/app/test/store-reset';
import type { NavetEntity } from '@navet/core/types';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ClimateGroupSetpointControl } from './climate-group-setpoint-control';

const { setTargetTemperatureMock, toastErrorMock } = vi.hoisted(() => ({
  setTargetTemperatureMock: vi.fn(),
  toastErrorMock: vi.fn(),
}));

vi.mock('@navet/app/services/integration-climate-feature.service', () => ({
  integrationClimateFeatureService: { setTargetTemperature: setTargetTemperatureMock },
}));

vi.mock('sonner', () => ({
  toast: { error: toastErrorMock },
}));

function thermostat(
  id: string,
  name: string,
  temperature: number,
  overrides: Partial<NavetEntity> = {}
): NavetEntity {
  return {
    id: `home_assistant:${id}`,
    canonicalId: `home_assistant:${id}`,
    providerId: 'home_assistant',
    externalId: id,
    type: 'climate',
    name,
    room: 'Living room',
    primaryState: 'heat',
    availability: 'available',
    capabilities: ['temperature_setpoint'],
    attributes: {
      temperature,
      temperatureUnit: 'celsius',
      minTemperature: 7,
      maxTemperature: 30,
      temperatureStep: 0.5,
      mode: 'heat',
      serviceDomain: 'climate',
    },
    ...overrides,
  };
}

function seedThermostats(entities: NavetEntity[]) {
  integrationStore.setState({
    ...integrationStore.getState(),
    currentProviderId: 'home_assistant',
    providerEntitiesByProviderId: {
      ...integrationStore.getState().providerEntitiesByProviderId,
      home_assistant: Object.fromEntries(entities.map((entity) => [entity.canonicalId, entity])),
    },
    providerEntityLookupByProviderId: {
      ...integrationStore.getState().providerEntityLookupByProviderId,
      home_assistant: Object.fromEntries(
        entities.flatMap((entity) => [
          [entity.externalId, entity.canonicalId],
          [entity.canonicalId, entity.canonicalId],
        ])
      ),
    },
  });
}

function renderControl(entities: NavetEntity[]) {
  seedThermostats(entities);
  return renderWithProviders(
    <ClimateGroupSetpointControl
      thermostatIds={entities.map((entity) => entity.externalId)}
      temperatureUnit="celsius"
      isEditMode={false}
    />
  );
}

function sentTargets() {
  return setTargetTemperatureMock.mock.calls.map(([entityId, update]) => [
    entityId,
    update.temperature,
  ]);
}

describe('ClimateGroupSetpointControl', () => {
  beforeEach(async () => {
    await resetAppStores();
    setTargetTemperatureMock.mockReset();
    setTargetTemperatureMock.mockResolvedValue(undefined);
    toastErrorMock.mockReset();
  });

  it('given two thermostats at 20 and 22 °C, then the control shows 20–22 °C', () => {
    renderControl([
      thermostat('climate.living', 'Living room', 20),
      thermostat('climate.dining', 'Dining room', 22),
    ]);

    expect(screen.getByRole('status')).toHaveTextContent(/^20–22\s?°C$/);
  });

  it('given thermostats at 20 and 22 °C, when + is pressed, then both receive 21.5 °C', async () => {
    renderControl([
      thermostat('climate.living', 'Living room', 20),
      thermostat('climate.dining', 'Dining room', 22),
    ]);

    fireEvent.click(screen.getByRole('button', { name: /increase temperature/i }));

    await waitFor(() =>
      expect(sentTargets()).toEqual([
        ['climate.living', 21.5],
        ['climate.dining', 21.5],
      ])
    );
  });

  it('given two available thermostats and one unavailable, when the target changes, then only the available two receive it', async () => {
    renderControl([
      thermostat('climate.living', 'Living room', 21),
      thermostat('climate.dining', 'Dining room', 21),
      thermostat('climate.hall', 'Hall', 21, { availability: 'unavailable' }),
    ]);

    fireEvent.click(screen.getByRole('button', { name: /decrease temperature/i }));

    await waitFor(() =>
      expect(sentTargets()).toEqual([
        ['climate.living', 20.5],
        ['climate.dining', 20.5],
      ])
    );
  });

  it('given two available thermostats and one unavailable, then the control reads 2 of 3 thermostats', () => {
    renderControl([
      thermostat('climate.living', 'Living room', 21),
      thermostat('climate.dining', 'Dining room', 21),
      thermostat('climate.hall', 'Hall', 21, { availability: 'unavailable' }),
    ]);

    expect(screen.getByText('2 of 3 thermostats')).toBeInTheDocument();
  });

  it('given a provider rejects the update, then the rest is applied and a warning names the failed thermostat', async () => {
    setTargetTemperatureMock.mockImplementation(async (entityId: string) => {
      if (entityId === 'climate.dining') throw new Error('rejected');
    });
    renderControl([
      thermostat('climate.living', 'Living room', 21),
      thermostat('climate.dining', 'Dining room', 21),
    ]);

    fireEvent.click(screen.getByRole('button', { name: /increase temperature/i }));

    await waitFor(() =>
      expect(toastErrorMock).toHaveBeenCalledWith('Could not update: Dining room')
    );
    expect(sentTargets()).toEqual([
      ['climate.living', 21.5],
      ['climate.dining', 21.5],
    ]);
  });
});
