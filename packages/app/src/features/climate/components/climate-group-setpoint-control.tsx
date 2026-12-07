import { BaseCard } from '@navet/app/components/primitives';
import { EntityCardHeaderIcon } from '@navet/app/components/primitives/entity-card-header-icon';
import { getThemeSurfaceTokens } from '@navet/app/components/shared/theme/theme-surface-tokens';
import { useI18n, useProviderTemperatureUnit, useTheme } from '@navet/app/hooks';
import { useCommandQueue } from '@navet/app/hooks/use-command-queue';
import { useProviderEntityModels } from '@navet/app/hooks/use-provider-device';
import { integrationClimateFeatureService } from '@navet/app/services/integration-climate-feature.service';
import {
  formatTemperatureFromSourceUnit,
  formatTemperatureValueFromSourceUnit,
  type TemperatureUnit,
} from '@navet/app/utils/temperature';
import { Thermometer } from 'lucide-react';
import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  buildClimateGroupSetpoint,
  readClimateGroupMember,
  resolveClimateGroupBaseTarget,
  resolveClimateGroupMemberTarget,
} from '../utils/climate-group-setpoint';
import { ClimateTempControls } from './climate-card/climate-temp-controls';

const PENDING_TARGET_TIMEOUT_MS = 10_000;

interface ClimateGroupSetpointControlProps {
  thermostatIds: string[];
  temperatureUnit: TemperatureUnit;
  isEditMode: boolean;
}

export const ClimateGroupSetpointControl = memo(function ClimateGroupSetpointControl({
  thermostatIds,
  temperatureUnit,
  isEditMode,
}: ClimateGroupSetpointControlProps) {
  const { t } = useI18n();
  const { theme, accentColor } = useTheme();
  const surface = getThemeSurfaceTokens(theme);
  const entities = useProviderEntityModels(thermostatIds);
  const homeAssistantUnit = useProviderTemperatureUnit('home_assistant');
  const homeyUnit = useProviderTemperatureUnit('homey');
  const openHabUnit = useProviderTemperatureUnit('openhab');
  const setpoint = useMemo(() => {
    const providerUnits: Partial<Record<string, TemperatureUnit>> = {
      home_assistant: homeAssistantUnit,
      homey: homeyUnit,
      openhab: openHabUnit,
    };
    const members = thermostatIds.flatMap((id) => {
      const entity = entities[id];
      const member = readClimateGroupMember(
        id,
        entity,
        entity ? providerUnits[entity.providerId] : undefined
      );
      return member ? [member] : [];
    });
    return buildClimateGroupSetpoint(members, thermostatIds.length, temperatureUnit);
  }, [entities, homeAssistantUnit, homeyUnit, openHabUnit, temperatureUnit, thermostatIds]);
  const [pendingTarget, setPendingTarget] = useState<number | null>(null);
  const setpointRef = useRef(setpoint);
  setpointRef.current = setpoint;

  const { queue } = useCommandQueue(async (displayValue: number) => {
    const members = setpointRef.current?.members ?? [];
    const results = await Promise.allSettled(
      members.map((member) =>
        integrationClimateFeatureService.setTargetTemperature(
          member.id,
          {
            serviceDomain: 'climate',
            temperature: resolveClimateGroupMemberTarget(member, displayValue, temperatureUnit),
          },
          member.providerId
        )
      )
    );
    const failedNames = members
      .filter((_, index) => results[index]?.status === 'rejected')
      .map((member) => member.name);
    if (failedNames.length > 0) {
      setPendingTarget(null);
      toast.error(t('climate.group.updateFailed', { names: failedNames.join(', ') }));
    }
  });

  const converged =
    pendingTarget !== null &&
    setpoint !== null &&
    setpoint.lowestTarget === setpoint.highestTarget &&
    Math.abs(setpoint.lowestTarget - pendingTarget) < 0.05;
  useEffect(() => {
    if (converged) setPendingTarget(null);
  }, [converged]);
  useEffect(() => {
    if (pendingTarget === null) return;
    const timeout = setTimeout(() => setPendingTarget(null), PENDING_TARGET_TIMEOUT_MS);
    return () => clearTimeout(timeout);
  }, [pendingTarget]);

  if (!setpoint) return null;

  const title = t('climate.group.title');
  const subtitle =
    setpoint.members.length === setpoint.thermostatCount
      ? t('climate.group.count', { count: setpoint.members.length })
      : t('climate.group.partialCount', {
          count: setpoint.members.length,
          total: setpoint.thermostatCount,
        });
  const formatValue = (value: number) =>
    formatTemperatureValueFromSourceUnit(value, temperatureUnit, temperatureUnit);
  const formatWithUnit = (value: number) =>
    formatTemperatureFromSourceUnit(value, temperatureUnit, temperatureUnit);
  const valueLabel =
    pendingTarget !== null
      ? formatWithUnit(pendingTarget)
      : setpoint.lowestTarget === setpoint.highestTarget
        ? formatWithUnit(setpoint.lowestTarget)
        : `${formatValue(setpoint.lowestTarget)}–${formatWithUnit(setpoint.highestTarget)}`;
  const handleTargetChange = (value: number) => {
    setPendingTarget(value);
    queue(value);
  };

  return (
    <section aria-label={`${title}, ${subtitle}`} data-climate-group-setpoint>
      <BaseCard
        size="large"
        title={title}
        subtitle={subtitle}
        headerLayout="title-first"
        headerVariant="large"
        accentColor={accentColor}
        headerMarginBottomClassName="mb-0"
        headerLeading={
          <EntityCardHeaderIcon
            IconComponent={Thermometer}
            isActive
            size="large"
            tone="primary"
            baseColor={accentColor}
            variant="large"
          />
        }
        headerTrailing={
          <ClimateTempControls
            targetTemp={pendingTarget ?? resolveClimateGroupBaseTarget(setpoint)}
            onTempChange={handleTargetChange}
            isOn={!isEditMode}
            size="medium"
            minTemp={setpoint.range.minTemp}
            maxTemp={setpoint.range.maxTemp}
            step={setpoint.range.step}
            lowerLimit={setpoint.range.minTemp}
            upperLimit={setpoint.range.maxTemp}
            targetLabel={title}
          >
            <output
              aria-live="polite"
              className={`min-w-[4.5rem] text-center text-lg font-semibold tabular-nums ${surface.textPrimary}`}
            >
              {valueLabel}
            </output>
          </ClimateTempControls>
        }
      >
        {null}
      </BaseCard>
    </section>
  );
});
