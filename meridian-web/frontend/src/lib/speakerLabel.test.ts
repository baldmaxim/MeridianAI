import { describe, it, expect } from 'vitest';
import { formatSpeakerKey } from './speakerLabel';

describe('formatSpeakerKey', () => {
  it('имя из speakerNames приоритетно', () => {
    expect(formatSpeakerKey('s1_speaker_0', { s1_speaker_0: 'Иван' })).toBe('Иван');
    expect(formatSpeakerKey('unknown_speaker', { unknown_speaker: 'Гость' })).toBe('Гость');
  });

  it('метка диаризации → «Спикер N» (с сессией для >1)', () => {
    expect(formatSpeakerKey('s1_speaker_0')).toBe('Спикер 1');
    expect(formatSpeakerKey('s2_speaker_1')).toBe('Спикер 2 (сессия 2)');
  });

  it('Speaker_speaker_N → «Спикер N+1»', () => {
    expect(formatSpeakerKey('Speaker_speaker_0')).toBe('Спикер 1');
    expect(formatSpeakerKey('speaker_2')).toBe('Спикер 3');
  });

  it('unknown_speaker → «Не определён», прочее — как есть', () => {
    expect(formatSpeakerKey('unknown_speaker')).toBe('Не определён');
    expect(formatSpeakerKey('Заказчик')).toBe('Заказчик');
  });
});
