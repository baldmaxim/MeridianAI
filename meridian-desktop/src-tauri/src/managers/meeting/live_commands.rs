//! What the user sends to the server over the live link of the recording
//! meeting: the side and the name of a speaker, a request for a hint.

use super::live_proto as proto;
use super::session::Slot;
use super::sink::{SIDE_OPPONENT, SIDE_SELF};
use super::MeetingManager;

impl MeetingManager {
    /// The frame goes through the live link of the recording meeting `meeting_id`.
    fn live_send(&self, meeting_id: &str, text: String) -> Result<(), String> {
        let slot = self.slot();
        match &*slot {
            Slot::Active(session) if session.meeting_id == meeting_id => session.live_send(text),
            _ => Err("Встреча сейчас не записывается".to_string()),
        }
    }

    /// Sets the side (`self`, `opponent`; `None` clears it) of a speaker the
    /// server told apart. `display_name`: the name is changed too (empty clears it).
    pub fn live_set_speaker_role(
        &self,
        meeting_id: &str,
        label: &str,
        side: Option<&str>,
        display_name: Option<&str>,
    ) -> Result<(), String> {
        let label = label.trim();
        if label.is_empty() {
            return Err("Не указан спикер".to_string());
        }
        if let Some(side) = side {
            if side != SIDE_SELF && side != SIDE_OPPONENT {
                return Err("Сторона спикера: «self», «opponent» или пусто".to_string());
            }
        }
        let display_name = display_name.map(str::trim);
        self.live_send(
            meeting_id,
            proto::set_speaker_role(label, side, display_name),
        )
    }

    /// Asks the assistant for a hint now.
    pub fn live_request_suggestion(&self, meeting_id: &str) -> Result<(), String> {
        self.live_send(meeting_id, proto::request_suggestion())
    }
}
