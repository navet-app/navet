import type { TranslationKey } from '@navet/app/i18n';
import type {
  PlatformStatisticsHistoryPoint,
  PlatformStatisticsHistoryRequest,
  PlatformStatisticsPeriod,
} from '@navet/app/platform/provider-feature-models';

export const HISTORY_CHART_RANGES = ['24h', '48h', '7d', '30d'] as const;

export type HistoryChartRange = (typeof HISTORY_CHART_RANGES)[number];

export const DEFAULT_HISTORY_CHART_RANGE: HistoryChartRange = '24h';

export const HISTORY_CHART_RANGE_LABEL_KEYS: Record<HistoryChartRange, TranslationKey> = {
  '24h': 'widgets.historyChart.range.24h',
  '48h': 'widgets.historyChart.range.48h',
  '7d': 'widgets.historyChart.range.7d',
  '30d': 'widgets.historyChart.range.30d',
};

export interface HistoryChartWidgetData {
  entityId?: string;
  range?: HistoryChartRange;
}

export interface HistoryChartPoint {
  value: number;
  timestampMs: number;
}

const HOUR_MS = 60 * 60 * 1000;

const RANGE_WINDOWS: Record<
  HistoryChartRange,
  { durationMs: number; period: PlatformStatisticsPeriod }
> = {
  '24h': { durationMs: 24 * HOUR_MS, period: 'hour' },
  '48h': { durationMs: 48 * HOUR_MS, period: 'hour' },
  '7d': { durationMs: 7 * 24 * HOUR_MS, period: 'hour' },
  '30d': { durationMs: 30 * 24 * HOUR_MS, period: 'day' },
};

export function isHistoryChartRange(value: unknown): value is HistoryChartRange {
  return typeof value === 'string' && (HISTORY_CHART_RANGES as readonly string[]).includes(value);
}

export function resolveHistoryChartRange(value: unknown): HistoryChartRange {
  return isHistoryChartRange(value) ? value : DEFAULT_HISTORY_CHART_RANGE;
}

export function buildHistoryChartRequest(
  entityId: string,
  range: HistoryChartRange,
  nowMs: number
): PlatformStatisticsHistoryRequest {
  const { durationMs, period } = RANGE_WINDOWS[range];

  return {
    entityIds: [entityId],
    startTime: new Date(nowMs - durationMs).toISOString(),
    endTime: new Date(nowMs).toISOString(),
    period,
    types: ['mean'],
  };
}

export function toHistoryChartPoints(
  rows: readonly PlatformStatisticsHistoryPoint[]
): HistoryChartPoint[] {
  return rows
    .flatMap((row) =>
      typeof row.mean === 'number' && Number.isFinite(row.mean) && Number.isFinite(row.startMs)
        ? [{ value: row.mean, timestampMs: row.startMs }]
        : []
    )
    .sort((left, right) => left.timestampMs - right.timestampMs);
}
