import { ENERGY_STATISTICS_REFRESH_INTERVAL } from '@navet/app/constants';
import {
  getIntegrationStatisticsHistory,
  supportsIntegrationStatisticsHistory,
} from '@navet/app/services/integration-history.service';
import { subscribeVisibilityAwareAsyncTask } from '@navet/app/utils/visibility-aware-scheduler';
import { useEffect, useState } from 'react';
import {
  buildHistoryChartRequest,
  type HistoryChartPoint,
  type HistoryChartRange,
  toHistoryChartPoints,
} from './history-chart-data';

export type HistoryChartStatus = 'idle' | 'unsupported' | 'loading' | 'ready' | 'empty' | 'error';

interface LoadedHistory {
  key: string;
  status: Extract<HistoryChartStatus, 'ready' | 'empty' | 'error'>;
  points: HistoryChartPoint[];
}

const NO_POINTS: HistoryChartPoint[] = [];

export function useHistoryChartData(entityId: string | undefined, range: HistoryChartRange) {
  const isSupported = entityId ? supportsIntegrationStatisticsHistory(entityId) : false;
  const requestKey = entityId && isSupported ? `${entityId}|${range}` : null;
  const [loaded, setLoaded] = useState<LoadedHistory | null>(null);

  useEffect(() => {
    if (!entityId || !requestKey) {
      return;
    }

    let isCancelled = false;

    const load = async () => {
      try {
        const series = await getIntegrationStatisticsHistory(
          buildHistoryChartRequest(entityId, range, Date.now())
        );
        if (isCancelled) return;
        const points = toHistoryChartPoints(series?.[entityId] ?? []);
        setLoaded({ key: requestKey, status: points.length >= 2 ? 'ready' : 'empty', points });
      } catch {
        if (isCancelled) return;
        setLoaded((current) =>
          current?.key === requestKey && current.status === 'ready'
            ? current
            : { key: requestKey, status: 'error', points: NO_POINTS }
        );
      }
    };

    const unsubscribe = subscribeVisibilityAwareAsyncTask(
      load,
      ENERGY_STATISTICS_REFRESH_INTERVAL,
      {
        runImmediately: true,
      }
    );

    return () => {
      isCancelled = true;
      unsubscribe();
    };
  }, [entityId, range, requestKey]);

  if (!entityId) {
    return { status: 'idle' as HistoryChartStatus, points: NO_POINTS };
  }

  if (!requestKey) {
    return { status: 'unsupported' as HistoryChartStatus, points: NO_POINTS };
  }

  if (loaded?.key !== requestKey) {
    return { status: 'loading' as HistoryChartStatus, points: NO_POINTS };
  }

  return { status: loaded.status as HistoryChartStatus, points: loaded.points };
}
