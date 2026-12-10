//! Meeting mode: hours-long recording of one or two channels straight to disk,
//! phrase-by-phrase recognition while it goes on, and a local database of
//! meetings, segments and notes. Everything works offline.
//!
//! Threads of an active meeting:
//!
//! ```text
//! capture (per channel) -> ChannelPipe: PCM file, then ChanMsg
//!   -> phrase cutter (per channel, VAD) -> PhraseQueue
//!   -> recognizer (one) -> meetings.db + `meeting-segment`
//! ticker: `meeting-levels` ~10 Hz, queue length and device errors
//! ```
//!
//! With the online recognition (the default) there is no cutter and no
//! recognizer: the audio goes to disk and, mixed, to the server over a
//! WebSocket (`live_stream.rs`); the phrases come back into the same database.
//! Without a link the meeting is recorded like a dictaphone.

mod adopt;
mod api;
mod capture;
mod channel;
mod db;
mod db_context;
mod db_documents;
mod db_live;
mod db_pauses;
mod db_recluster;
mod db_sync;
mod db_transcriptions;
mod db_voices;
mod documents;
mod echo;
mod exit;
mod live_commands;
mod live_conn;
mod live_inbox;
mod live_mix;
mod live_proto;
mod live_proxy;
mod live_report;
mod live_stream;
mod live_types;
mod loopback;
mod queries;
mod recognizer;
mod segmenter;
mod session;
mod silence;
mod sleep;
mod sink;
mod storage;
mod supervisor;
#[cfg(test)]
mod tests;
mod timeline;
mod transcriptions;
pub mod voice;
mod voices;
mod workers;

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::Duration;

use anyhow::Result;
use chrono::{Local, SecondsFormat, Utc};
use log::{info, warn};
use tauri::AppHandle;
use tauri_specta::Event;

pub use adopt::AdoptedMeeting;
pub use api::{
    ActiveMeetingState, AudioFile, CaptureDevices, MeetingDetails, MeetingLevels, MeetingSegment,
    MeetingSegmentRemoved, MeetingState, MeetingStateKind, MeetingSystemSilent, MeetingVoices,
    NoteInput, StartMeetingRequest,
};
pub use capture::CaptureDevice;
pub use db::{CaptureMode, MeetingDb, MeetingInfo, MeetingStatus, Note, Segment};
pub use db_documents::{DocumentRow, QueuedDocument, DOC_ERROR, DOC_PENDING};
pub use db_transcriptions::{
    StoredTranscript, TranscriptSegment, TranscriptionDetail, TranscriptionItem, TranscriptionRow,
    TR_ERROR, TR_PROCESSING, TR_QUEUED,
};
pub use db_voices::MeetingVoice;
pub use documents::AddDocumentsResult;
pub use live_types::{
    LiveParticipant, MeetingLive, MeetingParticipants, MeetingPartial, MeetingSpeakerRoles,
    MeetingSuggestion, MeetingSuggestionLoading,
};
use session::{Session, Slot};
pub use storage::export_channel_wav;
pub use transcriptions::{audio_mime, delete_local_copy, TranscriptionsChanged};

/// How long `stop` waits for the queue to drain before giving up on the rest.
const DRAIN_TIMEOUT: Duration = Duration::from_secs(60);
/// `meeting-levels` rate.
const TICK: Duration = Duration::from_millis(100);

const CHANNEL_MIC: &str = "mic";
const CHANNEL_SYSTEM: &str = "system";
const CHANNEL_MIXED: &str = "mixed";
const AUDIO_CHANNELS: [&str; 2] = [CHANNEL_MIC, CHANNEL_SYSTEM];

/// Oldest macOS where `handy-cpal` records system sound (Core Audio tap + aggregate device).
#[cfg_attr(not(any(target_os = "macos", test)), allow(dead_code))]
const MACOS_SYSTEM_AUDIO_MIN: (u32, u32) = (14, 6);

/// Whether this OS can capture what the computer plays: Windows and Linux always,
/// macOS from 14.6 (checked at run time: the app itself starts on macOS 10.15).
pub(crate) fn system_audio_supported() -> bool {
    #[cfg(target_os = "macos")]
    {
        static SUPPORTED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
        *SUPPORTED.get_or_init(|| {
            macos_product_version()
                .and_then(|v| parse_os_version(&v))
                .is_some_and(|v| v >= MACOS_SYSTEM_AUDIO_MIN)
        })
    }
    #[cfg(not(target_os = "macos"))]
    {
        true
    }
}

/// `kern.osproductversion`, e.g. "14.6.1".
#[cfg(target_os = "macos")]
fn macos_product_version() -> Option<String> {
    let name = c"kern.osproductversion";
    let mut buf = [0u8; 32];
    let mut len = buf.len();
    // SAFETY: `name` is NUL-terminated; `buf`/`len` describe a writable buffer.
    let status = unsafe {
        libc::sysctlbyname(
            name.as_ptr(),
            buf.as_mut_ptr().cast(),
            &mut len,
            std::ptr::null_mut(),
            0,
        )
    };
    if status != 0 {
        return None;
    }
    let text = std::str::from_utf8(&buf[..len.min(buf.len())]).ok()?;
    Some(text.trim_end_matches('\0').trim().to_string())
}

/// "14.6.1" -> (14, 6); "15" -> (15, 0).
#[cfg_attr(not(any(target_os = "macos", test)), allow(dead_code))]
fn parse_os_version(text: &str) -> Option<(u32, u32)> {
    let mut parts = text.trim().split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = match parts.next() {
        Some(p) => p.parse().ok()?,
        None => 0,
    };
    Some((major, minor))
}

/* ------------------------------ helpers ------------------------------ */

fn now_iso() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

fn short_id() -> String {
    uuid::Uuid::new_v4().simple().to_string()[..16].to_string()
}

/// A project's name as stored: trimmed, `None` when empty.
fn clean_name(name: Option<&str>) -> Option<String> {
    name.map(str::trim)
        .filter(|name| !name.is_empty())
        .map(str::to_string)
}

/// The server takes at most this many characters of each context field.
const MAX_NEGOTIATION_TYPE_CHARS: usize = 50;
const MAX_CONTEXT_TEXT_CHARS: usize = 4000;

/// A context field as stored: as written, cut to the server's limit, `None`
/// when empty.
fn clean_context(value: Option<&str>, max_chars: usize) -> Option<String> {
    value
        .filter(|text| !text.trim().is_empty())
        .map(|text| text.chars().take(max_chars).collect())
}

fn io_err(e: impl std::fmt::Display) -> String {
    e.to_string()
}

/// Marks meetings left in `recording` by a crash or a kill as `interrupted`,
/// with the time of their last audio and the duration the files add up to.
pub fn recover_interrupted(db: &MeetingDb, meetings_root: &Path) -> Result<usize> {
    let ids = db.recording_meeting_ids()?;
    for id in &ids {
        let audio = storage::audio_dir(meetings_root, id);
        let duration = AUDIO_CHANNELS
            .iter()
            .map(|channel| storage::channel_duration_seconds(&audio, channel))
            .fold(0.0, f64::max);
        let ended_at = storage::last_audio_write(&audio)
            .map(|time| {
                chrono::DateTime::<Utc>::from(time).to_rfc3339_opts(SecondsFormat::Millis, true)
            })
            .or_else(|| db.get_meeting(id).ok().flatten().map(|m| m.started_at))
            .unwrap_or_else(now_iso);
        db.finish_meeting(id, MeetingStatus::Interrupted, &ended_at, duration)?;
    }
    Ok(ids.len())
}

/// Channels of the meeting that have audio on disk, with the size of their WAV.
pub fn recorded_channels(meetings_root: &Path, meeting_id: &str) -> Vec<(&'static str, u64)> {
    let audio = storage::audio_dir(meetings_root, meeting_id);
    AUDIO_CHANNELS
        .iter()
        .filter(|channel| !storage::list_pieces(&audio, channel).is_empty())
        .map(|channel| (*channel, storage::channel_wav_size(&audio, channel)))
        .collect()
}

#[cfg(test)]
pub(crate) fn resume_blocker_for_tests(meeting: &MeetingInfo) -> Option<&'static str> {
    resume_blocker(meeting, false)
}

#[cfg(test)]
pub(crate) fn resume_blocker_reopened_for_tests(meeting: &MeetingInfo) -> Option<&'static str> {
    resume_blocker(meeting, true)
}

/// Writes `samples` as the meeting's audio for `channel` (a test fixture).
#[cfg(test)]
pub(crate) fn write_test_audio(
    meetings_root: &Path,
    meeting_id: &str,
    channel: &str,
    samples: &[i16],
) {
    let audio = storage::audio_dir(meetings_root, meeting_id);
    let mut writer = storage::PcmWriter::new(&audio, channel, 16_000).expect("writer");
    writer.write(samples).expect("write");
    writer.finish().expect("finish");
}

fn meeting_duration(meetings_root: &Path, meeting_id: &str) -> f64 {
    let audio = storage::audio_dir(meetings_root, meeting_id);
    AUDIO_CHANNELS
        .iter()
        .map(|channel| storage::channel_duration_seconds(&audio, channel))
        .fold(0.0, f64::max)
}

/// Why a meeting cannot be continued, if it cannot. A stopped or interrupted
/// meeting can. One the server has finalized can only be continued after the
/// server took it back (`reopened`, see `commands::meetings::resume_meeting`).
pub(crate) fn resume_blocker(meeting: &MeetingInfo, reopened: bool) -> Option<&'static str> {
    if meeting.status == MeetingStatus::Recording {
        return Some("Встреча уже записывается");
    }
    if meeting.sync_state != "synced" {
        return None;
    }
    if meeting.server_meeting_id.is_none() {
        return Some("Встреча отправлена на сервер без номера: начните новую");
    }
    // На сервере она финализирована: новых фраз он не примет, пока не вернёт её в работу.
    (!reopened).then_some("Встреча уже отправлена на сервер: сначала её нужно вернуть в работу")
}

pub struct MeetingManager {
    app: AppHandle,
    db: Arc<MeetingDb>,
    root: PathBuf,
    slot: Mutex<Slot>,
    /// The voice model, loaded by the first meeting that needs it; `None`
    /// inside: it could not be loaded and voices stay off.
    voice_embedder: Arc<OnceLock<Option<Arc<voice::VoiceEmbedder>>>>,
}

impl MeetingManager {
    pub fn new(app: &AppHandle) -> Result<Self> {
        let root = crate::portable::app_data_dir(app)?.join("meetings");
        std::fs::create_dir_all(&root)?;
        let db = MeetingDb::open(&crate::portable::app_data_dir(app)?.join("meetings.db"))?;
        let cut_off = db.recording_meeting_ids()?;
        let recovered = recover_interrupted(&db, &root)?;
        // Their index entry (made by a note while recording) lacks the last phrases.
        for id in &cut_off {
            if let Err(e) = db.index_local_meeting(id) {
                warn!("Cannot index meeting {id}: {e:#}");
            }
        }
        if recovered > 0 {
            info!("{recovered} meeting(s) were interrupted by the previous exit");
        }
        // Meetings from before the search index (or cut off): index them now.
        match db.index_missing_local() {
            Ok(0) => {}
            Ok(count) => info!("{count} meeting(s) added to the search index"),
            Err(e) => warn!("Cannot build the search index: {e:#}"),
        }
        Ok(Self {
            app: app.clone(),
            db: Arc::new(db),
            root,
            slot: Mutex::new(Slot::Idle),
            voice_embedder: Arc::new(OnceLock::new()),
        })
    }

    /// Brings the meeting's entry in the search index up to date. A failure
    /// only costs the search, so it is logged and not reported.
    fn reindex(&self, id: &str) {
        if let Err(e) = self.db.index_local_meeting(id) {
            warn!("Cannot index meeting {id}: {e:#}");
        }
    }

    /// The meetings database, shared with the sync.
    pub fn db(&self) -> Arc<MeetingDb> {
        Arc::clone(&self.db)
    }

    /// The folder with the meetings' audio.
    pub fn root(&self) -> &Path {
        &self.root
    }

    fn slot(&self) -> MutexGuard<'_, Slot> {
        self.slot.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn emit_state(
        &self,
        kind: MeetingStateKind,
        meeting_id: &str,
        queue_len: usize,
        channel: Option<&str>,
        message: Option<String>,
    ) {
        let _ = MeetingState {
            kind,
            meeting_id: meeting_id.to_string(),
            queue_len: queue_len as u32,
            channel: channel.map(str::to_string),
            message,
        }
        .emit(&self.app);
    }

    /* -------------------------- start / resume -------------------------- */

    /// A new meeting, recording.
    pub fn start_meeting(&self, request: StartMeetingRequest) -> Result<MeetingInfo, String> {
        self.claim_slot()?;
        let result = self.start_inner(&request);
        if result.is_err() {
            *self.slot() = Slot::Idle;
        }
        result
    }

    fn claim_slot(&self) -> Result<(), String> {
        let mut slot = self.slot();
        match *slot {
            Slot::Idle => {
                *slot = Slot::Busy;
                Ok(())
            }
            _ => Err("Встреча уже идёт: сначала остановите её".to_string()),
        }
    }

    fn start_inner(&self, request: &StartMeetingRequest) -> Result<MeetingInfo, String> {
        self.require_model()?;
        let title = match request.title.trim() {
            "" => format!("Встреча {}", Local::now().format("%d.%m.%Y %H:%M")),
            title => title.to_string(),
        };
        let meeting = MeetingInfo {
            id: uuid::Uuid::new_v4().to_string(),
            title,
            capture_mode: request.capture_mode,
            started_at: now_iso(),
            ended_at: None,
            status: MeetingStatus::Recording,
            duration_seconds: 0.0,
            server_meeting_id: None,
            sync_state: "pending".to_string(),
            sync_error: None,
            synced_at: None,
            customer_id: request.customer_id,
            object_id: request.object_id,
            customer_name: clean_name(request.customer_name.as_deref()),
            object_name: clean_name(request.object_name.as_deref()),
            audio_state: "pending".to_string(),
            negotiation_type: clean_context(
                request.negotiation_type.as_deref(),
                MAX_NEGOTIATION_TYPE_CHARS,
            ),
            key_terms: clean_context(request.key_terms.as_deref(), MAX_CONTEXT_TEXT_CHARS),
            opponent_weaknesses: clean_context(
                request.opponent_weaknesses.as_deref(),
                MAX_CONTEXT_TEXT_CHARS,
            ),
            max_speakers: request.max_speakers.filter(|n| (2..=10).contains(n)),
            web_url: None,
        };
        let devices = self.devices_for(Some(request));
        let session = match self.launch(&meeting, 0.0, &devices) {
            Ok(session) => session,
            Err(e) => {
                let _ = std::fs::remove_dir_all(storage::meeting_dir(&self.root, &meeting.id));
                return Err(e);
            }
        };
        if let Err(e) = self.db.insert_meeting(&meeting) {
            self.discard_session(session);
            let _ = std::fs::remove_dir_all(storage::meeting_dir(&self.root, &meeting.id));
            return Err(io_err(e));
        }
        self.activate(session, &meeting);
        Ok(meeting)
    }

    /// Continues a stopped or interrupted meeting: time carries on from what
    /// is already recorded, and new audio goes into the next pieces.
    pub fn resume_meeting(&self, id: &str) -> Result<MeetingInfo, String> {
        self.claim_slot()?;
        let result = self.resume_inner(id, false);
        if result.is_err() {
            *self.slot() = Slot::Idle;
        }
        result
    }

    /// Continues a meeting the server has just taken back (`reopen`): it goes
    /// back to the sync queue in the same step as it starts recording.
    pub fn resume_reopened_meeting(&self, id: &str) -> Result<MeetingInfo, String> {
        self.claim_slot()?;
        let result = self.resume_inner(id, true);
        if result.is_err() {
            *self.slot() = Slot::Idle;
        }
        result
    }

    /// Whether a recording could start now (no meeting is running, the model is
    /// there): checked before the server is asked to hand over a meeting.
    pub fn check_can_record(&self) -> Result<(), String> {
        if !matches!(*self.slot(), Slot::Idle) {
            return Err("Встреча уже идёт: сначала остановите её".to_string());
        }
        self.require_model()
    }

    /// Whether `resume_*` would start now: checked before the server is asked
    /// to take the meeting back, so a refusal here leaves the server alone.
    pub fn check_resumable(&self, id: &str, reopened: bool) -> Result<(), String> {
        if !matches!(*self.slot(), Slot::Idle) {
            return Err("Встреча уже идёт: сначала остановите её".to_string());
        }
        let meeting = self
            .db
            .get_meeting(id)
            .map_err(io_err)?
            .ok_or_else(|| "Встреча не найдена".to_string())?;
        if let Some(reason) = resume_blocker(&meeting, reopened) {
            return Err(reason.to_string());
        }
        self.require_model()
    }

    fn resume_inner(&self, id: &str, reopened: bool) -> Result<MeetingInfo, String> {
        let previous = self
            .db
            .get_meeting(id)
            .map_err(io_err)?
            .ok_or_else(|| "Встреча не найдена".to_string())?;
        if let Some(reason) = resume_blocker(&previous, reopened) {
            return Err(reason.to_string());
        }
        self.require_model()?;
        let base_seconds = meeting_duration(&self.root, id);
        let devices = self.devices_for(None);
        let session = self.launch(&previous, base_seconds, &devices)?;
        let marked = if reopened {
            self.db.mark_recording_reopened(id)
        } else {
            self.db.mark_recording(id)
        };
        if let Err(e) = marked {
            self.discard_session(session);
            return Err(io_err(e));
        }
        let meeting = if reopened {
            // The sync fields changed with it: hand the new ones out.
            match self.db.get_meeting(id) {
                Ok(Some(meeting)) => meeting,
                _ => MeetingInfo {
                    status: MeetingStatus::Recording,
                    ended_at: None,
                    sync_state: "pending".to_string(),
                    sync_error: None,
                    synced_at: None,
                    audio_state: "pending".to_string(),
                    ..previous
                },
            }
        } else {
            MeetingInfo {
                status: MeetingStatus::Recording,
                ended_at: None,
                ..previous
            }
        };
        self.activate(session, &meeting);
        Ok(meeting)
    }

    /// The user finished an interrupted meeting instead of continuing it: it
    /// counts as stopped from now on, so the sync may finalize it.
    pub fn finish_interrupted(&self, id: &str) -> Result<MeetingInfo, String> {
        if !self.db.finish_interrupted(id).map_err(io_err)? {
            return Err("Встреча не была прервана".to_string());
        }
        self.reindex(id);
        self.db
            .get_meeting(id)
            .map_err(io_err)?
            .ok_or_else(|| "Встреча не найдена".to_string())
    }

    fn activate(&self, mut session: Session, meeting: &MeetingInfo) {
        // The meeting is in the database now: the live link may make it on the server.
        self.start_live(&mut session, meeting);
        *self.slot() = Slot::Active(Box::new(session));
        self.emit_state(MeetingStateKind::Started, &meeting.id, 0, None, None);
    }
    /* -------------------------- stop -------------------------- */

    /// Stops capture, lets the recognizer finish the queue (up to a minute),
    /// closes the files and marks the meeting stopped.
    pub fn stop_meeting(&self) -> Result<MeetingInfo, String> {
        let session = {
            let mut slot = self.slot();
            match std::mem::replace(&mut *slot, Slot::Busy) {
                Slot::Active(session) => session,
                other => {
                    *slot = other;
                    return Err("Нет активной встречи".to_string());
                }
            }
        };
        let result = self.finish_session(*session, DRAIN_TIMEOUT);
        *self.slot() = Slot::Idle;
        if let Ok(meeting) = &result {
            self.reindex(&meeting.id);
        }
        result
    }
}
