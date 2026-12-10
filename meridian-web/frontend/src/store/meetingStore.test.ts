import { describe, it, expect, beforeEach } from 'vitest';
import { useMeetingStore } from './meetingStore';
import type { CommittedSegmentWire, Suggestion } from '../types';

const initial = useMeetingStore.getState();

describe('meetingStore', () => {
  beforeEach(() => {
    useMeetingStore.getState().reset();
  });

  it('initial state содержит ключи и значения по умолчанию', () => {
    const s = initial;
    for (const key of [
      'isConnected', 'isListening', 'messages', 'committedSegments', 'turns', 'suggestions',
      'currentSuggestionIndex', 'documents', 'meetingStats', 'statusMessage', 'meetingName',
      'negotiationType', 'speakerRoles', 'maxSpeakers', 'conversationTree', 'treePanelOpen',
      'uiMode', 'currentMeetingId', 'participants', 'multiChannelLiveFinalSegments',
      'multiChannelReconciliation', 'transcriptionAuthority', 'reset', 'newMeetingSession',
      'addCommittedSegment', 'addSuggestion', 'setListening',
    ]) {
      expect(s).toHaveProperty(key);
    }
    expect(s.statusMessage).toBe('Готов к работе');
    expect(s.negotiationType).toBe('sale');
    expect(s.maxSpeakers).toBe(3);
    expect(s.currentSuggestionIndex).toBe(-1);
    expect(s.treePanelOpen).toBe(true);
    expect(s.uiMode).toBe('simple');
    expect(s.meetingStats).toEqual({
      positionStrength: 0, suggestionsUsed: 0, activeObjections: 0, meetingStartTime: null,
    });
  });

  it('addCommittedSegment добавляет сегмент и сообщение', () => {
    const seg = {
      segment_id: 'seg-1', speaker: 'A', text: 'привет', timestamp: '10:00',
    } as CommittedSegmentWire;
    useMeetingStore.getState().addCommittedSegment(seg);
    const s = useMeetingStore.getState();
    expect(s.committedSegments).toHaveLength(1);
    expect(s.messages).toEqual([
      { id: 'seg-1', speaker: 'A', text: 'привет', timestamp: '10:00', is_partial: false },
    ]);
  });

  it('перевод и метка говорящего хранятся по segment_id и сбрасываются', () => {
    const st = useMeetingStore.getState();
    st.setSegmentTranslation('seg-1', 'Здравствуйте');
    st.setSegmentSpeaker('seg-1', 's1_speaker_0');
    expect(useMeetingStore.getState().segmentTranslations).toEqual({ 'seg-1': 'Здравствуйте' });
    expect(useMeetingStore.getState().segmentSpeakers).toEqual({ 'seg-1': 's1_speaker_0' });
    useMeetingStore.getState().newMeetingSession();
    expect(useMeetingStore.getState().segmentTranslations).toEqual({});
    expect(useMeetingStore.getState().segmentSpeakers).toEqual({});
  });

  it('segment_speaker меняет unknown_speaker и метку диаризации, ручное не трогает', () => {
    const st = useMeetingStore.getState();
    for (const [id, speaker] of [['a', 'unknown_speaker'], ['b', 's1_speaker_0'], ['c', 'Иван']]) {
      st.addCommittedSegment({ segment_id: id, speaker, text: 'x', timestamp: '10:00' } as CommittedSegmentWire);
    }
    const before = useMeetingStore.getState().committedSegments;
    st.setSegmentSpeaker('a', 's1_speaker_2');
    st.setSegmentSpeaker('b', 's1_speaker_1');
    st.setSegmentSpeaker('c', 's1_speaker_0');
    const s = useMeetingStore.getState();
    expect(s.committedSegments.map((x) => x.speaker)).toEqual(['s1_speaker_2', 's1_speaker_1', 'Иван']);
    expect(s.messages.map((x) => x.speaker)).toEqual(['s1_speaker_2', 's1_speaker_1', 'Иван']);
    expect(s.segmentSpeakers).toEqual({ a: 's1_speaker_2', b: 's1_speaker_1', c: 's1_speaker_0' });
    expect(before[0].speaker).toBe('unknown_speaker');
  });

  it('speaker_merged: ключ from → to в репликах, ходах, ролях и именах', () => {
    const st = useMeetingStore.getState();
    for (const [id, speaker] of [['a', 's1_speaker_0'], ['b', 's2_speaker_1'], ['c', 'Иван']]) {
      st.addCommittedSegment({ segment_id: id, speaker, text: 'x', timestamp: '10:00' } as CommittedSegmentWire);
    }
    st.setSegmentSpeaker('b', 's2_speaker_1');
    st.handleTurnUpdate({ turn_id: 't1', speaker: 's2_speaker_1', text: 'x', start_time: 0, end_time: 1, timestamp: '10:00', segment_count: 1 });
    st.handleTurnUpdate({ turn_id: 't2', speaker: 's1_speaker_0', text: 'y', start_time: 2, end_time: 3, timestamp: '10:00', segment_count: 1 });
    st.setSpeakerRoles({ s2_speaker_1: 'opponent' });
    st.setSpeakerNames({ s2_speaker_1: 'Пётр' });
    useMeetingStore.setState({ treeUnassigned: ['s2_speaker_1', 'Иван'] });

    useMeetingStore.getState().mergeSpeaker('s2_speaker_1', 's1_speaker_0');

    const s = useMeetingStore.getState();
    expect(s.committedSegments.map((x) => x.speaker)).toEqual(['s1_speaker_0', 's1_speaker_0', 'Иван']);
    expect(s.messages.map((x) => x.speaker)).toEqual(['s1_speaker_0', 's1_speaker_0', 'Иван']);
    expect(s.turns.map((x) => x.speaker)).toEqual(['s1_speaker_0', 's1_speaker_0']);
    expect(s.segmentSpeakers).toEqual({ b: 's1_speaker_0' });
    expect(s.speakerRoles).toEqual({ s1_speaker_0: 'opponent' });  // роль переехала: у цели своей не было
    expect(s.speakerNames).toEqual({ s1_speaker_0: 'Пётр' });
    expect(s.treeUnassigned).toEqual(['Иван']);
  });

  it('speaker_merged: роль и имя цели не перетираются, пустой и одинаковый ключ — без изменений', () => {
    const st = useMeetingStore.getState();
    st.setSpeakerRoles({ a: 'self', b: 'opponent' });
    st.setSpeakerNames({ a: 'Анна', b: 'Борис' });
    useMeetingStore.getState().mergeSpeaker('b', 'a');
    expect(useMeetingStore.getState().speakerRoles).toEqual({ a: 'self' });
    expect(useMeetingStore.getState().speakerNames).toEqual({ a: 'Анна' });

    const before = useMeetingStore.getState();
    useMeetingStore.getState().mergeSpeaker('', 'a');
    useMeetingStore.getState().mergeSpeaker('a', 'a');
    expect(useMeetingStore.getState().speakerRoles).toBe(before.speakerRoles);
  });

  it('addSuggestion обновляет индекс, статистику и время', () => {
    useMeetingStore.getState().addSuggestion({ id: 's1' } as unknown as Suggestion);
    const s = useMeetingStore.getState();
    expect(s.suggestions).toHaveLength(1);
    expect(s.currentSuggestionIndex).toBe(0);
    expect(s.meetingStats.suggestionsUsed).toBe(1);
    expect(s.lastSuggestionTime).not.toBeNull();
  });

  it('setListening ставит время старта, reset сбрасывает', () => {
    useMeetingStore.getState().setListening(true);
    expect(useMeetingStore.getState().isListening).toBe(true);
    expect(useMeetingStore.getState().meetingStats.meetingStartTime).not.toBeNull();
    useMeetingStore.getState().setMeetingName('X');
    useMeetingStore.getState().reset();
    const s = useMeetingStore.getState();
    expect(s.isListening).toBe(false);
    expect(s.meetingName).toBe('');
    expect(s.meetingStats.meetingStartTime).toBeNull();
    expect(s.suggestions).toEqual([]);
  });
});
