import { UNKNOWN_SPEAKER } from '../../lib/speakerLabel';

interface ISpeakerSources {
  turns: { speaker?: string }[];
  messages: { speaker?: string }[];
  committedSegments: { speaker?: string }[];
  treeUnassigned: string[];
  speakerRoles: Record<string, unknown>;
  speakerNames: Record<string, string>;
}

/**
 * Метки спикеров встречи в стабильном порядке (по имени).
 * «Не определён» (unknown_speaker) показываем, только пока есть реплика с этим ключом:
 * роль или имя, оставшиеся от прошлых реплик, его не удерживают.
 */
export const collectSpeakers = ({
  turns, messages, committedSegments, treeUnassigned, speakerRoles, speakerNames,
}: ISpeakerSources): string[] => {
  const set = new Set<string>();
  turns.forEach((t) => t.speaker && set.add(t.speaker));
  messages.forEach((m) => m.speaker && set.add(m.speaker));
  committedSegments.forEach((s) => { if (s.speaker) set.add(s.speaker); });
  const hasUnknown = set.has(UNKNOWN_SPEAKER);
  treeUnassigned.forEach((n) => n && set.add(n));
  Object.keys(speakerRoles).forEach((n) => n && set.add(n));
  Object.keys(speakerNames).forEach((n) => n && set.add(n));
  if (!hasUnknown) set.delete(UNKNOWN_SPEAKER);
  return Array.from(set).sort((a, b) => a.localeCompare(b, 'ru', { numeric: true }));
};
