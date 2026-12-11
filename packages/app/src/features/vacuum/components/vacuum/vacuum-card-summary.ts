import { getVacuumStatusLabelKey, normalizeVacuumStatus, type VacuumStatus } from './vacuum-utils';

type VacuumDisplayStatus = VacuumStatus | 'unavailable';
type VacuumSummaryFactKind = 'area' | 'battery' | 'time' | 'speed' | 'lastCleaned';

interface ResolveVacuumCardSummaryOptions {
  status: VacuumDisplayStatus;
  rawStatus?: string;
  isLawnMower?: boolean;
  currentRoom?: string;
  battery?: number;
  cleanedArea?: string;
  cleaningTime?: string;
  fanSpeed?: string;
  lastCleaned?: string;
  t: (key: string) => string;
}

interface VacuumCardSummary {
  primaryText: string;
  secondaryFacts: Array<{
    kind: VacuumSummaryFactKind;
    label: string;
    value: string;
  }>;
}

function appendSummaryFact(
  facts: VacuumCardSummary['secondaryFacts'],
  kind: VacuumSummaryFactKind,
  label: string,
  value: string
) {
  if (value.trim().length === 0) {
    return;
  }

  facts.push({ kind, label, value });
}

function capitalizeSummaryValue(value: string): string {
  if (value.length === 0) {
    return value;
  }

  return value.charAt(0).toUpperCase() + value.slice(1);
}

function formatCleaningRoomLabel(room: string): string {
  return room.trim().toLocaleLowerCase();
}

const TRANSLATABLE_RAW_VACUUM_STATUSES = new Set([
  'cleaning',
  'returning',
  'docked',
  'paused',
  'idle',
  'error',
  'charging',
]);

/** Raw provider states such as `Docked` use the translated label when they map to a known status. */
function translateRawVacuumStatus(
  rawStatus: string,
  isLawnMower: boolean,
  t: ResolveVacuumCardSummaryOptions['t']
): string {
  const normalizedRaw = rawStatus
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_');
  if (!TRANSLATABLE_RAW_VACUUM_STATUSES.has(normalizedRaw)) {
    return rawStatus;
  }

  return t(getVacuumStatusLabelKey(normalizeVacuumStatus(normalizedRaw), { isLawnMower }));
}

export function resolveVacuumCardSummary({
  status,
  rawStatus,
  isLawnMower = false,
  currentRoom,
  battery,
  cleanedArea,
  cleaningTime,
  fanSpeed,
  lastCleaned,
  t,
}: ResolveVacuumCardSummaryOptions): VacuumCardSummary {
  const facts: VacuumCardSummary['secondaryFacts'] = [];

  if (cleanedArea) {
    appendSummaryFact(facts, 'area', t('vacuum.metric.area'), cleanedArea);
  }

  if (typeof battery === 'number') {
    appendSummaryFact(facts, 'battery', t('vacuum.settings.battery'), `${battery}%`);
  }

  if (cleaningTime) {
    appendSummaryFact(facts, 'time', t('vacuum.metric.runTime'), cleaningTime);
  }

  if (fanSpeed) {
    appendSummaryFact(facts, 'speed', t('vacuum.summary.speed'), capitalizeSummaryValue(fanSpeed));
  }

  if (lastCleaned) {
    appendSummaryFact(facts, 'lastCleaned', t('vacuum.detail.lastCleaned'), lastCleaned);
  }

  const statusLabel =
    status === 'unavailable'
      ? t('vacuum.status.unavailable')
      : typeof rawStatus === 'string' && rawStatus.trim().length > 0
        ? translateRawVacuumStatus(rawStatus, isLawnMower, t)
        : t(getVacuumStatusLabelKey(status, { isLawnMower }));

  return {
    primaryText:
      typeof rawStatus === 'string' && rawStatus.trim().length > 0
        ? statusLabel
        : status === 'cleaning' && typeof currentRoom === 'string' && currentRoom.trim().length > 0
          ? `${statusLabel} ${formatCleaningRoomLabel(currentRoom)}`
          : statusLabel,
    secondaryFacts: facts,
  };
}
