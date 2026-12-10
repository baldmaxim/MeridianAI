import type { StateCreator } from 'zustand';
import type { IMeetingStore, ITranscriptSlice } from './types';
import { isDiarizedLabel } from '../../lib/segmentMeta';
import { UNKNOWN_SPEAKER } from '../../lib/speakerLabel';

let messageCounter = 0;

const canPromoteSpeaker = (current: string): boolean =>
  current === UNKNOWN_SPEAKER || isDiarizedLabel(current);

export const createTranscriptSlice: StateCreator<IMeetingStore, [], [], ITranscriptSlice> = (set) => ({
  messages: [],
  committedSegments: [],
  addMessage: (msg) =>
    set((s) => ({
      messages: [...s.messages, { ...msg, id: msg.id || String(++messageCounter) }],
    })),
  segmentTranslations: {},
  segmentSpeakers: {},
  setSegmentTranslation: (segmentId, text) =>
    set((s) => ({ segmentTranslations: { ...s.segmentTranslations, [segmentId]: text } })),
  setSegmentSpeaker: (segmentId, speaker) =>
    set((s) => ({
      segmentSpeakers: { ...s.segmentSpeakers, [segmentId]: speaker },
      // Метка диаризации становится ключом реплики, только если ключ ещё «не определён» или сам был меткой.
      committedSegments: s.committedSegments.map((seg) =>
        seg.segment_id === segmentId && canPromoteSpeaker(seg.speaker) ? { ...seg, speaker } : seg),
      messages: s.messages.map((m) =>
        m.id === segmentId && canPromoteSpeaker(m.speaker) ? { ...m, speaker } : m),
    })),
  mergeSpeaker: (from, to) =>
    set((s) => {
      if (!from || !to || from === to) return {};
      const swap = (speaker: string): string => (speaker === from ? to : speaker);
      const speakerRoles = { ...s.speakerRoles };
      if (from in speakerRoles && !(to in speakerRoles)) speakerRoles[to] = speakerRoles[from];
      delete speakerRoles[from];
      const speakerNames = { ...s.speakerNames };
      if (from in speakerNames && !(to in speakerNames)) speakerNames[to] = speakerNames[from];
      delete speakerNames[from];
      return {
        committedSegments: s.committedSegments.map((seg) => (seg.speaker === from ? { ...seg, speaker: to } : seg)),
        messages: s.messages.map((m) => (m.speaker === from ? { ...m, speaker: to } : m)),
        turns: s.turns.map((t) => (t.speaker === from ? { ...t, speaker: to } : t)),
        segmentSpeakers: Object.fromEntries(
          Object.entries(s.segmentSpeakers).map(([id, speaker]) => [id, swap(speaker)])),
        treeUnassigned: s.treeUnassigned.filter((name) => name !== from),
        speakerRoles,
        speakerNames,
      };
    }),
  addCommittedSegment: (seg) =>
    set((s) => ({
      committedSegments: [...s.committedSegments, seg],
      // Also add to messages for backward-compat display
      messages: [...s.messages, {
        id: seg.segment_id,
        speaker: seg.speaker,
        text: seg.text,
        timestamp: seg.timestamp,
        is_partial: false,
      }],
    })),
  replaceBatchSegments: (segs) =>
    set({
      committedSegments: segs,
      messages: segs.map((seg) => ({
        id: seg.segment_id,
        speaker: seg.speaker,
        text: seg.text,
        timestamp: seg.timestamp,
        is_partial: false,
      })),
      turns: [],
      segmentTranslations: {},
      segmentSpeakers: {},
    }),
  partialMessage: null,
  updatePartial: (msg) =>
    set({ partialMessage: { ...msg, id: msg.id || 'partial' } }),
  clearPartial: () =>
    set({ partialMessage: null }),

  turns: [],
  handleTurnUpdate: (turn) =>
    set((s) => {
      const idx = s.turns.findIndex((t) => t.turn_id === turn.turn_id);
      if (idx >= 0) {
        const updated = [...s.turns];
        updated[idx] = turn;
        return { turns: updated };
      }
      // Новый ход (в т.ч. отрезанный по метке диаризации) — по времени начала, а не в конец
      const at = s.turns.findIndex((t) => t.start_time > turn.start_time);
      if (at < 0) return { turns: [...s.turns, turn] };
      return { turns: [...s.turns.slice(0, at), turn, ...s.turns.slice(at)] };
    }),
  resetTurns: () => set({ turns: [] }),
});
