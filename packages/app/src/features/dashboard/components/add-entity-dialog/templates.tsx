import type { TranslateFn } from '@navet/app/hooks';
import { ChartLine, Zap as EnergyIcon, Gauge, MessageCircle, Sparkles } from 'lucide-react';
import type { SVGProps } from 'react';
import type { ButtonWidgetData } from '../widgets/button-widget';
import type { CardTemplate } from './types';

function BatteryIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <rect x="2" y="7" width="16" height="10" rx="2" />
      <path d="M22 11v2" />
    </svg>
  );
}

function UpsIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <rect x="3" y="4" width="18" height="16" rx="3" />
      <path d="M8 8h8" />
      <path d="M8 12h4" />
      <path d="M16 10v4" />
      <path d="M14 12h4" />
    </svg>
  );
}

function Zap(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z" />
    </svg>
  );
}

function Newspaper(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2" />
      <path d="M18 14h-8" />
      <path d="M15 18h-5" />
      <path d="M10 6h8v4h-8V6Z" />
    </svg>
  );
}

function Image(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <rect width="18" height="18" x="3" y="3" rx="2" ry="2" />
      <circle cx="9" cy="9" r="2" />
      <path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21" />
    </svg>
  );
}

function StickyNote(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <path d="M15.5 3H5a2 2 0 0 0-2 2v14c0 1.1.9 2 2 2h14a2 2 0 0 0 2-2V8.5L15.5 3Z" />
      <path d="M15 3v6h6" />
      <path d="M10 16s.8 1 2 1c1.3 0 2-1 2-1" />
      <path d="M8 13h0" />
      <path d="M16 13h0" />
    </svg>
  );
}

function MapPinIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      {...props}
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
    >
      <path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z" />
      <circle cx="12" cy="10" r="3" />
    </svg>
  );
}

function createScenePresetData(t: TranslateFn): Record<string, unknown> {
  const data = {
    label: t('deviceType.scene'),
    service: 'scene.turn_on',
    icon: 'Sparkles',
  } satisfies ButtonWidgetData & Record<string, unknown>;

  return data;
}

export function createCardTemplates(t: TranslateFn): CardTemplate[] {
  return [
    {
      id: 'info',
      cardType: 'info',
      nameKey: 'dashboard.addCard.templates.info.name',
      descriptionKey: 'dashboard.addCard.templates.info.description',
      icon: <Gauge className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['extra-small', 'small', 'medium', 'large'],
    },
    {
      id: 'rss',
      cardType: 'rss',
      nameKey: 'dashboard.addCard.templates.rss.name',
      descriptionKey: 'dashboard.addCard.templates.rss.description',
      icon: <Newspaper className="w-5 h-5" />,
      defaultSize: 'large',
      supportedSizes: ['medium', 'large'],
    },
    {
      id: 'photo',
      cardType: 'photo',
      nameKey: 'dashboard.addCard.templates.photo.name',
      descriptionKey: 'dashboard.addCard.templates.photo.description',
      icon: <Image className="w-5 h-5" />,
      defaultSize: 'large',
      supportedSizes: ['small', 'medium', 'large', 'extra-large'],
    },
    {
      id: 'note',
      cardType: 'note',
      nameKey: 'dashboard.addCard.templates.note.name',
      descriptionKey: 'dashboard.addCard.templates.note.description',
      icon: <StickyNote className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large', 'extra-large'],
    },
    {
      id: 'battery',
      cardType: 'battery',
      nameKey: 'dashboard.addCard.templates.battery.name',
      descriptionKey: 'dashboard.addCard.templates.battery.description',
      icon: <BatteryIcon className="w-5 h-5" />,
      defaultSize: 'large',
      supportedSizes: ['small', 'medium', 'large'],
    },
    {
      id: 'ups',
      cardType: 'ups',
      nameKey: 'dashboard.addCard.templates.ups.name',
      descriptionKey: 'dashboard.addCard.templates.ups.description',
      icon: <UpsIcon className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large'],
    },
    {
      id: 'energy-now',
      cardType: 'energy-now',
      nameKey: 'dashboard.addCard.templates.energyNow.name',
      descriptionKey: 'dashboard.addCard.templates.energyNow.description',
      icon: <EnergyIcon className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large'],
    },
    {
      id: 'energy-metric',
      cardType: 'info',
      nameKey: 'dashboard.addCard.templates.energyMetric.name',
      descriptionKey: 'dashboard.addCard.templates.energyMetric.description',
      icon: <EnergyIcon className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large'],
      initialData: {
        sensorCategoryFilter: 'energy',
      },
    },
    {
      id: 'history-chart',
      cardType: 'history-chart',
      nameKey: 'dashboard.addCard.templates.historyChart.name',
      descriptionKey: 'dashboard.addCard.templates.historyChart.description',
      icon: <ChartLine className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large'],
    },
    {
      id: 'button',
      cardType: 'button',
      nameKey: 'dashboard.addCard.templates.button.name',
      descriptionKey: 'dashboard.addCard.templates.button.description',
      icon: <Zap className="w-5 h-5" />,
      defaultSize: 'small',
      supportedSizes: ['tiny', 'extra-small', 'small'],
    },
    {
      id: 'assist',
      cardType: 'assist',
      nameKey: 'dashboard.addCard.templates.assist.name',
      descriptionKey: 'dashboard.addCard.templates.assist.description',
      icon: <MessageCircle className="w-5 h-5" />,
      defaultSize: 'small',
      supportedSizes: ['tiny', 'extra-small', 'small'],
      initialData: { providerId: 'home_assistant' },
    },
    {
      id: 'scene',
      cardType: 'button',
      nameKey: 'dashboard.addCard.templates.scene.name',
      descriptionKey: 'dashboard.addCard.templates.scene.description',
      icon: <Sparkles className="w-5 h-5" />,
      defaultSize: 'small',
      supportedSizes: ['tiny', 'extra-small', 'small'],
      initialData: createScenePresetData(t),
    },
    {
      id: 'map',
      cardType: 'map',
      nameKey: 'dashboard.addCard.templates.map.name',
      descriptionKey: 'dashboard.addCard.templates.map.description',
      icon: <MapPinIcon className="w-5 h-5" />,
      defaultSize: 'medium',
      supportedSizes: ['small', 'medium', 'large'],
    },
  ];
}
