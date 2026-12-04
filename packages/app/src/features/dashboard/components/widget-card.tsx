import { BaseCard } from '@navet/app/components/primitives';
import type { CardSize } from '@navet/app/components/shared/card-size-selector';
import { useEditModeSettingsRequest } from '@navet/app/components/shared/edit-mode-settings-request';
import type { RSSCardData } from '@navet/app/features/rss';
import { useI18n } from '@navet/app/i18n';
import { Component, lazy, type ReactNode, Suspense, useState } from 'react';
import type { CustomCard } from '../stores/custom-cards-store';
import { useCustomCardsStore } from '../stores/custom-cards-store';
import type { AssistWidgetData } from './widgets/assist-widget';
import type { BatteryOverviewWidgetData } from './widgets/battery-overview-widget';
import type { EnergyNowWidgetData } from './widgets/energy-now-dashboard-widget';
import type { GenericEntityWidgetData } from './widgets/generic-entity-widget';
import type { HistoryChartWidgetData } from './widgets/history-chart-data';
import type { InfoWidgetData } from './widgets/info-widget';
import type { MapMarker } from './widgets/map-types';
import type { MediaStackWidgetData } from './widgets/media-stack-widget-data';
import type { PhotoFrameImage } from './widgets/photo-frame-image';
import type { PhotoFrameSourceMode } from './widgets/photo-frame-types';
import type { UpsWidgetData } from './widgets/ups-widget';

class WidgetErrorBoundary extends Component<
  { children: ReactNode; fallbackLabel: string },
  { hasError: boolean }
> {
  constructor(props: { children: ReactNode; fallbackLabel: string }) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  render() {
    if (this.state.hasError) {
      return (
        <BaseCard size="medium" className="bg-white/5 text-xs text-white/40">
          <div className="flex h-full items-center justify-center">{this.props.fallbackLabel}</div>
        </BaseCard>
      );
    }
    return this.props.children;
  }
}

const NoteWidget = lazy(async () => {
  const module = await import('./widgets/note-widget');
  return { default: module.NoteWidget };
});

const InfoWidget = lazy(async () => {
  const module = await import('./widgets/info-widget');
  return { default: module.InfoWidget };
});

const PhotoFrameWidget = lazy(async () => {
  const module = await import('./widgets/photo-frame-widget');
  return { default: module.PhotoFrameWidget };
});

const BatteryOverviewWidget = lazy(async () => {
  const module = await import('./widgets/battery-overview-widget');
  return { default: module.BatteryOverviewWidget };
});

const UpsWidget = lazy(async () => {
  const module = await import('./widgets/ups-widget');
  return { default: module.UpsWidget };
});

const EnergyNowDashboardWidget = lazy(async () => {
  const module = await import('./widgets/energy-now-dashboard-widget');
  return { default: module.EnergyNowDashboardWidget };
});

const MediaStackWidget = lazy(async () => {
  const module = await import('./widgets/media-stack-widget');
  return { default: module.MediaStackWidget };
});

const ButtonWidget = lazy(async () => {
  const module = await import('./widgets/button-widget');
  return { default: module.ButtonWidget };
});

const AssistWidget = lazy(async () => {
  const module = await import('./widgets/assist-widget');
  return { default: module.AssistWidget };
});

const MapWidget = lazy(async () => {
  const module = await import('./widgets/map-widget');
  return { default: module.MapWidget };
});

const GenericEntityWidget = lazy(async () => {
  const module = await import('./widgets/generic-entity-widget');
  return { default: module.GenericEntityWidget };
});

const HistoryChartWidget = lazy(async () => {
  const module = await import('./widgets/history-chart-widget');
  return { default: module.HistoryChartWidget };
});

const RSSFeedCard = lazy(async () => {
  const module = await import('@navet/app/features/rss');
  return { default: module.RSSFeedCard };
});

function isMapMarker(value: unknown): value is MapMarker {
  if (!value || typeof value !== 'object') {
    return false;
  }

  const marker = value as Partial<MapMarker>;
  return (
    typeof marker.id === 'string' &&
    typeof marker.name === 'string' &&
    typeof marker.latitude === 'number' &&
    typeof marker.longitude === 'number' &&
    typeof marker.state === 'string'
  );
}

interface WidgetCardProps {
  card: CustomCard;
  isEditMode: boolean;
  onUpdate?: (cardId: string, updates: Partial<Omit<CustomCard, 'id' | 'createdAt'>>) => void;
  openSettingsRequestKey?: number;
}

function WidgetFallback({ size }: { size: CardSize }) {
  return (
    <BaseCard size={size} className="animate-pulse bg-white/5">
      <span />
    </BaseCard>
  );
}

export function WidgetCard({
  card,
  isEditMode,
  onUpdate,
  openSettingsRequestKey: controlledOpenSettingsRequestKey,
}: WidgetCardProps) {
  const { language, t } = useI18n();
  const updateCustomCard = useCustomCardsStore((state) => state.updateCard);
  const handleCardUpdate = onUpdate ?? updateCustomCard;
  const [openSettingsRequestKey, setOpenSettingsRequestKey] = useState(0);
  const resolvedOpenSettingsRequestKey = controlledOpenSettingsRequestKey ?? openSettingsRequestKey;

  useEditModeSettingsRequest(
    card.id,
    () => setOpenSettingsRequestKey((value) => value + 1),
    isEditMode && controlledOpenSettingsRequestKey === undefined
  );

  const handleNoteChange = (note: string) => {
    handleCardUpdate(card.id, { data: { ...card.data, note } });
  };

  let widgetContent: React.ReactNode;
  switch (card.type) {
    case 'info':
      widgetContent = (
        <InfoWidget
          cardId={card.id}
          size={card.size}
          room={card.room}
          data={card.data as InfoWidgetData | undefined}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'rss':
      widgetContent = (
        <RSSFeedCard
          cardId={card.id}
          inEditMode={isEditMode}
          size={card.size}
          room={card.room}
          data={card.data as RSSCardData | undefined}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          onDataChange={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          tintColor={card.data?.tintColor as string | undefined}
          onTintColorChange={(tintColor) =>
            handleCardUpdate(card.id, { data: { ...card.data, tintColor } })
          }
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'photo':
      widgetContent = (
        <PhotoFrameWidget
          size={card.size}
          room={card.room}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          sourceMode={card.data?.sourceMode as PhotoFrameSourceMode | undefined}
          photoUrls={card.data?.photoUrls as string[] | undefined}
          photoImages={card.data?.photoImages as PhotoFrameImage[] | undefined}
          mediaSourceId={card.data?.mediaSourceId as string | undefined}
          shuffleEnabled={(card.data?.shuffleEnabled as boolean | undefined) ?? true}
          onUpdateUrls={(urls) =>
            handleCardUpdate(card.id, { data: { ...card.data, photoUrls: urls } })
          }
          onSourceModeChange={(sourceMode) =>
            handleCardUpdate(card.id, { data: { ...card.data, sourceMode } })
          }
          onMediaSourceIdChange={(mediaSourceId) =>
            handleCardUpdate(card.id, { data: { ...card.data, mediaSourceId } })
          }
          onShuffleEnabledChange={(shuffleEnabled) =>
            handleCardUpdate(card.id, { data: { ...card.data, shuffleEnabled } })
          }
          tintColor={card.data?.tintColor as string | undefined}
          onTintColorChange={(tintColor) =>
            handleCardUpdate(card.id, { data: { ...card.data, tintColor } })
          }
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'note':
      widgetContent = (
        <NoteWidget
          initialNote={card.data?.note as string}
          onNoteChange={handleNoteChange}
          tintColor={card.data?.tintColor as string | undefined}
          onTintColorChange={(tintColor) =>
            handleCardUpdate(card.id, { data: { ...card.data, tintColor } })
          }
        />
      );
      break;
    case 'battery':
      widgetContent = (
        <BatteryOverviewWidget
          size={card.size}
          room={card.room}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          data={card.data as BatteryOverviewWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'ups':
      widgetContent = (
        <UpsWidget
          size={card.size}
          room={card.room}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          data={card.data as UpsWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'energy-now':
      widgetContent = (
        <EnergyNowDashboardWidget
          size={card.size}
          room={card.room}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          data={card.data as EnergyNowWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'media-stack':
      widgetContent = (
        <MediaStackWidget
          size={card.size}
          room={card.room}
          onRoomChange={(room) => handleCardUpdate(card.id, { room })}
          data={card.data as MediaStackWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'button':
      widgetContent = (
        <ButtonWidget
          size={card.size}
          data={
            card.data as
              | {
                  label?: string;
                  service?: string;
                  entityId?: string;
                  icon?: string;
                  serviceData?: Record<string, unknown>;
                }
              | undefined
          }
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'assist':
      widgetContent = (
        <AssistWidget
          size={card.size}
          data={card.data as AssistWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          isEditMode={isEditMode}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    case 'map':
      widgetContent = (
        <MapWidget
          size={card.size}
          tintColor={card.data?.tintColor as string | undefined}
          markers={
            Array.isArray(card.data?.markers) ? card.data.markers.filter(isMapMarker) : undefined
          }
        />
      );
      break;
    case 'entity':
      widgetContent = (
        <GenericEntityWidget
          size={card.size}
          data={card.data as GenericEntityWidgetData | undefined}
          language={language}
          t={t}
        />
      );
      break;
    case 'history-chart':
      widgetContent = (
        <HistoryChartWidget
          size={card.size}
          data={card.data as HistoryChartWidgetData | undefined}
          onUpdate={(data) => handleCardUpdate(card.id, { data: { ...card.data, ...data } })}
          openSettingsRequestKey={resolvedOpenSettingsRequestKey}
        />
      );
      break;
    default:
      widgetContent = null;
  }

  return (
    <div className="relative h-full">
      <WidgetErrorBoundary fallbackLabel={t('widgets.failed')}>
        <Suspense fallback={<WidgetFallback size={card.size} />}>{widgetContent}</Suspense>
      </WidgetErrorBoundary>
    </div>
  );
}
