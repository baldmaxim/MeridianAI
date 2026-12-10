// Единое отображение ключа говорящего (turn.speaker / ключ ролей) во всех панелях встречи.
import { formatDiarizedSpeaker, isDiarizedLabel } from './segmentMeta';

/** Ключ реплики, у которой говорящий ещё не определён диаризацией. */
export const UNKNOWN_SPEAKER = 'unknown_speaker';

const SPEAKER_NUM_RE = /^(?:speaker[_\s-]*)+(\d+)$/i;

/** «Speaker_speaker_0» → «Спикер 1», «s2_speaker_1» → «Спикер 2 (сессия 2)»; прочие метки (имена) — как есть. */
export const humanSpeakerLabel = (label: string): string => {
  const raw = label.trim();
  if (isDiarizedLabel(raw)) return formatDiarizedSpeaker(raw);
  const m = SPEAKER_NUM_RE.exec(raw);
  return m ? `Спикер ${Number(m[1]) + 1}` : label;
};

/** Подпись ключа говорящего: имя из speakerNames, иначе «Спикер N» / «Не определён» / ключ как есть. */
export const formatSpeakerKey = (key: string, names?: Record<string, string>): string => {
  const name = names?.[key]?.trim();
  if (name) return name;
  if (key === UNKNOWN_SPEAKER) return 'Не определён';
  return humanSpeakerLabel(key);
};
