import { describe, it, expect } from 'vitest';
import { collectSpeakers } from './collectSpeakers';

const empty = { turns: [], messages: [], committedSegments: [], treeUnassigned: [], speakerRoles: {}, speakerNames: {} };

describe('collectSpeakers', () => {
  it('unknown_speaker без реплик не показывается, даже если есть роль/имя', () => {
    const list = collectSpeakers({
      ...empty,
      turns: [{ speaker: 's1_speaker_0' }],
      treeUnassigned: ['unknown_speaker'],
      speakerRoles: { unknown_speaker: 'self' },
      speakerNames: { unknown_speaker: 'Гость' },
    });
    expect(list).toEqual(['s1_speaker_0']);
  });

  it('unknown_speaker с репликой показывается', () => {
    expect(collectSpeakers({ ...empty, messages: [{ speaker: 'unknown_speaker' }] })).toEqual(['unknown_speaker']);
    expect(collectSpeakers({ ...empty, committedSegments: [{ speaker: 'unknown_speaker' }] })).toEqual(['unknown_speaker']);
  });

  it('роли и имена остальных ключей сохраняются', () => {
    expect(collectSpeakers({ ...empty, speakerRoles: { Иван: 'self' } })).toEqual(['Иван']);
  });
});
