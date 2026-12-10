# -*- coding: utf-8 -*-
"""«Объединить с…»: ключи диаризации одного человека сливаются в один (память, БД, роли, рассылка)."""

import asyncio

import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.transcription.models import UNKNOWN_SPEAKER, CommittedSegment
from app.database import Base
from app.models.meeting import MeetingSession, TranscriptSegmentRecord
from app.models.meeting_conversation import MeetingSpeakerRole
from app.models.user import User
from app.services import meeting_room as room_mod
from app.services.meeting_room import MeetingRoom
from app.services.session_manager import SessionManager

A, B = "s1_speaker_0", "s2_speaker_1"


def _seg(text, start=0.0, end=1.0, **kw):
    return CommittedSegment(text=text, start_time=start, end_time=end, **kw)


def _manager():
    sm = SessionManager(1)
    sent = []

    async def send(data):
        sent.append(data)

    sm.set_ws_send(send)
    return sm, sent


def _diarized(sm, text, label, start, end):
    seg = _seg(text, start, end)
    sm._on_committed(seg)
    sm._on_segment_speaker(seg, label)
    return seg


async def _settle():
    await asyncio.sleep(0.05)


# --- SessionManager ---


async def test_merge_relabels_segments_and_keeps_turn_whole():
    sm, sent = _manager()
    segs = [_seg("раз", 0.0, 1.0, speaker_label=A), _seg("два", 1.2, 2.0, speaker_label=A),
            _seg("три", 2.2, 3.0, speaker_label=A), _seg("четыре", 3.2, 4.0, speaker_label=B)]
    for seg in segs:
        sm._on_committed(seg)
    a1, a2, a3, b1 = segs
    assert [t.speaker for t in sm._turn_assembler.turns] == [A, B]
    first_turn_id = sm._turn_assembler.turns[0].turn_id
    await _settle()
    sent.clear()

    assert sm.merge_speaker(B, A) == A
    await _settle()

    assert [s.speaker_label for s in (a1, a2, a3, b1)] == [A] * 4
    turns = sm._turn_assembler.turns
    assert [t.speaker for t in turns] == [A, A]  # ходы не режутся и не склеиваются
    assert turns[0].turn_id == first_turn_id and turns[0].segment_ids == [a1.segment_id, a2.segment_id, a3.segment_id]
    updates = [m for m in sent if m["type"] == "turn_update"]
    assert {m["turn_id"] for m in updates} == {turns[1].turn_id} and updates[0]["speaker"] == A


async def test_merge_moves_role_and_name_only_when_target_has_none():
    sm, _ = _manager()
    sm.set_speaker_role(B, "opponent")
    sm.set_speaker_name(B, "Пётр")
    assert sm.merge_speaker(B, A) == A
    assert sm.speaker_roles == {A: "opponent"} and sm.speaker_names == {A: "Пётр"}

    sm.set_speaker_role("s3_speaker_2", "self")
    sm.set_speaker_name("s3_speaker_2", "Анна")
    assert sm.merge_speaker("s3_speaker_2", A) == A  # у цели уже есть своё — не перетираем
    assert sm.speaker_roles == {A: "opponent"} and sm.speaker_names == {A: "Пётр"}


async def test_alias_maps_later_segments_and_late_diarization_events():
    sm, sent = _manager()
    keep = _diarized(sm, "Привет", A, 0.0, 1.0)
    old = _diarized(sm, "Здрасте", B, 1.5, 2.0)
    sm.set_speaker_role(A, "self")
    assert sm.merge_speaker(B, A) == A
    await _settle()
    sent.clear()

    late = _seg("Новая", 5.0, 6.0)
    sm._on_committed(late)
    assert late.speaker_label is None  # unknown_speaker не слит
    sm._on_segment_speaker(late, B)  # диаризация шлёт старую метку
    await _settle()
    assert late.speaker_label == A and late.diarized_speaker == A
    assert {"type": "segment_speaker", "segment_id": late.segment_id, "speaker": A} in sent

    sm._on_segment_speaker(old, B)  # повтор старой метки не возвращает ключ и не воскрешает роль
    assert old.speaker_label == A and B not in sm.speaker_roles and B not in sm.speaker_names

    manual = _seg("Ручная", 8.0, 9.0, speaker_id=B)  # реплика, ключ которой — speaker_id, тоже ложится на цель
    sm._on_committed(manual)
    assert manual.speaker_label == A
    assert keep.speaker_label == A


async def test_chain_repoints_aliases():
    sm, _ = _manager()
    assert sm.merge_speaker("x", B) == B
    assert sm.merge_speaker(B, A) == A
    assert sm.resolve_speaker_alias("x") == A and sm.resolve_speaker_alias(B) == A
    assert sm.merge_speaker(A, B) is None  # B уже слит в A: цель резолвится в A, сам в себя нельзя
    assert sm.merge_speaker(B, A) == A  # повтор безвреден


async def test_invalid_input_rejected():
    sm, sent = _manager()
    seg = _diarized(sm, "Привет", A, 0.0, 1.0)
    for src, dst in [("", A), (A, ""), ("  ", A), (A, A), (A, " " + A + " "), (A, UNKNOWN_SPEAKER)]:
        assert sm.merge_speaker(src, dst) is None
    assert seg.speaker_label == A and sm._speaker_aliases == {}


async def test_unknown_speaker_source_relabels_without_alias():
    sm, _ = _manager()
    pending = _seg("Без метки")
    sm._on_committed(pending)
    assert sm.merge_speaker(UNKNOWN_SPEAKER, A) == A
    assert pending.speaker_label == A
    assert sm._speaker_aliases == {}
    later = _seg("Потом", 5.0, 6.0)
    sm._on_committed(later)
    assert later.speaker_label is None  # новые реплики по-прежнему ждут свою метку диаризации


# --- комната: БД и рассылка ---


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
        owner = User(email="merge@test.local", password_hash="x", role="user", is_active=True)
        db.add(owner)
        await db.flush()
        meeting = MeetingSession(
            user_id=owner.id, created_by_user_id=owner.id, is_active=True, status="active")
        db.add(meeting)
        await db.commit()
        owner_id, meeting_id = owner.id, meeting.id
    return MeetingRoom(meeting_id=meeting_id, owner_user_id=owner_id, status="active")


async def _row(sm, segment_id):
    async with sm() as db:
        return (await db.execute(
            select(TranscriptSegmentRecord).where(TranscriptSegmentRecord.segment_id == segment_id)
        )).scalar_one()


async def _roles(sm, meeting_id):
    async with sm() as db:
        rows = (await db.execute(select(MeetingSpeakerRole).where(
            MeetingSpeakerRole.meeting_id == meeting_id))).scalars().all()
    return {r.speaker_label: (r.side, r.display_name) for r in rows}


async def test_room_merge_updates_db_roles_and_broadcasts(maker):
    room = await _room(maker)
    broadcasts = []

    async def fake_broadcast(payload, *a, **k):
        broadcasts.append(payload)

    room.broadcast = fake_broadcast
    promoted = _diarized(room.session, "Привет", B, 0.0, 1.0)
    manual = _seg("Да", 2.0, 3.0, speaker_label=B)  # ручная метка, флаг диаризации не стоит
    by_id = _seg("Ага", 4.0, 5.0, speaker_id=B)  # ключ — speaker_id, метки нет
    other = _diarized(room.session, "Нет", A, 6.0, 7.0)
    room.session._committed_segments.extend([manual, by_id])
    await room._persist_segments(close=False)
    room.session.set_speaker_role(B, "opponent")
    room.session.set_speaker_name(B, "Пётр")
    await room._persist_speaker_role(B, "opponent", None, display_name="Пётр", set_display_name=True)
    broadcasts.clear()

    await room._merge_speaker("c1", {"type": "merge_speaker", "from_label": B, "to_label": A})

    for seg in (promoted, manual, by_id, other):
        assert (await _row(maker, seg.segment_id)).speaker_label == A
    assert (await _row(maker, by_id.segment_id)).speaker_id == B  # исходный speaker_id не трогаем
    assert await _roles(maker, room.meeting_id) == {A: ("opponent", "Пётр")}
    assert room.session.speaker_roles == {A: "opponent"}
    merged = [p for p in broadcasts if p.get("type") == "speaker_merged"]
    assert merged == [{"type": "speaker_merged", "from_label": B, "to_label": A}]
    roles = [p for p in broadcasts if p.get("type") == "speaker_roles_updated"]
    assert roles and roles[-1]["roles"] == {A: "opponent"} and roles[-1]["names"] == {A: "Пётр"}


async def test_room_merge_ignores_invalid_input(maker):
    room = await _room(maker)
    broadcasts = []

    async def fake_broadcast(payload, *a, **k):
        broadcasts.append(payload)

    room.broadcast = fake_broadcast
    seg = _diarized(room.session, "Привет", A, 0.0, 1.0)
    for msg in (
        {"from_label": "", "to_label": A},
        {"from_label": A, "to_label": ""},
        {"from_label": A, "to_label": A},
        {"from_label": A, "to_label": UNKNOWN_SPEAKER},
        {"from_label": None, "to_label": A},
        {"from_label": 5, "to_label": A},
        {"to_label": A},
    ):
        await room._merge_speaker("c1", {"type": "merge_speaker", **msg})
    assert broadcasts == [] and seg.speaker_label == A


async def test_merge_speaker_goes_through_dispatcher(maker):
    room = await _room(maker)
    sent = []

    async def fake_broadcast(payload, *a, **k):
        sent.append(payload)

    room.broadcast = fake_broadcast
    seg = _diarized(room.session, "Привет", B, 0.0, 1.0)
    await room._dispatch_client_message("c1", {"type": "merge_speaker", "from_label": B, "to_label": A})
    assert seg.speaker_label == A
    assert any(p.get("type") == "speaker_merged" for p in sent)
