import { useMemo } from 'react';
import { useMeetingStore } from '../../store/meetingStore';
import { toPublicSpeakerSide } from '../../lib/speakerSides';
import { collectSpeakers } from './collectSpeakers';

export interface ISpeakerList {
  /** Метки спикеров в стабильном порядке (по имени), чтобы строки не «прыгали» при назначении. */
  speakers: string[];
  assignedCount: number;
  unassignedCount: number;
}

/** Все распознанные спикеры встречи (реплики, дерево, стороны, имена) — те же источники, что и раньше. */
export const useSpeakerList = (): ISpeakerList => {
  const turns = useMeetingStore((s) => s.turns);
  const messages = useMeetingStore((s) => s.messages);
  const committedSegments = useMeetingStore((s) => s.committedSegments);
  const treeUnassigned = useMeetingStore((s) => s.treeUnassigned);
  const speakerRoles = useMeetingStore((s) => s.speakerRoles);
  const speakerNames = useMeetingStore((s) => s.speakerNames);

  const speakers = useMemo(() => {
    return collectSpeakers({ turns, messages, committedSegments, treeUnassigned, speakerRoles, speakerNames });
  }, [turns, messages, committedSegments, treeUnassigned, speakerRoles, speakerNames]);

  const assignedCount = speakers.filter((s) => toPublicSpeakerSide(speakerRoles[s]) !== '').length;
  return { speakers, assignedCount, unassignedCount: speakers.length - assignedCount };
};
