import type { TranslateFn } from './i18n-provider';
import type { TranslationKey } from './messages';

/**
 * Providers expose a few display values and entity type labels as English text
 * (for example `Closed`, `Detected` or `Input Boolean`). These maps translate the
 * known values at render time and leave any other text untouched.
 */
const STATE_LABEL_KEYS = new Map<string, TranslationKey>(
  Object.entries({
    open: 'entityState.open',
    closed: 'entityState.closed',
    detected: 'entityState.detected',
    clear: 'entityState.clear',
    connected: 'entityState.connected',
    disconnected: 'entityState.disconnected',
    problem: 'entityState.problem',
    ok: 'entityState.ok',
    home: 'entityState.home',
    away: 'entityState.away',
    locked: 'entityState.locked',
    unlocked: 'entityState.unlocked',
    locking: 'entityState.locking',
    unlocking: 'entityState.unlocking',
    opening: 'entityState.opening',
    jammed: 'entityState.jammed',
    on: 'common.on',
    off: 'common.off',
    disarmed: 'security.alarm.state.disarmed',
    'armed home': 'security.alarm.state.armedHome',
    'armed away': 'security.alarm.state.armedAway',
    'armed night': 'security.alarm.state.armedNight',
    'armed vacation': 'security.alarm.state.armedVacation',
    'armed custom bypass': 'security.alarm.state.customBypass',
    arming: 'security.alarm.state.arming',
    pending: 'security.alarm.state.pending',
    disarming: 'security.alarm.state.disarming',
    triggered: 'security.alarm.state.triggered',
  } satisfies Record<string, TranslationKey>)
);

const ENTITY_TYPE_LABEL_KEYS = new Map<string, TranslationKey>(
  Object.entries({
    alarm: 'entityType.alarm',
    automation: 'deviceType.automation',
    battery: 'entityType.battery',
    'binary sensor': 'entityType.binarySensor',
    button: 'entityType.button',
    camera: 'deviceType.camera',
    connectivity: 'entityType.connectivity',
    door: 'entityType.door',
    'garage door': 'entityType.garageDoor',
    gas: 'entityType.gas',
    'input boolean': 'entityType.inputBoolean',
    'input button': 'entityType.button',
    'input datetime': 'entityType.inputDatetime',
    'input number': 'entityType.inputNumber',
    'input select': 'entityType.inputSelect',
    'input text': 'entityType.inputText',
    light: 'deviceType.light',
    lock: 'deviceType.lock',
    'media player': 'entityType.mediaPlayer',
    moisture: 'entityType.moisture',
    motion: 'entityType.motion',
    number: 'entityType.number',
    occupancy: 'entityType.occupancy',
    opening: 'entityType.opening',
    person: 'deviceType.person',
    presence: 'entityType.presence',
    problem: 'entityType.problem',
    remote: 'deviceType.remote',
    scene: 'deviceType.scene',
    script: 'deviceType.script',
    select: 'entityType.select',
    sensor: 'deviceType.sensor',
    siren: 'entityType.siren',
    smoke: 'entityType.smoke',
    switch: 'deviceType.switch',
    vacuum: 'deviceType.vacuum',
    weather: 'deviceType.weather',
    window: 'entityType.window',
  } satisfies Record<string, TranslationKey>)
);

function normalizeLabel(value: string): string {
  return value
    .trim()
    .replace(/[_\s]+/g, ' ')
    .toLowerCase();
}

/** Translates a known English state label such as `Closed`; other values are returned as is. */
export function translateStateLabel(value: string, t: TranslateFn): string {
  const key = STATE_LABEL_KEYS.get(normalizeLabel(value));
  return key ? t(key) : value;
}

/** Translates a known English entity type label such as `Input Boolean`; other values are returned as is. */
export function translateEntityTypeLabel(value: string, t: TranslateFn): string {
  const key = ENTITY_TYPE_LABEL_KEYS.get(normalizeLabel(value));
  return key ? t(key) : value;
}
