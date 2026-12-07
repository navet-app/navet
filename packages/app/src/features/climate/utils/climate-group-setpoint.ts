import type { IntegrationProviderId } from '@navet/app/types/provider';
import {
  convertDisplayTemperatureToSourceUnit,
  convertTemperatureUnitValue,
  normalizeTemperatureUnit,
  type TemperatureUnit,
} from '@navet/app/utils/temperature';
import type { NavetEntity } from '@navet/core/types';
import {
  type ClimateTemperatureRange,
  resolveDefaultTemperatureRange,
  snapClimateTemperature,
} from './climate-temperature-range';

export interface ClimateGroupMember {
  id: string;
  name: string;
  providerId: IntegrationProviderId;
  sourceUnit: TemperatureUnit;
  target: number;
  range: ClimateTemperatureRange;
}

export interface ClimateGroupSetpoint {
  members: ClimateGroupMember[];
  thermostatCount: number;
  range: ClimateTemperatureRange;
  lowestTarget: number;
  highestTarget: number;
  averageTarget: number;
}

function readFiniteNumber(value: unknown) {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function roundDisplayValue(value: number) {
  return Number(value.toFixed(3));
}

export function readClimateGroupMember(
  id: string,
  entity: NavetEntity | undefined,
  providerTemperatureUnit: TemperatureUnit | undefined
): ClimateGroupMember | null {
  if (entity?.availability !== 'available') return null;
  if (!entity.capabilities.includes('temperature_setpoint')) return null;

  const { attributes } = entity;
  if (attributes.serviceDomain === 'water_heater') return null;
  if (
    readFiniteNumber(attributes.targetTemperatureLow) !== undefined ||
    readFiniteNumber(attributes.targetTemperatureHigh) !== undefined
  ) {
    return null;
  }

  const target = readFiniteNumber(attributes.temperature);
  if (target === undefined) return null;

  const sourceUnit =
    normalizeTemperatureUnit(attributes.temperatureUnit) ?? providerTemperatureUnit ?? 'celsius';
  const fallbackRange = resolveDefaultTemperatureRange(sourceUnit);
  const step = readFiniteNumber(attributes.temperatureStep);

  return {
    id,
    name: entity.name,
    providerId: entity.providerId,
    sourceUnit,
    target,
    range: {
      minTemp: readFiniteNumber(attributes.minTemperature) ?? fallbackRange.minTemp,
      maxTemp: readFiniteNumber(attributes.maxTemperature) ?? fallbackRange.maxTemp,
      step: step !== undefined && step > 0 ? step : fallbackRange.step,
    },
  };
}

export function buildClimateGroupSetpoint(
  members: ClimateGroupMember[],
  thermostatCount: number,
  displayUnit: TemperatureUnit
): ClimateGroupSetpoint | null {
  if (members.length < 2) return null;

  let minTemp = Number.NEGATIVE_INFINITY;
  let maxTemp = Number.POSITIVE_INFINITY;
  let step = 0;
  const targets: number[] = [];

  for (const member of members) {
    const toDisplay = (value: number) =>
      convertTemperatureUnitValue(value, member.sourceUnit, displayUnit);
    minTemp = Math.max(minTemp, toDisplay(member.range.minTemp));
    maxTemp = Math.min(maxTemp, toDisplay(member.range.maxTemp));
    step = Math.max(step, Math.abs(toDisplay(member.range.step) - toDisplay(0)));
    targets.push(toDisplay(member.target));
  }

  if (displayUnit === 'fahrenheit') {
    minTemp = Math.ceil(minTemp);
    maxTemp = Math.floor(maxTemp);
    step = Math.max(1, Math.round(step));
  }

  if (minTemp > maxTemp) return null;

  return {
    members,
    thermostatCount,
    range: {
      minTemp: roundDisplayValue(minTemp),
      maxTemp: roundDisplayValue(maxTemp),
      step: roundDisplayValue(step),
    },
    lowestTarget: roundDisplayValue(Math.min(...targets)),
    highestTarget: roundDisplayValue(Math.max(...targets)),
    averageTarget: roundDisplayValue(
      targets.reduce((total, target) => total + target, 0) / targets.length
    ),
  };
}

export function resolveClimateGroupBaseTarget(setpoint: ClimateGroupSetpoint) {
  const { range, lowestTarget, highestTarget, averageTarget } = setpoint;
  if (lowestTarget === highestTarget) return lowestTarget;
  return snapClimateTemperature(averageTarget, range.minTemp, range.maxTemp, range.step);
}

export function resolveClimateGroupMemberTarget(
  member: ClimateGroupMember,
  displayValue: number,
  displayUnit: TemperatureUnit
) {
  const sourceValue = convertDisplayTemperatureToSourceUnit(
    displayValue,
    displayUnit,
    member.sourceUnit
  );
  return snapClimateTemperature(
    sourceValue,
    member.range.minTemp,
    member.range.maxTemp,
    member.range.step
  );
}
