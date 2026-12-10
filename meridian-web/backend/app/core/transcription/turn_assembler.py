"""Turn assembler — merges consecutive same-speaker segments into utterance turns."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Tuple
from uuid import uuid4


MAX_GAP_SEC = 2.0


@dataclass
class TurnPart:
    """Реплика внутри хода: нужна, чтобы разрезать ход, когда метка говорящего пришла позже."""

    segment_id: str
    speaker: str
    text: str
    start_time: float
    end_time: float
    wall_clock: datetime
    side: Optional[str] = None


@dataclass
class UtteranceTurn:
    """One speaker's contiguous utterance, assembled from one or more segments."""

    turn_id: str = field(default_factory=lambda: uuid4().hex[:12])
    speaker: str = ""
    text: str = ""
    start_time: float = 0.0
    end_time: float = 0.0
    wall_clock: datetime = field(default_factory=datetime.now)
    segment_count: int = 1
    # Сторона по источнику звука онлайн-встречи ("self" / "opponent"), если известна.
    side: Optional[str] = None
    # Реплики (segment_id), из которых собран ход — фронт по ним показывает язык/перевод/говорящего.
    segment_ids: List[str] = field(default_factory=list)
    # Внутренний состав хода (в wire не уходит); пуст у ходов без segment_id (legacy, rebuild).
    parts: List[TurnPart] = field(default_factory=list)

    def to_wire(self) -> dict:
        return {
            "turn_id": self.turn_id,
            "speaker": self.speaker,
            "text": self.text,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "timestamp": self.wall_clock.strftime("%H:%M:%S"),
            "segment_count": self.segment_count,
            "segment_ids": list(self.segment_ids),
        }


class TurnAssembler:
    """Incrementally merges segments into utterance turns.

    Rule: if next segment has the same speaker and the gap
    (segment.start_time - current_turn.end_time) < MAX_GAP_SEC,
    extend the current turn. Otherwise start a new turn.
    """

    def __init__(self, max_gap: float = MAX_GAP_SEC):
        self._max_gap = max_gap
        self._turns: List[UtteranceTurn] = []
        self._open: Optional[UtteranceTurn] = None

    def push(
        self,
        speaker: str,
        text: str,
        start_time: float,
        end_time: float,
        wall_clock: datetime,
        side: Optional[str] = None,
        segment_id: Optional[str] = None,
    ) -> Tuple[UtteranceTurn, bool]:
        """Feed a new final segment. Returns (turn, is_new_turn).

        Известная и другая сторона начинает новый ход даже при той же метке: распознавание
        без диаризации даёт всем одну метку, и реплики сторон иначе склеились бы в одну.
        """
        if (
            self._open is not None
            and self._open.speaker == speaker
            and (start_time - self._open.end_time) < self._max_gap
            and not (side and self._open.side and side != self._open.side)
        ):
            # Extend current turn
            self._open.text = f"{self._open.text} {text}".strip()
            self._open.end_time = end_time
            self._open.segment_count += 1
            self._open.side = self._open.side or side
            if segment_id:
                self._open.segment_ids.append(segment_id)
                self._open.parts.append(TurnPart(segment_id, speaker, text, start_time, end_time, wall_clock, side))
            return self._open, False

        # Close previous open turn (already in _turns) and start new
        turn = UtteranceTurn(
            speaker=speaker,
            text=text,
            start_time=start_time,
            end_time=end_time,
            wall_clock=wall_clock,
            side=side,
            segment_ids=[segment_id] if segment_id else [],
            parts=[TurnPart(segment_id, speaker, text, start_time, end_time, wall_clock, side)] if segment_id else [],
        )
        self._turns.append(turn)
        self._open = turn
        return turn, True

    def relabel_segment(self, segment_id: str, speaker: str) -> List[UtteranceTurn]:
        """Метка говорящего у уже выданной реплики сменилась: поправить ход, где она лежит.

        Реплики живой встречи коммитятся с одним ключом и склеиваются в ход по паузе, а метка
        диаризации приходит позже. Если после смены все реплики хода с одним ключом — меняем
        speaker хода. Иначе режем ход на непрерывные серии по ключу: первая серия остаётся
        тем же ходом (turn_id), остальные — новые ходы сразу за ним. Возвращает изменённые и
        новые ходы (по каждому нужен turn_update); пусто — ход не найден или нечего менять.
        Ходы без состава (legacy, rebuild) не трогаем.
        """
        turn = next((t for t in reversed(self._turns) if segment_id in t.segment_ids), None)
        if turn is None or len(turn.parts) != len(turn.segment_ids):
            return []
        part = next((p for p in turn.parts if p.segment_id == segment_id), None)
        if part is None or part.speaker == speaker:
            return []
        part.speaker = speaker

        runs: List[List[TurnPart]] = []
        for p in turn.parts:
            if runs and runs[-1][0].speaker == p.speaker:
                runs[-1].append(p)
            else:
                runs.append([p])

        turns = [turn] + [UtteranceTurn(wall_clock=run[0].wall_clock) for run in runs[1:]]
        for t, run in zip(turns, runs):
            t.speaker = run[0].speaker
            t.parts = run
            t.segment_ids = [p.segment_id for p in run]
            t.segment_count = len(run)
            t.text = " ".join(p.text for p in run).strip()
            t.start_time = run[0].start_time
            t.end_time = run[-1].end_time
            t.wall_clock = run[0].wall_clock
            t.side = next((p.side for p in run if p.side), None)
        if len(turns) > 1:
            at = self._turns.index(turn)
            self._turns[at + 1:at + 1] = turns[1:]
            if self._open is turn:
                self._open = turns[-1]
        return turns

    def relabel_speaker(self, old: str, new: str) -> List[UtteranceTurn]:
        """Объединение говорящих: переименовать old → new во всех ходах (и в их составе).

        Ходы остаются теми же (turn_id, границы, открытый ход) — в отличие от relabel_segment
        ничего не режем и не склеиваем. Возвращает изменённые ходы (по каждому нужен turn_update).
        """
        if not old or not new or old == new:
            return []
        changed: List[UtteranceTurn] = []
        for turn in self._turns:
            hit = turn.speaker == old
            for part in turn.parts:
                if part.speaker == old:
                    part.speaker = new
                    hit = True
            if turn.speaker == old:
                turn.speaker = new
            if hit:
                changed.append(turn)
        return changed

    def rebuild(
        self,
        items: List[Tuple[str, str, float, float, datetime]],
    ) -> List[UtteranceTurn]:
        """Rebuild turns from scratch (e.g. after batch finalization).

        Each item is (speaker, text, start_time, end_time, wall_clock).
        """
        self.reset()
        for speaker, text, start_time, end_time, wall_clock in items:
            self.push(speaker, text, start_time, end_time, wall_clock)
        return list(self._turns)

    @property
    def turns(self) -> List[UtteranceTurn]:
        return self._turns

    def reset(self):
        self._turns.clear()
        self._open = None
