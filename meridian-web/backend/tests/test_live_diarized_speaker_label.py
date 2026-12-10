# -*- coding: utf-8 -*-
"""Живая встреча: метка диаризации продвигается в speaker_label (роли, ходы, БД, подсказки)."""

import asyncio

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.transcription.models import UNKNOWN_SPEAKER, CommittedSegment
from app.core.transcription.turn_assembler import TurnAssembler
from app.database import Base
from app.models.meeting import MeetingSession, TranscriptSegmentRecord
from app.models.meeting_conversation import MeetingSpeakerRole
from app.models.user import User
from app.services import meeting_room as room_mod
from app.services.meeting_room import MeetingRoom
from app.services.session_manager import SessionManager


def _seg(text, start=0.0, end=1.0, **kw):
    return CommittedSegment(text=text, start_time=start, end_time=end, **kw)


def _manager():
    sm = SessionManager(1)
    sent = []

    async def send(data):
        sent.append(data)

    sm.set_ws_send(send)
    return sm, sent


async def _settle():
    await asyncio.sleep(0.05)


# --- продвижение метки ---


async def test_unknown_speaker_promoted_to_diarized_label():
    sm, sent = _manager()
    seg = _seg("Привет")
    sm._on_committed(seg)
    assert seg.speaker_label is None and seg.to_wire()["speaker"] == UNKNOWN_SPEAKER

    sm._on_segment_speaker(seg, "s1_speaker_0")
    await _settle()

    assert seg.speaker_label == "s1_speaker_0" and seg.speaker_label_from_diarization
    assert seg.speaker_id == UNKNOWN_SPEAKER and seg.diarized_speaker == "s1_speaker_0"
    assert seg.to_wire()["speaker"] == "s1_speaker_0"
    assert "speaker_label_from_diarization" not in seg.to_wire_full()
    assert "speaker_label_from_diarization" not in seg.to_dict()
    assert {"type": "segment_speaker", "segment_id": seg.segment_id, "speaker": "s1_speaker_0"} in sent


async def test_manual_and_batch_labels_are_not_overwritten():
    sm, _ = _manager()
    manual = _seg("Да", speaker_label="Иван")
    batch = _seg("Нет", speaker_label="Speaker_speaker_1", speaker_id="Speaker_speaker_1")
    other_engine = _seg("ага", speaker_id="DG_S0")  # не unknown_speaker и без метки
    for seg in (manual, batch, other_engine):
        sm._on_segment_speaker(seg, "s1_speaker_0")
        assert not seg.speaker_label_from_diarization
        assert seg.diarized_speaker == "s1_speaker_0"
    assert manual.speaker_label == "Иван"
    assert batch.speaker_label == "Speaker_speaker_1"
    assert other_engine.speaker_label is None


async def test_merged_label_overwrites_promoted_one():
    sm, _ = _manager()
    seg = _seg("Привет")
    sm._on_committed(seg)
    sm._on_segment_speaker(seg, "s1_speaker_1")
    sm._on_segment_speaker(seg, "s1_speaker_0")  # speakers_merged: метка пересчитана
    assert seg.speaker_label == "s1_speaker_0" and seg.diarized_speaker == "s1_speaker_0"
    assert seg.speaker_label_from_diarization


# --- роль и имя при слиянии ---


async def test_merged_copies_role_and_name_only_when_new_has_none():
    sm, _ = _manager()
    hooked = []
    sm.set_speaker_meta_hook(hooked.append)
    seg = _seg("Привет")
    sm._on_committed(seg)
    sm.set_speaker_role(UNKNOWN_SPEAKER, "self")  # голос по уровням звука до прихода метки
    sm._on_segment_speaker(seg, "s1_speaker_1")
    assert "s1_speaker_1" not in sm.speaker_roles and hooked == []  # с unknown ничего не копируем

    sm.set_speaker_role("s1_speaker_1", "opponent")
    sm.set_speaker_name("s1_speaker_1", "Пётр")
    sm._on_segment_speaker(seg, "s1_speaker_0")
    assert sm.speaker_roles["s1_speaker_0"] == "opponent"
    assert sm.speaker_names["s1_speaker_0"] == "Пётр"
    assert hooked == ["s1_speaker_0"]

    seg2 = _seg("Ещё")
    sm._on_committed(seg2)
    sm._on_segment_speaker(seg2, "s1_speaker_2")
    sm.set_speaker_role("s1_speaker_2", "self")
    sm.set_speaker_name("s1_speaker_2", "Анна")
    sm.set_speaker_role("s1_speaker_3", "opponent")
    sm._on_segment_speaker(seg2, "s1_speaker_0")  # у нового уже есть роль и имя — не трогаем
    assert sm.speaker_roles["s1_speaker_0"] == "opponent"
    assert sm.speaker_names["s1_speaker_0"] == "Пётр"
    assert hooked == ["s1_speaker_0"]


# --- ходы ---


async def test_single_segment_turn_is_relabeled_and_sent():
    sm, sent = _manager()
    seg = _seg("Привет")
    sm._on_committed(seg)
    await _settle()
    turn_id = next(m for m in sent if m["type"] == "turn_update")["turn_id"]
    sent.clear()

    sm._on_segment_speaker(seg, "s1_speaker_0")
    await _settle()

    updates = [m for m in sent if m["type"] == "turn_update"]
    assert len(updates) == 1
    assert updates[0]["turn_id"] == turn_id and updates[0]["speaker"] == "s1_speaker_0"
    assert updates[0]["segment_ids"] == [seg.segment_id]
    assert "parts" not in updates[0]


def test_mixed_turn_is_split_by_speaker():
    asm = TurnAssembler()
    segs = [("a", "t1", 0.0, 1.0), ("b", "t2", 1.2, 2.0), ("c", "t3", 2.2, 3.0), ("d", "t4", 3.2, 4.0)]
    from datetime import datetime
    now = datetime.now()
    for sid, text, start, end in segs:
        asm.push(UNKNOWN_SPEAKER, text, start, end, now, segment_id=sid)
    assert len(asm.turns) == 1
    first = asm.turns[0]

    assert [t.turn_id for t in asm.relabel_segment("a", "s1_speaker_0")] == [first.turn_id, asm.turns[1].turn_id]
    assert [t.speaker for t in asm.turns] == ["s1_speaker_0", UNKNOWN_SPEAKER]
    assert asm.turns[0].segment_ids == ["a"] and asm.turns[1].segment_ids == ["b", "c", "d"]

    changed = asm.relabel_segment("c", "s1_speaker_1")
    assert [t.speaker for t in asm.turns] == ["s1_speaker_0", UNKNOWN_SPEAKER, "s1_speaker_1", UNKNOWN_SPEAKER]
    assert len(changed) == 3
    assert [t.text for t in asm.turns] == ["t1", "t2", "t3", "t4"]
    assert asm.turns[1].end_time == 2.0 and asm.turns[3].start_time == 3.2

    asm.relabel_segment("b", "s1_speaker_0")  # тот же ключ у соседних реплик → отдельные серии остаются
    assert asm.turns[1].speaker == "s1_speaker_0" and asm.turns[1].segment_ids == ["b"]

    # открытый ход — последняя серия; следующая реплика с её ключом склеивается с ней
    assert asm._open is asm.turns[3]
    turn, is_new = asm.push(UNKNOWN_SPEAKER, "t5", 4.2, 5.0, now, segment_id="e")
    assert not is_new and turn is asm.turns[3] and turn.segment_ids == ["d", "e"]
    # а с ключом диаризации — новый ход
    _, is_new = asm.push("s1_speaker_1", "t6", 5.1, 6.0, now, segment_id="f")
    assert is_new


def test_relabel_ignores_unknown_segment_and_turns_without_parts():
    from datetime import datetime
    asm = TurnAssembler()
    asm.push("x", "text", 0.0, 1.0, datetime.now())  # без segment_id (legacy)
    assert asm.relabel_segment("nope", "s1_speaker_0") == []
    assert asm.turns[0].speaker == "x"


async def test_mixed_turn_split_sends_turn_updates():
    sm, sent = _manager()
    a, b = _seg("Первый", 0.0, 1.0), _seg("Второй", 1.2, 2.0)
    sm._on_committed(a)
    sm._on_committed(b)
    assert len(sm._turn_assembler.turns) == 1
    sent.clear()

    sm._on_segment_speaker(a, "s1_speaker_0")
    sm._on_segment_speaker(b, "s1_speaker_1")
    await _settle()

    turns = sm._turn_assembler.turns
    assert [(t.speaker, t.text) for t in turns] == [("s1_speaker_0", "Первый"), ("s1_speaker_1", "Второй")]
    updates = [m for m in sent if m["type"] == "turn_update"]
    assert {m["turn_id"] for m in updates} == {t.turn_id for t in turns}


# --- автоподсказка ---


async def test_hint_check_rescheduled_only_when_role_changed_and_not_buffered(monkeypatch):
    sm, _ = _manager()
    calls = []
    monkeypatch.setattr(sm, "_schedule_hint_check", calls.append)

    plain = _seg("Привет")
    sm._on_committed(plain)
    calls.clear()
    sm._on_segment_speaker(plain, "s1_speaker_0")  # роли нет ни до, ни после
    assert calls == []

    sm.set_speaker_role("s1_speaker_1", "opponent")
    seg = _seg("Цена высокая", 5.0, 6.0)
    sm._on_committed(seg)
    calls.clear()
    sm._on_segment_speaker(seg, "s1_speaker_1")  # роль «оппонент» появилась после метки
    assert calls == [seg]

    sm.set_speaker_role("s1_speaker_2", "opponent")
    buffered = _seg("Скидка", 9.0, 10.0)
    sm._on_committed(buffered)
    sm._hint_buffer.append(buffered)  # ещё не обработана — повтор задвоил бы текст
    calls.clear()
    sm._on_segment_speaker(buffered, "s1_speaker_2")
    assert calls == []


# --- БД и комната ---


@pytest_asyncio.fixture
async def maker(monkeypatch):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(room_mod, "async_session", sm)
    try:
        yield sm
    finally:
        await engine.dispose()


async def _room(sm) -> MeetingRoom:
    async with sm() as db:
        owner = User(email="diar@test.local", password_hash="x", role="user", is_active=True)
        db.add(owner)
        await db.flush()
        meeting = MeetingSession(
            user_id=owner.id, created_by_user_id=owner.id, is_active=True, status="active")
        db.add(meeting)
        await db.commit()
        owner_id, meeting_id = owner.id, meeting.id
    return MeetingRoom(meeting_id=meeting_id, owner_user_id=owner_id, status="active")


async def _drain(room):
    while room._meta_tasks:
        await asyncio.gather(*list(room._meta_tasks))


async def _row(sm, segment_id):
    async with sm() as db:
        return (await db.execute(
            select(TranscriptSegmentRecord).where(TranscriptSegmentRecord.segment_id == segment_id)
        )).scalar_one()


async def test_promoted_label_synced_to_saved_row_but_manual_label_is_not(maker):
    room = await _room(maker)
    promoted, manual = _seg("Привет"), _seg("Да", speaker_label="Иван")
    room.session.committed_segments.extend([promoted, manual])
    await room._persist_segments(close=False)
    assert (await _row(maker, promoted.segment_id)).speaker_label is None

    room.session._on_segment_speaker(promoted, "s1_speaker_0")
    room.session._on_segment_speaker(manual, "s1_speaker_0")
    await _drain(room)
    row = await _row(maker, promoted.segment_id)
    assert (row.speaker_label, row.diarized_speaker, row.speaker_id) == (
        "s1_speaker_0", "s1_speaker_0", UNKNOWN_SPEAKER)
    row = await _row(maker, manual.segment_id)
    assert (row.speaker_label, row.diarized_speaker) == ("Иван", "s1_speaker_0")

    room.session._on_segment_speaker(promoted, "s1_speaker_2")  # speakers_merged
    await _drain(room)
    assert (await _row(maker, promoted.segment_id)).speaker_label == "s1_speaker_2"


async def test_label_promoted_before_persist_is_inserted(maker):
    room = await _room(maker)
    seg = _seg("Привет")
    room.session.committed_segments.append(seg)
    room.session._on_segment_speaker(seg, "s1_speaker_3")
    await _drain(room)
    await room._persist_segments(close=False)
    assert (await _row(maker, seg.segment_id)).speaker_label == "s1_speaker_3"


async def test_merged_role_and_name_persisted_and_broadcast(maker):
    room = await _room(maker)
    broadcasts = []

    async def fake_broadcast(payload, *a, **k):
        broadcasts.append(payload)

    room.broadcast = fake_broadcast
    seg = _seg("Привет")
    room.session.committed_segments.append(seg)
    room.session._on_segment_speaker(seg, "s1_speaker_1")
    room.session.set_speaker_role("s1_speaker_1", "opponent")
    room.session.set_speaker_name("s1_speaker_1", "Пётр")
    room.session._on_segment_speaker(seg, "s1_speaker_0")
    await _drain(room)

    async with maker() as db:
        row = (await db.execute(select(MeetingSpeakerRole).where(
            MeetingSpeakerRole.meeting_id == room.meeting_id,
            MeetingSpeakerRole.speaker_label == "s1_speaker_0"))).scalar_one()
    assert (row.side, row.display_name) == ("opponent", "Пётр")
    payload = next(p for p in broadcasts if p.get("type") == "speaker_roles_updated")
    assert payload["roles"]["s1_speaker_0"] == "opponent" and payload["names"]["s1_speaker_0"] == "Пётр"
