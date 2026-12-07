import type { TemperatureUnit } from '@navet/app/utils/temperature';

const DEFAULT_MIN_TEMP = 16;
const DEFAULT_MAX_TEMP = 30;
const DEFAULT_TEMP_STEP = 0.5;
const DEFAULT_MIN_TEMP_FAHRENHEIT = 60;
const DEFAULT_MAX_TEMP_FAHRENHEIT = 86;
const DEFAULT_TEMP_STEP_FAHRENHEIT = 1;

export interface ClimateTemperatureRange {
  minTemp: number;
  maxTemp: number;
  step: number;
}

export function resolveDefaultTemperatureRange(
  sourceTemperatureUnit: TemperatureUnit | undefined
): ClimateTemperatureRange {
  if (sourceTemperatureUnit !== 'fahrenheit') {
    return {
      minTemp: DEFAULT_MIN_TEMP,
      maxTemp: DEFAULT_MAX_TEMP,
      step: DEFAULT_TEMP_STEP,
    };
  }

  return {
    minTemp: DEFAULT_MIN_TEMP_FAHRENHEIT,
    maxTemp: DEFAULT_MAX_TEMP_FAHRENHEIT,
    step: DEFAULT_TEMP_STEP_FAHRENHEIT,
  };
}

export function snapClimateTemperature(
  value: number,
  minTemp: number,
  maxTemp: number,
  step: number
) {
  const snappedValue = Math.round((value - minTemp) / step) * step + minTemp;
  return Number(Math.min(maxTemp, Math.max(minTemp, snappedValue)).toFixed(3));
}
