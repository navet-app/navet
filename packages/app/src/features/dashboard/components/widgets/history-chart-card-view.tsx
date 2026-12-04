import { TrendSparkline } from '@navet/app/components/charts/trend-sparkline';
import { CardEmptyState } from '@navet/app/components/patterns';
import { BaseCard, CardMetric } from '@navet/app/components/primitives';
import { EntityCardHeader } from '@navet/app/components/primitives/entity-card-header';
import { EntityCardHeaderIcon } from '@navet/app/components/primitives/entity-card-header-icon';
import type { CardSize } from '@navet/app/components/shared/card-size-selector';
import { getCardStateSurfaceTokens } from '@navet/app/components/shared/theme/card-state-surface-tokens';
import { getThemeSurfaceTokens } from '@navet/app/components/shared/theme/theme-surface-tokens';
import { useI18n, useTheme } from '@navet/app/hooks';
import { ChartLine, Settings2 } from 'lucide-react';
import { memo } from 'react';
import {
  HISTORY_CHART_RANGE_LABEL_KEYS,
  type HistoryChartPoint,
  type HistoryChartRange,
} from './history-chart-data';
import type { HistoryChartStatus } from './use-history-chart-data';

export interface HistoryChartCardViewProps {
  size?: CardSize;
  status: HistoryChartStatus;
  title?: string;
  value?: string;
  range: HistoryChartRange;
  points: HistoryChartPoint[];
  accentColor: string;
  onChooseSensor?: () => void;
}

export const HistoryChartCardView = memo(function HistoryChartCardView({
  size = 'medium',
  status,
  title,
  value,
  range,
  points,
  accentColor,
  onChooseSensor,
}: HistoryChartCardViewProps) {
  const { theme } = useTheme();
  const { t } = useI18n();
  const surface = getThemeSurfaceTokens(theme);
  const stateSurface = getCardStateSurfaceTokens(theme, false);
  const isSmall = size === 'small';
  const isMedium = size === 'medium';
  const headerSize: CardSize = isSmall ? 'small' : size;
  const widgetName = t('dashboard.addCard.templates.historyChart.name');
  const resolvedTitle = title ?? widgetName;
  const rangeLabel = t(HISTORY_CHART_RANGE_LABEL_KEYS[range]);

  if (status === 'idle' || status === 'unsupported') {
    return (
      <BaseCard size={size} fullBleed contentClassName="h-full">
        <div className="relative z-[2] h-full p-4">
          <CardEmptyState
            title={status === 'idle' ? widgetName : resolvedTitle}
            description={
              status === 'idle'
                ? t('widgets.historyChart.chooseSensor')
                : t('widgets.historyChart.unsupported')
            }
            icon={ChartLine}
            actionLabel={
              onChooseSensor ? t('widgets.historyChart.settings.chooseSensor') : undefined
            }
            onAction={onChooseSensor}
            actionIcon={Settings2}
            size={size}
            accentColor={accentColor}
          />
        </div>
      </BaseCard>
    );
  }

  const hasChart = status === 'ready' && points.length >= 2;
  const message =
    status === 'loading'
      ? t('common.loading')
      : status === 'error'
        ? t('widgets.historyChart.failed')
        : t('widgets.historyChart.empty');

  return (
    <BaseCard
      size={size}
      fullBleed
      className="!shadow-none !drop-shadow-none"
      frameClassName="overflow-hidden"
      contentClassName="h-full"
    >
      <div
        className={
          hasChart
            ? `absolute inset-x-0 ${isSmall ? 'top-16' : 'top-20'} bottom-0`
            : `absolute inset-x-0 ${isSmall ? 'top-16' : 'top-20'} bottom-0 flex items-center justify-center px-4`
        }
      >
        {hasChart ? (
          <TrendSparkline
            data={points}
            accentColor={accentColor}
            ariaLabel={t('widgets.historyChart.chartLabel', {
              name: resolvedTitle,
              range: rangeLabel,
            })}
            height={isSmall ? 126 : isMedium ? 152 : 176}
            className="h-full w-full"
            showYAxisMarks
          />
        ) : (
          <div
            role={status === 'error' ? 'alert' : 'status'}
            className={`rounded-2xl border border-dashed px-4 py-3 text-center text-sm ${surface.border} ${surface.textMuted}`}
          >
            {message}
          </div>
        )}
      </div>

      <div className="pointer-events-none relative z-10 flex h-full flex-col p-3">
        <div className="flex items-start justify-between gap-4">
          {isSmall ? (
            <div />
          ) : (
            <EntityCardHeader
              title={resolvedTitle}
              subtitle={rangeLabel}
              size={headerSize}
              layout="eyebrow-first"
              className="mb-0 min-w-0"
              marginBottomClassName="mb-0"
              titleClassName={stateSurface.primaryTextClassName}
              subtitleClassName={stateSurface.mutedTextClassName}
              leading={
                <EntityCardHeaderIcon
                  IconComponent={ChartLine}
                  isActive
                  size={headerSize}
                  baseColor={accentColor}
                />
              }
            />
          )}
          {value ? (
            <CardMetric
              value={value}
              label={isSmall ? resolvedTitle : undefined}
              size={isSmall ? 'sm' : isMedium ? 'lg' : 'xl'}
              isActive
              accentClassName={surface.textPrimary}
              theme={theme}
              className={isSmall ? 'min-w-0' : 'shrink-0 text-right'}
            />
          ) : null}
        </div>
      </div>
    </BaseCard>
  );
});
