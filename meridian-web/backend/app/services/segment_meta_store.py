"""Язык, перевод и метка говорящего реплики → колонки transcript_segments.

Реплика сохраняется в БД пачкой (при закрытии/опустевшей комнате), а перевод и метка
диаризации приходят позже — поэтому уже сохранённые строки досинхронизируются точечным UPDATE.
"""

import asyncio
import logging
from typing import Any, Callable, Optional

from sqlalchemy import and_, or_, update

from ..models.meeting import TranscriptSegmentRecord

logger = logging.getLogger("meridian.segment_meta")

MetaTuple = tuple[Optional[str], Optional[str], Optional[str], Optional[str]]
_EMPTY: MetaTuple = (None, None, None, None)
META_COLUMNS = ("language", "translation", "diarized_speaker", "speaker_label")
LANGUAGE_MAX = 16
DIARIZED_SPEAKER_MAX = 64
SPEAKER_LABEL_MAX = 100


def _clean(value: Any, limit: Optional[int] = None) -> Optional[str]:
    text = str(value).strip() if value else ""
    if not text:
        return None
    return text[:limit] if limit else text


def segment_meta(seg: Any) -> MetaTuple:
    """(language, translation, diarized_speaker, speaker_label) сегмента; пусто → None.

    speaker_label — только если он продвинут из диаризации: ручные и батч-метки уже в строке БД,
    их из памяти не переписываем.
    """
    promoted = getattr(seg, "speaker_label_from_diarization", False)
    return (
        _clean(getattr(seg, "language", None), LANGUAGE_MAX),
        _clean(getattr(seg, "translation", None)),
        _clean(getattr(seg, "diarized_speaker", None), DIARIZED_SPEAKER_MAX),
        _clean(getattr(seg, "speaker_label", None), SPEAKER_LABEL_MAX) if promoted else None,
    )


class SegmentMetaSync:
    """Следит за тем, что из language/translation/diarized_speaker/speaker_label уже лежит в БД."""

    def __init__(self, meeting_id: int) -> None:
        self._meeting_id = meeting_id
        self._written: dict[str, MetaTuple] = {}  # segment_id → что записано в строке БД
        self._lock = asyncio.Lock()

    def mark_inserted(self, seg: Any) -> None:
        """Строка только что вставлена с текущими полями сегмента."""
        self._written[seg.segment_id] = segment_meta(seg)

    def mark_existing(self, segment_ids: set[str]) -> None:
        """Строки уже были в БД — что в них лежит, неизвестно (считаем пустыми)."""
        for segment_id in segment_ids:
            self._written.setdefault(segment_id, _EMPTY)

    async def flush(self, session_factory: Callable, segments: list) -> None:
        """UPDATE сохранённых строк, у которых поля сегмента изменились. Ошибки — только в лог."""
        async with self._lock:
            changed = []
            for seg in list(segments):
                known = self._written.get(seg.segment_id)
                meta = segment_meta(seg)
                if known is not None and meta != known and meta != _EMPTY:
                    changed.append((seg.segment_id, meta))
            if not changed:
                return
            try:
                async with session_factory() as db:
                    for segment_id, meta in changed:
                        # None не затирает уже записанное (строки десктопа/реплея, поздний порядок событий)
                        values = {
                            name: value
                            for name, value in zip(META_COLUMNS, meta)
                            if value is not None
                        }
                        await db.execute(
                            update(TranscriptSegmentRecord)
                            .where(TranscriptSegmentRecord.session_id == self._meeting_id,
                                   TranscriptSegmentRecord.segment_id == segment_id)
                            .values(**values)
                        )
                    await db.commit()
                for segment_id, meta in changed:
                    self._written[segment_id] = meta
            except Exception as e:
                logger.warning("[room %s] обновление языка/перевода реплик не записано: %s",
                               self._meeting_id, type(e).__name__)

    async def relabel_speaker(self, session_factory: Callable, old: str, new: str) -> bool:
        """Объединение говорящих: у сохранённых реплик ключ old → new. Ошибка — в лог, False.

        Под тем же замком, что и flush: уже начатая запись не вернёт старую метку.
        Ключ реплики — speaker_label, а при пустой метке — speaker_id.
        """
        async with self._lock:
            try:
                async with session_factory() as db:
                    await db.execute(
                        update(TranscriptSegmentRecord)
                        .where(
                            TranscriptSegmentRecord.session_id == self._meeting_id,
                            or_(
                                TranscriptSegmentRecord.speaker_label == old,
                                and_(
                                    or_(TranscriptSegmentRecord.speaker_label.is_(None),
                                        TranscriptSegmentRecord.speaker_label == ""),
                                    TranscriptSegmentRecord.speaker_id == old,
                                ),
                            ),
                        )
                        .values(speaker_label=new[:SPEAKER_LABEL_MAX])
                    )
                    await db.commit()
                return True
            except Exception as e:
                logger.warning("[room %s] объединение говорящих в БД не записано: %s",
                               self._meeting_id, type(e).__name__)
                return False
