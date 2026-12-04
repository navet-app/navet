import {
  CardDialogSection,
  SelectableRadioList,
  SelectableRadioRow,
} from '@navet/app/components/patterns';
import { BaseCardDialogWithState, Input } from '@navet/app/components/primitives';
import { getThemeSurfaceTokens } from '@navet/app/components/shared/theme/theme-surface-tokens';
import type { AvailableSensor } from '@navet/app/features/sensors/components/sensor-group-settings/types';
import { useI18n } from '@navet/app/hooks';
import type { ThemeType } from '@navet/app/hooks/use-theme';
import { useId, useMemo, useState } from 'react';
import {
  HISTORY_CHART_RANGE_LABEL_KEYS,
  HISTORY_CHART_RANGES,
  type HistoryChartRange,
} from './history-chart-data';

interface HistoryChartSettingsDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  theme: ThemeType;
  accentColor: string;
  sensors: AvailableSensor[];
  selectedEntityId?: string;
  range: HistoryChartRange;
  onSensorChange: (entityId: string) => void;
  onRangeChange: (range: HistoryChartRange) => void;
}

function describeSensor(sensor: AvailableSensor) {
  const reading = sensor.unit ? `${sensor.value} ${sensor.unit}` : sensor.value;
  return sensor.room ? `${reading} · ${sensor.room}` : reading;
}

export function HistoryChartSettingsDialog({
  isOpen,
  onOpenChange,
  theme,
  accentColor,
  sensors,
  selectedEntityId,
  range,
  onSensorChange,
  onRangeChange,
}: HistoryChartSettingsDialogProps) {
  const { t } = useI18n();
  const surface = getThemeSurfaceTokens(theme);
  const rangeGroupName = useId();
  const sensorGroupName = useId();
  const [query, setQuery] = useState('');
  const visibleSensors = useMemo(() => {
    const normalizedQuery = query.trim().toLocaleLowerCase();
    if (!normalizedQuery) return sensors;
    return sensors.filter((sensor) =>
      `${sensor.label} ${sensor.room ?? ''} ${sensor.id}`
        .toLocaleLowerCase()
        .includes(normalizedQuery)
    );
  }, [query, sensors]);

  const controlsTabContent = (
    <>
      <CardDialogSection label={t('widgets.historyChart.settings.range')} className="mb-4">
        <SelectableRadioList aria-label={t('widgets.historyChart.settings.range')}>
          {HISTORY_CHART_RANGES.map((option) => (
            <li key={option}>
              <SelectableRadioRow
                size="compact"
                name={rangeGroupName}
                value={option}
                checked={range === option}
                radioColor={accentColor}
                onValueChange={() => onRangeChange(option)}
                label={t(HISTORY_CHART_RANGE_LABEL_KEYS[option])}
              />
            </li>
          ))}
        </SelectableRadioList>
      </CardDialogSection>

      <CardDialogSection
        label={t('widgets.historyChart.settings.sensor')}
        helperText={t('widgets.historyChart.settings.sensorHelp')}
      >
        {sensors.length === 0 ? (
          <p
            className={`rounded-2xl border px-4 py-4 text-sm ${surface.border} ${surface.textMuted}`}
          >
            {t('widgets.historyChart.settings.noSensors')}
          </p>
        ) : (
          <div className="space-y-3">
            <Input
              value={query}
              onChange={(event) => setQuery(event.currentTarget.value)}
              placeholder={t('widgets.historyChart.settings.search')}
              aria-label={t('widgets.historyChart.settings.search')}
            />
            <SelectableRadioList aria-label={t('widgets.historyChart.settings.sensor')}>
              {visibleSensors.map((sensor) => (
                <li key={sensor.id}>
                  <SelectableRadioRow
                    size="compact"
                    name={sensorGroupName}
                    value={sensor.id}
                    checked={sensor.id === selectedEntityId}
                    radioColor={accentColor}
                    onValueChange={() => onSensorChange(sensor.id)}
                    label={sensor.label}
                    description={describeSensor(sensor)}
                  />
                </li>
              ))}
            </SelectableRadioList>
          </div>
        )}
      </CardDialogSection>
    </>
  );

  return (
    <BaseCardDialogWithState
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      title={t('widgets.historyChart.settings.title')}
      controlsTabContent={controlsTabContent}
      theme={theme}
      maxWidth="sm"
      height="capped"
      bodyClassName="max-sm:min-h-0"
    />
  );
}
