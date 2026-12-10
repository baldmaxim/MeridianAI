//! Types of the live recognition on the server: the link state shown in the
//! UI, its events, and the pure rules of how the state changes.

use serde::Serialize;
use specta::Type;
use tauri_specta::Event;

/// How the live text of the meeting is doing.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Type)]
#[serde(rename_all = "snake_case")]
pub enum LiveState {
    /// No live text from the server: the local model recognizes (or nothing).
    #[default]
    Off,
    /// The first connection is being made.
    Connecting,
    /// The server recognizes the sound as it is recorded.
    Online,
    /// The link was lost; a new connection is being made.
    Reconnecting,
    /// No link: the meeting is recorded like a dictaphone (the text comes
    /// after the stop). The next attempt follows, unless the message says why
    /// it will not.
    Recorder,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Type)]
pub struct LiveStatus {
    pub state: LiveState,
    /// Why there is no link (shown to the user).
    pub message: Option<String>,
}

/// The state of the live link changed.
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingLive {
    pub meeting_id: String,
    pub status: LiveStatus,
}

/// The phrase the server is hearing right now (not final; empty: gone).
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingPartial {
    pub meeting_id: String,
    pub text: String,
}

/// One device in the meeting's room.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Type)]
pub struct LiveParticipant {
    pub connection_id: String,
    pub user_id: Option<i64>,
    /// `desktop`, `phone`, `secondary`, `observer`, `viewer`, ...
    pub device_role: String,
    pub device_label: Option<String>,
    pub user_label: Option<String>,
    /// This device sends the sound of the meeting.
    pub is_active_audio_source: bool,
    /// This very connection of the app.
    pub is_self: bool,
}

/// Who is connected to the meeting's room now (the whole list, every time).
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingParticipants {
    pub meeting_id: String,
    pub participants: Vec<LiveParticipant>,
}

/// One hint card of the assistant.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Type)]
pub struct SuggestionCard {
    /// The server's id of the card (not always there).
    pub id: Option<String>,
    /// `say_now`, `ask`, `counter`, `risk`, `fixation`, `trade_concession`,
    /// `pause`, `clarify`, `summarize`.
    #[serde(rename = "type")]
    pub kind: String,
    pub title: Option<String>,
    pub text: String,
    /// Why the assistant says so.
    pub why: Option<String>,
}

/// The assistant gave hint cards for the meeting.
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingSuggestion {
    pub meeting_id: String,
    /// Came by itself (not asked for by the user).
    pub is_auto: bool,
    pub cards: Vec<SuggestionCard>,
}

/// The assistant started or finished composing a hint the user asked for.
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingSuggestionLoading {
    pub meeting_id: String,
    pub loading: bool,
}

/// The side and the name of a speaker of the server's recognition.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Type)]
pub struct SpeakerRole {
    /// The server's label (`s1_speaker_0`).
    pub label: String,
    /// `self`, `opponent` or none.
    pub side: Option<String>,
    pub name: Option<String>,
}

/// Sides and names of all the speakers of the meeting (the whole list, every time).
#[derive(Clone, Debug, Serialize, Type, Event)]
pub struct MeetingSpeakerRoles {
    pub meeting_id: String,
    pub roles: Vec<SpeakerRole>,
}

/// What happened to the link.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum LinkEvent {
    /// A connection attempt begins.
    Attempt,
    /// The socket is open.
    Connected,
    /// The link dropped, or the attempt failed.
    Lost,
}

/// The state after `event`.
pub(super) fn next_state(current: LiveState, event: LinkEvent) -> LiveState {
    match (current, event) {
        (LiveState::Off, _) => LiveState::Off,
        (_, LinkEvent::Connected) => LiveState::Online,
        (_, LinkEvent::Lost) => LiveState::Recorder,
        (LiveState::Connecting, LinkEvent::Attempt) => LiveState::Connecting,
        (_, LinkEvent::Attempt) => LiveState::Reconnecting,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn online_goes_to_recorder_and_back() {
        let mut state = LiveState::Connecting;
        state = next_state(state, LinkEvent::Attempt);
        assert_eq!(state, LiveState::Connecting);
        state = next_state(state, LinkEvent::Connected);
        assert_eq!(state, LiveState::Online);
        state = next_state(state, LinkEvent::Lost);
        assert_eq!(state, LiveState::Recorder);
        state = next_state(state, LinkEvent::Attempt);
        assert_eq!(state, LiveState::Reconnecting);
        // An attempt that fails goes back to the dictaphone.
        state = next_state(state, LinkEvent::Lost);
        assert_eq!(state, LiveState::Recorder);
        state = next_state(state, LinkEvent::Attempt);
        state = next_state(state, LinkEvent::Connected);
        assert_eq!(state, LiveState::Online);
    }

    #[test]
    fn a_meeting_without_the_server_stays_off() {
        for event in [LinkEvent::Attempt, LinkEvent::Connected, LinkEvent::Lost] {
            assert_eq!(next_state(LiveState::Off, event), LiveState::Off);
        }
    }
}
