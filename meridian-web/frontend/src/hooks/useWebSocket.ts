import { useRef, useCallback, useEffect } from 'react';
import { useMeetingStore } from '../store/meetingStore';
import type { WSMessageFromServer, WSMessageToServer, PublicSpeakerSide, SpeakerSegmentCorrection } from '../types';
import { toPublicSpeakerSide } from '../lib/speakerSides';
import { ClockSyncController } from '../lib/clockSync';

function getWsBase() {
  const env = import.meta.env.VITE_WS_URL;
  if (env) return env;
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}`;
}

interface ConnectOpts {
  meetingId?: number;
  deviceRole?: 'desktop' | 'phone' | 'viewer' | 'participant';
}

export function useWebSocket(onMeetingClosed?: (reason?: string) => void) {
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const closedIntentionally = useRef(false);
  const connectOpts = useRef<ConnectOpts>({});
  const clockRef = useRef<ClockSyncController | null>(null);
  // колбэк держим в ref, чтобы не пересоздавать connect/handleMessage
  const onMeetingClosedRef = useRef(onMeetingClosed);
  useEffect(() => { onMeetingClosedRef.current = onMeetingClosed; }, [onMeetingClosed]);

  function handleMessage(data: WSMessageFromServer) {
    const s = useMeetingStore.getState();

    switch (data.type) {
      case 'transcript':
        if (data.is_partial) {
          s.updatePartial({
            id: '',
            speaker: data.speaker,
            text: data.text,
            timestamp: data.timestamp,
            is_partial: true,
          });
        } else {
          // Legacy format (Deepgram/Gemini) — add as regular message
          // For ElevenLabs, committed_transcript handles this
          s.clearPartial();
          s.addMessage({
            id: '',
            speaker: data.speaker,
            text: data.text,
            timestamp: data.timestamp,
            is_partial: false,
          });
        }
        break;

      case 'committed_transcript':
        // ElevenLabs committed segment with word-level data
        s.clearPartial();
        s.addCommittedSegment({
          segment_id: data.segment_id,
          segment_key: data.segment_key ?? data.segment_id,
          speaker: data.speaker,
          text: data.text,
          words: data.words,
          start_time: data.start_time,
          end_time: data.end_time,
          confidence: data.confidence,
          timestamp: data.timestamp,
          server_ts_ms: data.server_ts_ms,
          language: data.language ?? null,
        });
        if (data.diarized_speaker) s.setSegmentSpeaker(data.segment_id, data.diarized_speaker);
        break;

      case 'segment_translation':
        s.setSegmentTranslation(data.segment_id, data.text);
        break;

      case 'segment_speaker':
        s.setSegmentSpeaker(data.segment_id, data.speaker);
        break;

      case 'speaker_merged':
        s.mergeSpeaker(data.from_label, data.to_label);
        break;

      case 'batch_finalized':
        s.replaceBatchSegments(data.segments);
        break;

      case 'suggestion':
        if (data.cards && data.cards.length > 0) {
          // Этап 6: структурированные карточки
          for (const card of data.cards) {
            s.addSuggestion({
              text: card.text,
              is_auto: card.source_mode === 'auto',
              timestamp: new Date(),
              type: card.type,
              trigger: card.trigger ?? undefined,
              confidence: Math.round(card.confidence * 100),
              card,
            });
          }
        } else {
          // backward-compat: старый формат
          s.addSuggestion({
            text: data.text,
            is_auto: data.is_auto,
            timestamp: new Date(),
            type: data.suggestion_type,
            trigger: data.trigger,
            confidence: data.confidence,
            context_info: data.context_info,
          });
        }
        break;

      case 'strengthen_summary':
        for (const card of data.cards) {
          s.addSuggestion({
            text: card.text, is_auto: false, timestamp: new Date(),
            type: card.type, confidence: Math.round(card.confidence * 100), card,
          });
        }
        break;

      case 'analysis_status':
        s.setAnalysisStatus(data.status);
        break;

      case 'suggestion_chunk':
        s.setStreamingText(data.text);
        break;

      case 'suggestion_loading':
        if (data.loading) {
          s.setStreamingText(null);
        }
        s.setSuggestionLoading(data.loading);
        if (!data.loading) {
          s.setAnalysisStatus(null);
          if (s.currentStreamingText) {
            s.addSuggestion({
              text: s.currentStreamingText,
              is_auto: false,
              timestamp: new Date(),
              type: 'priority',
            });
          }
        }
        break;

      case 'strengthen_loading':
        if (data.loading) {
          s.setStreamingText(null);
        }
        s.setStrengthenLoading(data.loading);
        if (!data.loading) {
          s.setAnalysisStatus(null);
          if (s.currentStreamingText) {
            s.addSuggestion({
              text: s.currentStreamingText,
              is_auto: false,
              timestamp: new Date(),
              type: 'priority',
            });
          }
        }
        break;

      case 'meeting_context':
      case 'meeting_context_updated': {
        // Снапшот при join (meeting_context) применяем всегда; эхо собственных
        // правок (meeting_context_updated) не должно затирать поля, пока юзер
        // печатает — иначе символы пропадают/нельзя укоротить.
        const isEcho = data.type === 'meeting_context_updated';
        if (isEcho && Date.now() - s.contextEditedAt < 2000) break;
        if (data.title) s.setMeetingName(data.title);
        s.setMeetingTopic(data.topic);
        s.setMeetingNotes(data.notes);
        s.setNegotiationType(data.negotiation_type);
        s.setMeetingRole(data.meeting_role);
        s.setOpponentWeaknesses(data.opponent_weaknesses);
        break;
      }

      case 'meeting_saved':
        s.setMeetingSavedId(data.meeting_id);
        break;

      // --- Этап 2: MeetingRoom / multi-device ---
      case 'room_joined':
        s.setCurrentMeetingId(data.meeting_id);
        s.setRoomJoined({
          connectionId: data.connection_id,
          deviceRole: data.device_role,
          canSendAudio: data.can_send_audio,
          activeAudioSource: data.active_audio_source,
        });
        break;

      case 'device_joined':
        s.setStatus('Подключено устройство к встрече');
        break;

      case 'device_left':
        break;

      // Задача 3: авторитетный снапшот участников комнаты (бейдж в шапке, авто-обновление)
      case 'room_participants':
        s.setParticipants(data.participants);
        break;

      case 'recording_status':
        s.setRecording(data.recording);
        s.setActiveAudioSource(data.active_audio_source);
        // Задача 2b: кто пишет + когда стартовала запись (для таймера/шапки наблюдателя)
        s.setRecordingMeta({
          userLabel: data.recording ? (data.active_audio_user_label ?? null) : null,
          startedAtMs: data.recording ? (data.recording_started_at_ms ?? null) : null,
        });
        if (data.recording) s.setRecordPermissionDenied(false);
        break;

      case 'audio_source_busy':
        s.setError('Источник аудио занят другим устройством');
        break;

      case 'record_permission_denied':
        s.setRecordPermissionDenied(true);
        s.setListening(false);
        s.setError(data.message);
        break;

      case 'phone_recording_started':
        s.setPhoneRecording(true);
        s.setRecording(true);
        break;

      case 'phone_recording_stopped':
        s.setPhoneRecording(false);
        break;

      case 'audio_source_disconnected':
        s.setActiveAudioSource(null);
        s.setRecording(false);
        s.setListening(false);
        s.setRecordingMeta({ userLabel: null, startedAtMs: null });
        s.setStatus('Источник аудио отключился');
        break;

      case 'room_status':
        if (data.status === 'finalized') s.setStatus('Встреча завершена');
        break;

      case 'meeting_closed':
        // Встреча удалена — гасим reconnect, закрываем сокет, чистим стор, на главный экран
        closedIntentionally.current = true;
        if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
        try { wsRef.current?.close(); } catch { /* ignore */ }
        wsRef.current = null;
        s.reset();
        s.setStatus('Встреча удалена');
        onMeetingClosedRef.current?.(data.reason);
        break;

      case 'speaker_roles_updated': {
        // Нормализуем к двум публичным сторонам (защита от legacy backend rows/клиентов)
        const normalized: Record<string, PublicSpeakerSide> = {};
        Object.entries(data.roles || {}).forEach(([speaker, side]) => {
          const publicSide = toPublicSpeakerSide(side as string);
          if (publicSide) normalized[speaker] = publicSide;
        });
        s.setSpeakerRoles(normalized);
        if (data.names) {
          const names: Record<string, string> = {};
          Object.entries(data.names).forEach(([label, name]) => {
            if (name) names[label] = name as string;
          });
          s.setSpeakerNames(names);
        }
        break;
      }

      case 'speaker_corrections_updated': {
        const map: Record<string, SpeakerSegmentCorrection> = {};
        (data.corrections || []).forEach((c) => { map[c.segment_key] = c; });
        s.setSpeakerCorrections(map);
        break;
      }

      case 'meeting_settings_updated': {
        if (typeof data.diarization_max_speakers === 'number') {
          s.setMaxSpeakers(data.diarization_max_speakers);
        }
        break;
      }

      case 'segment_side_hint':
        // Этап 9: observer-подсказка стороны реплики (эфемерная, не авто-применяется)
        s.addSegmentHint(data);
        break;

      case 'turn_update':
        s.handleTurnUpdate({
          turn_id: data.turn_id,
          speaker: data.speaker,
          text: data.text,
          start_time: data.start_time,
          end_time: data.end_time,
          timestamp: data.timestamp,
          segment_count: data.segment_count,
          segment_ids: data.segment_ids,
        });
        break;

      case 'turns_reset':
        s.resetTurns();
        break;

      case 'conversation_tree_updated':
        s.upsertConversationTopic(data.topic, data.tree_version);
        break;

      // Этап 9.1: device clock sync
      case 'clock_pong':
        clockRef.current?.handlePong(data);
        break;

      case 'clock_sync_status':
        // server-подтверждённый отчёт (quality пересчитан сервером) — он авторитетен
        s.setDeviceSync({
          offsetMs: data.offset_ms,
          rttMs: data.rtt_ms,
          quality: data.quality,
          samples: data.samples_count,
          lastSyncMs: Date.now(),
        });
        break;

      // Этап 9.2: сводка secondary audio shadow треков комнаты
      case 'secondary_shadow_track':
        s.setShadowTracks(data.tracks);
        break;

      // Этап 9.3: сводка выравнивания multi-source ingest
      case 'multi_source_alignment':
        s.setIngestAlignment(data);
        break;

      // Этап 9.6: realtime multi-channel live STT shadow
      case 'multi_channel_live_state': {
        // eslint-disable-next-line @typescript-eslint/no-unused-vars -- type отбрасываем деструктуризацией
        const { type: _t, ...state } = data;
        s.setMultiChannelLiveState(state);
        break;
      }
      case 'multi_channel_live_result':
        if (data.result && Number.isFinite(data.result.start_server_ms)
            && Number.isInteger(data.result.channel_index)) {
          s.upsertMultiChannelLiveResult(data.result);
        }
        break;
      case 'multi_channel_live_snapshot':
        s.setMultiChannelLiveSnapshot({
          state: data.state,
          final_segments: data.final_segments || [],
          latest_interim_by_channel: data.latest_interim_by_channel || {},
        });
        break;

      // Этап 9.7: channel-aware reconciliation
      case 'multi_channel_reconciliation_state':
      case 'multi_channel_reconciliation_snapshot':
        s.setMultiChannelReconciliation(data.state ?? null);
        break;

      // Этап 9.8: production cutover (авторитетный источник транскрипта)
      case 'transcription_authority_state': {
        // eslint-disable-next-line @typescript-eslint/no-unused-vars -- type отбрасываем деструктуризацией
        const { type: _t, ...state } = data;
        s.setTranscriptionAuthority(state);
        break;
      }
      case 'transcription_authority_error':
        s.setTranscriptionAuthorityError({ code: data.code, message: data.message });
        if (data.state) s.setTranscriptionAuthority(data.state);
        break;

      case 'error':
        s.setError(data.message);
        break;

      case 'status':
        s.setStatus(data.message);
        break;
    }
  }

  const connect = useCallback(function connectImpl(opts?: ConnectOpts) {
    const token = localStorage.getItem('token');
    if (!token) return;
    if (opts) connectOpts.current = opts;

    const { meetingId, deviceRole = 'desktop' } = connectOpts.current;
    closedIntentionally.current = false;
    // Этап 2: по возможности подключаемся к конкретной встрече; иначе — legacy fallback
    const url = meetingId != null
      ? `${getWsBase()}/ws/meetings/${meetingId}?token=${token}&device_role=${deviceRole}`
      : `${getWsBase()}/ws/meeting?token=${token}`;
    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onopen = () => {
      const s = useMeetingStore.getState();
      s.setConnected(true);
      s.setStatus('Подключено к серверу');
      s.setError(null);
      // Этап 9.1: синхронизация часов устройства с backend
      clockRef.current?.stop();
      clockRef.current = new ClockSyncController({
        send: (m) => { if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(m)); },
        onResult: (st) => useMeetingStore.getState().setDeviceSync(st),
      });
      clockRef.current.start();
      // Этап 9.6/9.7: после (ре)коннекта запросить актуальные snapshot'ы
      try { ws.send(JSON.stringify({ type: 'multi_channel_live_get_snapshot' })); } catch { /* ignore */ }
      try { ws.send(JSON.stringify({ type: 'multi_channel_reconciliation_get_snapshot' })); } catch { /* ignore */ }
      // Этап 9.8: актуальное состояние авторитетного источника транскрипта
      try { ws.send(JSON.stringify({ type: 'get_transcription_authority' })); } catch { /* ignore */ }
    };

    ws.onclose = () => {
      const s = useMeetingStore.getState();
      s.setConnected(false);
      s.setRoomConnected(false);
      s.setStatus('Отключено от сервера');
      clockRef.current?.stop();
      clockRef.current = null;
      // Auto-reconnect only if not intentionally closed
      if (!closedIntentionally.current) {
        reconnectTimer.current = setTimeout(() => connectImpl(), 3000);
      }
    };

    ws.onerror = () => {
      useMeetingStore.getState().setError('Ошибка WebSocket соединения');
    };

    ws.onmessage = (event) => {
      if (typeof event.data === 'string') {
        try {
          const data: WSMessageFromServer = JSON.parse(event.data);
          handleMessage(data);
        } catch {
          console.error('Invalid WS message:', event.data);
        }
      }
    };
  }, []);

  const disconnect = useCallback(() => {
    closedIntentionally.current = true;
    if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
    if (wsRef.current) {
      wsRef.current.close();
      wsRef.current = null;
    }
    useMeetingStore.getState().setConnected(false);
  }, []);

  const sendJSON = useCallback((msg: WSMessageToServer) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify(msg));
    }
  }, []);

  const sendBinary = useCallback((data: ArrayBuffer) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(data);
    }
  }, []);

  // Возврат вкладки из фона: таймер reconnect (setTimeout) в фоне «засыпает», поэтому
  // при возврате в видимость немедленно переподключаемся, если сокет мёртв и закрытие
  // не было намеренным. connectOpts.current хранит последние meetingId/role.
  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState !== 'visible') return;
      if (closedIntentionally.current) return;
      const ws = wsRef.current;
      if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
        if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
        connect();
      }
    };
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, [connect]);

  useEffect(() => {
    return () => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
      clockRef.current?.stop();
      clockRef.current = null;
    };
  }, []);

  return { connect, disconnect, sendJSON, sendBinary, ws: wsRef };
}
