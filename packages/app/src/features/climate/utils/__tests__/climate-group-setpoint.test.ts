import type { NavetEntity } from '@navet/core/types';
import { describe, expect, it } from 'vitest';
import {
  buildClimateGroupSetpoint,
  type ClimateGroupMember,
  readClimateGroupMember,
  resolveClimateGroupMemberTarget,
} from '../climate-group-setpoint';

function thermostat(
  id: string,
  attributes: Record<string, unknown> = {},
  overrides: Partial<NavetEntity> = {}
): NavetEntity {
  return {
    id,
    canonicalId: id,
    providerId: 'home_assistant',
    externalId: id,
    type: 'climate',
    name: id,
    primaryState: 'heat',
    availability: 'available',
    capabilities: ['temperature_setpoint'],
    attributes: {
      temperature: 21,
      temperatureUnit: 'celsius',
      mode: 'heat',
      serviceDomain: 'climate',
      ...attributes,
    },
    ...overrides,
  };
}

function members(entities: NavetEntity[]): ClimateGroupMember[] {
  return entities.flatMap((entity) => {
    const member = readClimateGroupMember(entity.id, entity, 'celsius');
    return member ? [member] : [];
  });
}

describe('Climate group setpoint', () => {
  it('given a group with a single thermostat, then no group control is offered', () => {
    const group = members([thermostat('climate.office')]);

    expect(buildClimateGroupSetpoint(group, 1, 'celsius')).toBeNull();
  });

  it('given two available thermostats and one unavailable, then the group adjusts 2 of 3', () => {
    const group = members([
      thermostat('climate.living'),
      thermostat('climate.kitchen'),
      thermostat('climate.hall', {}, { availability: 'unavailable' }),
    ]);

    const setpoint = buildClimateGroupSetpoint(group, 3, 'celsius');

    expect({
      adjusted: setpoint?.members.map((member) => member.id),
      total: setpoint?.thermostatCount,
    }).toEqual({ adjusted: ['climate.living', 'climate.kitchen'], total: 3 });
  });

  it('given ranges of 5–30 °C and 10–25 °C, then the group target stops at 25 °C', () => {
    const group = members([
      thermostat('climate.living', { minTemperature: 5, maxTemperature: 30 }),
      thermostat('climate.bedroom', { minTemperature: 10, maxTemperature: 25 }),
    ]);

    expect(buildClimateGroupSetpoint(group, 2, 'celsius')?.range).toMatchObject({
      minTemp: 10,
      maxTemp: 25,
    });
  });

  it('given a group mixing °C and °F thermostats, when the target is 21 °C, then the °F thermostat receives 70 °F', () => {
    const fahrenheitThermostat = readClimateGroupMember(
      'climate.garage',
      thermostat('climate.garage', { temperature: 68, temperatureUnit: 'fahrenheit' }),
      'celsius'
    );

    expect(
      fahrenheitThermostat && resolveClimateGroupMemberTarget(fahrenheitThermostat, 21, 'celsius')
    ).toBe(70);
  });

  it('given a thermostat with separate heat and cool targets, then it is left out of the group', () => {
    const entity = thermostat('climate.studio', {
      temperature: 21,
      targetTemperatureLow: 19,
      targetTemperatureHigh: 24,
      mode: 'heat_cool',
    });

    expect(readClimateGroupMember(entity.id, entity, 'celsius')).toBeNull();
  });
});
