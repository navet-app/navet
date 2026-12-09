import { createEmptyDeviceCollection } from '@navet/app/core/navet-device-collections';
import type { PlatformStatisticsHistoryPoint } from '@navet/app/platform/provider-feature-models';
import { integrationStore } from '@navet/app/stores/integration-store';
import { renderHookWithProviders, renderWithProviders } from '@navet/app/test/render';
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { HistoryChartWidgetData } from '../history-chart-data';
import { HistoryChartWidget } from '../history-chart-widget';
import { useHistoryChartData } from '../use-history-chart-data';

const { getProviderRuntimeRegistrationMock, getStatisticsHistoryMock } = vi.hoisted(() => ({
  getProviderRuntimeRegistrationMock: vi.fn(),
  getStatisticsHistoryMock: vi.fn(),
}));

vi.mock('@navet/app/provider-runtime-registry', () => ({
  getProviderRuntimeRegistration: getProviderRuntimeRegistrationMock,
}));

const LIVING_ROOM_ID = 'home_assistant:sensor.living_room_temperature';
const HOMEY_SENSOR_ID = 'homey:thermostat-1#measure_temperature';
const HOUR_MS = 60 * 60 * 1000;
const DAY_MS = 24 * HOUR_MS;

function hourlyRows(count: number): PlatformStatisticsHistoryPoint[] {
  const firstStartMs = Date.parse('2026-12-03T00:00:00Z');
  return Array.from({ length: count }, (_, index) => ({
    startMs: firstStartMs + index * HOUR_MS,
    endMs: firstStartMs + (index + 1) * HOUR_MS,
    mean: 20 + (index % 6) * 0.5,
    min: 19.5,
    max: 23,
  })).reverse();
}

function StatefulWidget({ initialData }: { initialData?: HistoryChartWidgetData }) {
  const [data, setData] = useState<HistoryChartWidgetData | undefined>(initialData);
  return (
    <>
      <HistoryChartWidget
        data={data}
        onUpdate={(update) => setData((current) => ({ ...current, ...update }))}
        openSettingsRequestKey={1}
      />
      <output data-testid="saved-data">{JSON.stringify(data ?? {})}</output>
    </>
  );
}

describe('HistoryChartWidget', () => {
  const previousIntegrationState = integrationStore.getState();

  beforeEach(() => {
    getStatisticsHistoryMock.mockReset();
    getProviderRuntimeRegistrationMock.mockImplementation((providerId: string) => ({
      historyFeatureService:
        providerId === 'home_assistant'
          ? {
              getMessageClient: () => null,
              supportsStatisticsHistory: (entityId: string) => entityId.startsWith('sensor.'),
              getStatisticsHistory: getStatisticsHistoryMock,
            }
          : { getMessageClient: () => null, getEntityHistory: vi.fn() },
    }));
  });

  afterEach(() => {
    cleanup();
    integrationStore.setState(previousIntegrationState, true);
  });

  it('draws one point per hour in time order for the last 24 hours', async () => {
    getStatisticsHistoryMock.mockResolvedValue({
      'sensor.living_room_temperature': hourlyRows(24),
    });

    const { result } = renderHookWithProviders(() => useHistoryChartData(LIVING_ROOM_ID, '24h'));

    await waitFor(() => expect(result.current.status).toBe('ready'));
    const timestamps = result.current.points.map((point) => point.timestampMs);
    expect(timestamps).toHaveLength(24);
    expect(timestamps).toEqual([...timestamps].sort((left, right) => left - right));
    expect(timestamps[1] - timestamps[0]).toBe(HOUR_MS);

    const request = getStatisticsHistoryMock.mock.calls[0][0];
    expect(request).toMatchObject({
      entityIds: ['sensor.living_room_temperature'],
      period: 'hour',
      types: ['mean'],
    });
    expect(Date.parse(request.endTime) - Date.parse(request.startTime)).toBe(DAY_MS);
  });

  it('asks for daily averages for the last 30 days', async () => {
    getStatisticsHistoryMock.mockResolvedValue({ 'sensor.living_room_temperature': [] });

    renderHookWithProviders(() => useHistoryChartData(LIVING_ROOM_ID, '30d'));

    await waitFor(() => expect(getStatisticsHistoryMock).toHaveBeenCalledTimes(1));
    const request = getStatisticsHistoryMock.mock.calls[0][0];
    expect(request.period).toBe('day');
    expect(Date.parse(request.endTime) - Date.parse(request.startTime)).toBe(30 * DAY_MS);
  });

  it('shows "No history yet" when the sensor has no averages', async () => {
    getStatisticsHistoryMock.mockResolvedValue({
      'sensor.living_room_temperature': [
        { startMs: 1, endMs: 2, sum: 1520.4, state: 1520.4 },
        { startMs: 2, endMs: 3, sum: 1521.1, state: 1521.1 },
      ],
    });

    renderWithProviders(<HistoryChartWidget data={{ entityId: LIVING_ROOM_ID }} />);

    expect(await screen.findByText('No history yet')).toBeInTheDocument();
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
  });

  it('shows the failed state, not an empty chart, when the request fails', async () => {
    getStatisticsHistoryMock.mockRejectedValue(new Error('recorder unavailable'));

    renderWithProviders(<HistoryChartWidget data={{ entityId: LIVING_ROOM_ID }} />);

    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t load history');
    expect(screen.queryByText('No history yet')).not.toBeInTheDocument();
  });

  it('says history is unavailable and makes no request for a provider without averages', () => {
    renderWithProviders(<HistoryChartWidget data={{ entityId: HOMEY_SENSOR_ID }} />);

    expect(screen.getByText('History isn’t available for this sensor.')).toBeInTheDocument();
    expect(getStatisticsHistoryMock).not.toHaveBeenCalled();
  });

  it('asks you to choose a sensor when none is picked', () => {
    renderWithProviders(<HistoryChartWidget />);

    expect(screen.getByText('Choose a sensor to see its history.')).toBeInTheDocument();
    expect(getStatisticsHistoryMock).not.toHaveBeenCalled();
  });

  it('saves the sensor and range picked in the settings dialog', async () => {
    getStatisticsHistoryMock.mockResolvedValue({ 'sensor.kitchen_temperature': [] });
    integrationStore.setState({
      ...integrationStore.getState(),
      currentProviderId: 'home_assistant',
      providerDeviceCollectionsByProviderId: {
        ...integrationStore.getState().providerDeviceCollectionsByProviderId,
        home_assistant: {
          ...createEmptyDeviceCollection(),
          sensors: [
            {
              id: 'home_assistant:sensor.kitchen_temperature',
              canonicalId: 'home_assistant:sensor.kitchen_temperature',
              nativeId: 'sensor.kitchen_temperature',
              providerId: 'home_assistant',
              name: 'Kitchen Temperature',
              room: 'Kitchen',
              size: 'small',
              value: '22.1',
              unit: '°C',
              deviceClass: 'temperature',
            },
          ],
        },
      },
    });

    renderWithProviders(<StatefulWidget />);

    fireEvent.click(await screen.findByRole('radio', { name: /Kitchen Temperature/ }));
    fireEvent.click(screen.getByRole('radio', { name: 'Last 7 days' }));

    await waitFor(() =>
      expect(JSON.parse(screen.getByTestId('saved-data').textContent ?? '{}')).toEqual({
        entityId: 'home_assistant:sensor.kitchen_temperature',
        range: '7d',
      })
    );
  });
});
