import {
  type CardSize,
  getCardSizeOverlayStyle,
} from '@navet/app/components/shared/card-size-selector';
import { useTheme } from '@navet/app/hooks';
import type { Meta, StoryObj } from '@storybook/react-vite';
import { HistoryChartCardView } from './widgets/history-chart-card-view';
import type { HistoryChartPoint, HistoryChartRange } from './widgets/history-chart-data';
import type { HistoryChartStatus } from './widgets/use-history-chart-data';

type HistoryChartStoryArgs = {
  size: Extract<CardSize, 'small' | 'medium' | 'large'>;
  status: HistoryChartStatus;
  range: HistoryChartRange;
};

const HOUR_MS = 60 * 60 * 1000;
const STORY_START_MS = Date.UTC(2026, 11, 3);

const STORY_POINTS: HistoryChartPoint[] = Array.from({ length: 48 }, (_, index) => ({
  timestampMs: STORY_START_MS + index * HOUR_MS,
  value: Math.round((21.4 + 1.1 * Math.sin(((index - 9) / 24) * 2 * Math.PI)) * 10) / 10,
}));

function HistoryChartStoryFrame({ size, status, range }: HistoryChartStoryArgs) {
  const { accentColor } = useTheme();

  return (
    <div style={getCardSizeOverlayStyle(size)}>
      <HistoryChartCardView
        size={size}
        status={status}
        title="Living Room Temperature"
        value="22.4 °C"
        range={range}
        points={status === 'ready' ? STORY_POINTS : []}
        accentColor={accentColor}
        onChooseSensor={() => {}}
      />
    </div>
  );
}

const meta = {
  title: 'Cards/Custom/History Chart',
  component: HistoryChartStoryFrame,
  tags: ['autodocs'],
  argTypes: {
    size: { control: 'select', options: ['small', 'medium', 'large'] },
    status: {
      control: 'select',
      options: ['idle', 'unsupported', 'loading', 'ready', 'empty', 'error'],
    },
    range: { control: 'select', options: ['24h', '48h', '7d', '30d'] },
  },
  args: { size: 'medium', status: 'ready', range: '48h' },
  parameters: {
    docs: {
      description: {
        component:
          'History chart custom card. Shows one sensor’s recorded averages as a line, using the shared `TrendSparkline` inside the same `BaseCard` layout as Energy Now.',
      },
    },
  },
} satisfies Meta<HistoryChartStoryArgs>;

export default meta;

type Story = StoryObj<HistoryChartStoryArgs>;

export const Playground: Story = {};

export const Small: Story = { args: { size: 'small' } };

export const Medium: Story = { args: { size: 'medium' } };

export const Large: Story = { args: { size: 'large' } };

export const ChooseSensor: Story = { args: { status: 'idle' } };

export const Loading: Story = { args: { status: 'loading' } };

export const NoHistory: Story = { args: { status: 'empty' } };

export const Failed: Story = { args: { status: 'error' } };

export const Unsupported: Story = { args: { status: 'unsupported' } };
