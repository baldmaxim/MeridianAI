"""Контроль расходов OpenRouter: reasoning, usage-лог, служебная модель, паузы авто-подсказок.

Сеть не используется: OpenAI-клиенты подменяются.
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import get_settings
from app.core.context.meeting_memory import MeetingMemory
from app.core.context.signal_engine import NegotiationSignal, SignalEngineResult
from app.core.context.signal_policy import SignalDecision
from app.core.llm.client import LLMClient
from app.core.transcription.turn_assembler import UtteranceTurn
from app.services.session_manager import SessionManager


# ---------- фейки ответов OpenAI SDK ----------

def _response(content="ok", finish="stop", usage="default"):
    if usage == "default":
        usage = SimpleNamespace(
            prompt_tokens=120, completion_tokens=45,
            completion_tokens_details=SimpleNamespace(reasoning_tokens=30),
            cost=0.00123,
        )
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish)],
        usage=usage,
    )


def _client(reasoning_effort=None, purpose="llm", response=None):
    client = LLMClient(api_key="k", proxy_url="", reasoning_effort=reasoning_effort, purpose=purpose)
    client.async_client = MagicMock()
    client.async_client.chat.completions.create = AsyncMock(return_value=response or _response())
    client.client = MagicMock()
    client.client.chat.completions.create = MagicMock(return_value=response or _response())
    return client


def _usage_records(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("[LLM usage]")]


# ---------- 1. reasoning в extra_body ----------

async def test_reasoning_effort_sent_in_extra_body():
    client = _client(reasoning_effort="minimal")
    await client.get_suggestion_async("p")
    kwargs = client.async_client.chat.completions.create.call_args.kwargs
    assert kwargs["extra_body"] == {"reasoning": {"effort": "minimal"}}


@pytest.mark.parametrize("effort", [None, ""])
async def test_reasoning_not_sent_when_empty(effort):
    client = _client(reasoning_effort=effort)
    await client.get_suggestion_async("p")
    assert "extra_body" not in client.async_client.chat.completions.create.call_args.kwargs


def test_reasoning_sent_in_sync_call():
    client = _client(reasoning_effort="low")
    client.get_suggestion("p")
    kwargs = client.client.chat.completions.create.call_args.kwargs
    assert kwargs["extra_body"] == {"reasoning": {"effort": "low"}}


# ---------- 2. usage-лог ----------

async def test_usage_line_logged_with_cost_and_reasoning(caplog):
    client = _client(purpose="suggestion")
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        await client.get_suggestion_async("секретный текст промпта", max_tokens=600)
    lines = _usage_records(caplog)
    assert lines == [
        "[LLM usage] purpose=suggestion model=google/gemini-3-flash-preview "
        "prompt=120 completion=45 reasoning=30 cost=0.00123 finish=stop"
    ]
    assert "секретный" not in caplog.text


async def test_usage_purpose_override_per_call(caplog):
    client = _client(purpose="suggestion")
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        await client.get_suggestion_async("p", purpose="auto")
    assert "purpose=auto " in _usage_records(caplog)[0]


async def test_usage_missing_values_shown_as_dash(caplog):
    client = _client(response=_response(usage=None))
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        await client.get_suggestion_async("p")
    assert _usage_records(caplog) == [
        "[LLM usage] purpose=llm model=google/gemini-3-flash-preview "
        "prompt=- completion=- reasoning=- cost=- finish=stop"
    ]


async def test_cost_read_from_model_extra(caplog):
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=2, completion_tokens_details=None,
                            model_extra={"cost": 0.5})
    client = _client(response=_response(usage=usage))
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        await client.get_suggestion_async("p")
    assert "cost=0.5" in _usage_records(caplog)[0]


async def test_truncated_warning_on_length(caplog):
    client = _client(purpose="signal", response=_response(content="{", finish="length"))
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        out = await client.get_suggestion_async("p", max_tokens=600)
    assert out == "{"  # поведение не меняется
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].getMessage() == (
        "[LLM usage] truncated purpose=signal model=google/gemini-3-flash-preview max_tokens=600")


async def test_streaming_usage_taken_from_last_chunk(caplog):
    def chunk(text=None, finish=None, usage=None):
        choices = ([SimpleNamespace(delta=SimpleNamespace(content=text), finish_reason=finish)]
                   if (text is not None or finish) else [])
        return SimpleNamespace(choices=choices, usage=usage)

    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=0), cost=0.01)

    async def stream():
        for c in (chunk("a"), chunk("b", finish="stop"), chunk(usage=usage)):
            yield c

    client = _client(reasoning_effort="minimal")
    client.async_client.chat.completions.create = AsyncMock(return_value=stream())
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        parts = [t async for t in client.get_suggestion_streaming_async("p", purpose="strengthen")]
    assert parts == ["a", "ab"]
    kwargs = client.async_client.chat.completions.create.call_args.kwargs
    assert kwargs["stream"] is True and kwargs["extra_body"] == {"reasoning": {"effort": "minimal"}}
    assert _usage_records(caplog) == [
        "[LLM usage] purpose=strengthen model=google/gemini-3-flash-preview "
        "prompt=10 completion=5 reasoning=0 cost=0.01 finish=stop"
    ]


async def test_llm_error_still_returns_none():
    client = _client()
    client.async_client.chat.completions.create = AsyncMock(side_effect=RuntimeError("boom"))
    assert await client.get_suggestion_async("p") is None


# ---------- 3. SessionManager: клиенты ----------

def test_configure_llm_builds_live_and_utility_clients(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_live_reasoning_effort", "minimal")
    monkeypatch.setattr(settings, "llm_utility_model", "google/gemini-2.5-flash-lite")
    monkeypatch.setattr(settings, "llm_utility_reasoning_effort", "")
    sm = SessionManager(1)
    sm.configure_llm("k", "google/gemini-3-flash-preview", 0.7)
    assert sm.llm_client.reasoning_effort == "minimal" and sm.llm_client.purpose == "suggestion"
    assert sm.utility_llm_client.model == "google/gemini-2.5-flash-lite"
    assert sm.utility_llm_client.reasoning_effort is None
    assert sm.utility_llm_client.purpose == "utility"
    # клиент другой модели тоже получает live reasoning
    assert sm._client_for_model("other/model").reasoning_effort == "minimal"
    # роль ставится на оба клиента
    sm.set_role({"name": "Тест"})
    assert sm.utility_llm_client.system_prompt == sm.llm_client.system_prompt


def test_utility_model_empty_falls_back_to_live(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_utility_model", "")
    monkeypatch.setattr(settings, "llm_live_reasoning_effort", "low")
    sm = SessionManager(1)
    sm.configure_llm("k", "live/model", 0.7)
    assert sm.utility_llm_client.model == "live/model"
    assert sm.utility_llm_client.reasoning_effort == "low"


# ---------- 4. авто-карточки ----------

def _cards_json(*cards):
    import json
    return json.dumps({"cards": [
        {"type": t, "priority": p, "title": t, "text": f"фраза {t}", "why": "w",
         "evidence": [{"source": "transcript", "ref": "00:01", "text": "x", "confidence": 0.8}],
         "confidence": 0.8}
        for t, p in cards]})


def _sm_with_sent():
    sm = SessionManager(1)
    sm.llm_client = MagicMock()
    sm.llm_client.model = "m"
    sent = []

    async def fake_send(msg):
        sent.append(msg)
    sm._send_json = fake_send  # type: ignore[method-assign]
    return sm, sent


async def test_auto_drops_disabled_types_and_caps_to_one():
    sm, sent = _sm_with_sent()
    raw = _cards_json(("fixation", 1), ("counter", 3), ("say_now", 2), ("clarify", 1))
    await sm._emit_suggestion_cards(raw, "auto")
    assert len(sent) == 1
    cards = sent[0]["cards"]
    # fixation/clarify вырезаны; из counter(3) и say_now(2) остаётся меньший priority
    assert [c["type"] for c in cards] == ["say_now"]


async def test_auto_cap_disabled_keeps_all_allowed(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "auto_suggestion_max_cards_cap", 0)
    monkeypatch.setattr(settings, "auto_suggestion_disabled_types", "")
    sm, sent = _sm_with_sent()
    await sm._emit_suggestion_cards(_cards_json(("fixation", 1), ("counter", 2)), "auto")
    assert [c["type"] for c in sent[0]["cards"]] == ["fixation", "counter"]


async def test_auto_unparseable_response_is_silent_no_stub():
    sm, sent = _sm_with_sent()
    sm.llm_client.get_suggestion_async = AsyncMock(return_value="это не JSON")  # repair тоже мусор
    await sm._emit_suggestion_cards("не JSON", "auto")
    assert sent == []
    # repair вызван с purpose="repair"
    assert sm.llm_client.get_suggestion_async.call_args.kwargs["purpose"] == "repair"


async def test_manual_unparseable_response_keeps_stub_card():
    sm, sent = _sm_with_sent()
    sm.llm_client.get_suggestion_async = AsyncMock(return_value="и это не JSON")
    await sm._emit_suggestion_cards("не JSON", "manual")
    assert len(sent) == 1 and sent[0]["degraded"] is True


async def test_manual_keeps_disabled_types_and_all_cards():
    sm, sent = _sm_with_sent()
    await sm._emit_suggestion_cards(_cards_json(("fixation", 1), ("clarify", 2)), "manual")
    assert [c["type"] for c in sent[0]["cards"]] == ["fixation", "clarify"]


def test_auto_prompts_forbid_disabled_types_manual_unchanged():
    from app.core.llm.suggestion_prompts import (
        build_auto_cards_prompt, build_auto_cards_prompt_from_signal, build_manual_cards_prompt)
    disabled = ["fixation", "trade_concession", "clarify"]
    p1 = build_auto_cards_prompt("Роль", "kw", "диалог", "", 1, disabled_types=disabled)
    p2 = build_auto_cards_prompt_from_signal(
        "Роль", NegotiationSignal(should_prompt=True), "диалог", "", 1, disabled_types=disabled)
    for p in (p1, p2):
        assert "ЗАПРЕЩЁННЫЕ типы карточек" in p and "fixation, trade_concession, clarify" in p
    assert "ЗАПРЕЩЁННЫЕ" not in build_auto_cards_prompt("Роль", "kw", "диалог", "", 1)
    assert "ЗАПРЕЩЁННЫЕ" not in build_manual_cards_prompt("Роль", "", "диалог", "", 3)


def test_auto_max_cards_respects_cap(monkeypatch):
    sm = SessionManager(1)
    settings = get_settings()
    assert sm._auto_max_cards(settings) == 1  # профиль 2 → потолок 1
    monkeypatch.setattr(settings, "auto_suggestion_max_cards_cap", 0)
    assert sm._auto_max_cards(settings) == settings.suggestion_max_cards_auto


# ---------- 5. пауза по типу ситуации и служебный клиент классификатора ----------

def _signal_sm(monkeypatch, cooldown=150):
    sm = SessionManager(1)
    sm.llm_client = object()
    sm.utility_llm_client = object()
    seen = {"classify_clients": [], "generated": 0}

    async def fake_classify(**kwargs):
        seen["classify_clients"].append(kwargs["llm_client"])
        return SignalEngineResult(
            signal=NegotiationSignal(should_prompt=True, situation_type="price_pressure",
                                     confidence=0.9, actionability=0.9, urgency=0.9))
    monkeypatch.setattr(sm._signal_engine, "classify", fake_classify)

    decision_counter = {"n": 0}

    def fake_decision(sig, result, config):
        decision_counter["n"] += 1
        # разный novelty-ключ каждый раз: проверяем именно пауза по типу, а не по novelty
        return SignalDecision(
            actual_should_prompt=True, would_prompt_without_shadow=True, reason="allowed",
            legacy_fallback_allowed=False, cooldown_key=f"signal:n{decision_counter['n']}",
            score=1.0, threshold_summary={})
    monkeypatch.setattr("app.services.session_manager.evaluate_signal_decision", fake_decision)

    async def fake_generate(sig, recent, doc, speaker_context=""):
        seen["generated"] += 1
    sm._auto_suggestion_from_signal = fake_generate  # type: ignore[method-assign]

    async def noop_status(*_a, **_k):
        return None
    sm._send_analysis_status = noop_status  # type: ignore[method-assign]
    monkeypatch.setattr(get_settings(), "auto_suggestion_trigger_cooldown_seconds", cooldown)
    monkeypatch.setattr(get_settings(), "ai_signal_engine_shadow_mode", False)
    return sm, seen


async def test_classifier_uses_utility_client(monkeypatch):
    sm, seen = _signal_sm(monkeypatch)
    await sm._signal_flow("цена высокая", "диалог", "")
    assert seen["classify_clients"] == [sm.utility_llm_client]


async def test_classifier_falls_back_to_live_client(monkeypatch):
    sm, seen = _signal_sm(monkeypatch)
    sm.utility_llm_client = None
    await sm._signal_flow("цена высокая", "диалог", "")
    assert seen["classify_clients"] == [sm.llm_client]


async def test_trigger_cooldown_suppresses_second_generation(monkeypatch):
    sm, seen = _signal_sm(monkeypatch)
    assert await sm._signal_flow("цена высокая", "диалог", "") is True
    assert await sm._signal_flow("ещё раз про цену", "диалог", "") is True
    assert seen["generated"] == 1  # второй раз тишина без вызова генерации


async def test_trigger_cooldown_expires(monkeypatch):
    sm, seen = _signal_sm(monkeypatch)
    await sm._signal_flow("цена высокая", "диалог", "")
    sm._auto_trigger_cooldown["trigger:price_pressure"] -= 151  # пауза прошла
    await sm._signal_flow("цена высокая", "диалог", "")
    assert seen["generated"] == 2


async def test_trigger_cooldown_zero_disables(monkeypatch):
    sm, seen = _signal_sm(monkeypatch, cooldown=0)
    await sm._signal_flow("цена высокая", "диалог", "")
    await sm._signal_flow("цена высокая", "диалог", "")
    assert seen["generated"] == 2


# ---------- 6. инкрементальная сводка ----------

def _turn(i, text):
    return UtteranceTurn(turn_id=f"t{i}", speaker="SM_0", text=text)


async def test_incremental_summary_sends_only_new_turns_and_previous_summary():
    mem = MeetingMemory(summary_interval=2)
    llm = MagicMock()
    llm.get_suggestion_async = AsyncMock(side_effect=["СВОДКА-1", "СВОДКА-2"])

    for i, text in enumerate(["первая реплика", "вторая реплика"]):
        mem.ingest_turn(_turn(i, text))
    await mem.update_summary(llm)
    first_prompt = llm.get_suggestion_async.call_args_list[0].args[0]
    # последний ход может дописываться — в сводку пока не идёт
    assert "первая реплика" in first_prompt and "вторая реплика" not in first_prompt
    assert "Предыдущая сводка" not in first_prompt
    assert llm.get_suggestion_async.call_args_list[0].kwargs == {"max_tokens": 400, "purpose": "summary"}

    for i, text in enumerate(["третья реплика", "четвёртая реплика"], start=2):
        mem.ingest_turn(_turn(i, text))
    assert mem.needs_summary_update()
    await mem.update_summary(llm)
    second_prompt = llm.get_suggestion_async.call_args_list[1].args[0]
    assert "СВОДКА-1" in second_prompt
    assert "вторая реплика" in second_prompt and "третья реплика" in second_prompt
    assert "первая реплика" not in second_prompt and "четвёртая реплика" not in second_prompt
    assert mem.get_rolling_summary() == "СВОДКА-2"


async def test_incremental_summary_failure_keeps_state():
    mem = MeetingMemory(summary_interval=1)
    llm = MagicMock()
    llm.get_suggestion_async = AsyncMock(side_effect=[None, "СВОДКА"])
    mem.ingest_turn(_turn(0, "реплика один"))
    mem.ingest_turn(_turn(1, "реплика два"))
    await mem.update_summary(llm)  # сбой: ничего не сдвинулось
    assert mem._summarized_upto == 0 and mem._turns_since_summary == 2
    await mem.update_summary(llm)
    retry_prompt = llm.get_suggestion_async.call_args_list[1].args[0]
    assert "реплика один" in retry_prompt  # те же реплики пересчитываются
    assert mem._summarized_upto == 1 and mem._turns_since_summary == 0


async def test_session_summary_uses_utility_client():
    from app.core.transcription.models import CommittedSegment

    for utility in (MagicMock(name="utility"), None):
        sm = SessionManager(1)
        sm.llm_client = MagicMock(name="live")
        sm.utility_llm_client = utility
        update = AsyncMock()
        sm._meeting_memory.update_summary = update  # type: ignore[method-assign]
        sm._meeting_memory.needs_summary_update = lambda: True  # type: ignore[method-assign]

        sm._on_committed(CommittedSegment(speaker_label="SM_0", text="реплика", segment_id="s1"))
        await asyncio.sleep(0)  # create_task(update_summary) стартует
        if sm._hint_debounce_task:
            sm._hint_debounce_task.cancel()

        update.assert_awaited_once_with(utility or sm.llm_client)


# ---------- 7. перевод: reasoning + usage через общий хелпер ----------

def test_translator_sends_reasoning_and_logs_usage(monkeypatch, caplog):
    from app.core.batch.segment_translator import SegmentTranslator

    captured = {}

    def fake_request(self, headers, payload, timeout):
        captured["payload"] = payload
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"message": {"content": '{"0": "Цена высокая"}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3,
                      "completion_tokens_details": {"reasoning_tokens": 0}, "cost": 0.0002},
        }
        return resp
    monkeypatch.setattr(SegmentTranslator, "_request_with_retry", fake_request)

    translator = SegmentTranslator("k", reasoning_effort="minimal")
    with caplog.at_level(logging.INFO, logger="meridian.llm"):
        out = translator._translate_chunk([(0, "Fiyat yüksek")], 10)
    assert out == {0: "Цена высокая"}
    assert captured["payload"]["reasoning"] == {"effort": "minimal"}
    assert _usage_records(caplog) == [
        "[LLM usage] purpose=translate model=google/gemini-3-flash-preview "
        "prompt=7 completion=3 reasoning=0 cost=0.0002 finish=stop"
    ]

    translator = SegmentTranslator("k", reasoning_effort="")
    translator._translate_chunk([(0, "Fiyat yüksek")], 10)
    assert "reasoning" not in captured["payload"]
