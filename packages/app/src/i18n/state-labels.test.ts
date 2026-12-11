import { describe, expect, it } from 'vitest';
import { defaultTranslate } from './default-translate';
import type { TranslateFn } from './i18n-provider';
import { loadMessages } from './messages';
import { translateEntityTypeLabel, translateStateLabel } from './state-labels';

async function createTranslator(language: 'fr'): Promise<TranslateFn> {
  const messages = await loadMessages(language);
  return (key) => messages[key];
}

describe('state labels', () => {
  it('translates known provider state labels', async () => {
    const t = await createTranslator('fr');

    expect(translateStateLabel('Closed', t)).toBe('Fermé');
    expect(translateStateLabel('Clear', t)).toBe('RAS');
    expect(translateStateLabel('Disarmed', t)).toBe('Désarmé');
    expect(translateStateLabel('Armed Away', t)).toBe(t('security.alarm.state.armedAway'));
    expect(translateStateLabel('Home', t)).toBe('À la maison');
  });

  it('translates known entity type labels', async () => {
    const t = await createTranslator('fr');

    expect(translateEntityTypeLabel('Input Boolean', t)).toBe('Interrupteur');
    expect(translateEntityTypeLabel('Door', t)).toBe('Porte');
    expect(translateEntityTypeLabel('script', t)).toBe('Scénario');
  });

  it('keeps unknown values and English labels unchanged', () => {
    expect(translateStateLabel('21.5', defaultTranslate)).toBe('21.5');
    expect(translateStateLabel('Maison', defaultTranslate)).toBe('Maison');
    expect(translateStateLabel('constructor', defaultTranslate)).toBe('constructor');
    expect(translateEntityTypeLabel('toString', defaultTranslate)).toBe('toString');
    expect(translateStateLabel('Closed', defaultTranslate)).toBe('Closed');
    expect(translateEntityTypeLabel('Input Boolean', defaultTranslate)).toBe('Toggle');
  });
});
