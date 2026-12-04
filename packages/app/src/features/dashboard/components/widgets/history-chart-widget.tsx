import type { CardSize } from '@navet/app/components/shared/card-size-selector';
import { useTheme } from '@navet/app/hooks';
import { supportsIntegrationStatisticsHistory } from '@navet/app/services/integration-history.service';
import { settingsSelectors } from '@navet/app/stores/selectors';
import { useSettingsStore } from '@navet/app/stores/settings-store';
import { memo, useEffect, useMemo, useState } from 'react';
import { HistoryChartCardView } from './history-chart-card-view';
import { type HistoryChartWidgetData, resolveHistoryChartRange } from './history-chart-data';
import { HistoryChartSettingsDialog } from './history-chart-settings-dialog';
import { useHistoryChartData } from './use-history-chart-data';
import { useProviderInfoWidgetData } from './use-provider-info-widget-data';

interface HistoryChartWidgetProps {
  size?: CardSize;
  data?: HistoryChartWidgetData;
  onUpdate?: (data: HistoryChartWidgetData) => void;
  openSettingsRequestKey?: number;
}

function isNumericReading(value: string) {
  return value.trim() !== '' && Number.isFinite(Number(value));
}

export const HistoryChartWidget = memo(function HistoryChartWidget({
  size = 'medium',
  data,
  onUpdate,
  openSettingsRequestKey = 0,
}: HistoryChartWidgetProps) {
  const { theme, accentColor } = useTheme();
  const use24HourTime = useSettingsStore(settingsSelectors.use24HourTime);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  const entityId =
    typeof data?.entityId === 'string' && data.entityId.trim() ? data.entityId : undefined;
  const range = resolveHistoryChartRange(data?.range);
  const selectedEntityIds = useMemo(() => (entityId ? [entityId] : []), [entityId]);
  const { availableSensors, currentSensors } = useProviderInfoWidgetData(selectedEntityIds, {
    includeAvailableSensors: isSettingsOpen,
    use24HourTime,
  });
  const history = useHistoryChartData(entityId, range);
  const sensor = currentSensors[0];
  const canEdit = Boolean(onUpdate);
  const sensorOptions = useMemo(
    () =>
      availableSensors.filter(
        (option) =>
          isNumericReading(option.value) && supportsIntegrationStatisticsHistory(option.id)
      ),
    [availableSensors]
  );

  useEffect(() => {
    if (openSettingsRequestKey > 0 && canEdit) {
      setIsSettingsOpen(true);
    }
  }, [canEdit, openSettingsRequestKey]);

  const openSettings = canEdit ? () => setIsSettingsOpen(true) : undefined;
  const view = (
    <HistoryChartCardView
      size={size}
      status={history.status}
      title={sensor?.label ?? entityId}
      value={sensor ? (sensor.unit ? `${sensor.value} ${sensor.unit}` : sensor.value) : undefined}
      range={range}
      points={history.points}
      accentColor={accentColor}
      onChooseSensor={openSettings}
    />
  );
  const showsEmptyState = history.status === 'idle' || history.status === 'unsupported';

  return (
    <>
      {openSettings && !showsEmptyState ? (
        <button
          type="button"
          className="h-full w-full cursor-pointer text-left"
          onClick={openSettings}
        >
          {view}
        </button>
      ) : (
        view
      )}

      {canEdit ? (
        <HistoryChartSettingsDialog
          isOpen={isSettingsOpen}
          onOpenChange={setIsSettingsOpen}
          theme={theme}
          accentColor={accentColor}
          sensors={sensorOptions}
          selectedEntityId={entityId}
          range={range}
          onSensorChange={(nextEntityId) => onUpdate?.({ entityId: nextEntityId })}
          onRangeChange={(nextRange) => onUpdate?.({ range: nextRange })}
        />
      ) : null}
    </>
  );
});
