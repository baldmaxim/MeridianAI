import { create } from "zustand";
import { commands, type SpeakerRole, type SuggestionCard } from "@/bindings";

/** Cards kept per meeting; older ones fall off. */
const MAX_HINTS = 50;

export type SpeakerSide = "self" | "opponent" | null;

export interface HintItem {
  /** Unique within the app run. */
  key: string;
  card: SuggestionCard;
  /** Came by itself (not asked for). */
  isAuto: boolean;
  /** Arrival time, ms since the epoch. */
  at: number;
}

interface LiveHintsStore {
  /** The meeting the state below belongs to. */
  meetingId: string | null;
  /** Newest first. */
  hints: HintItem[];
  /** The assistant is composing a hint that was asked for. */
  loading: boolean;
  /** Automatic hints that came while the hints were not on screen. */
  unread: number;
  /** The hints are on screen now. */
  viewing: boolean;
  /** Sides and names of the server's speakers, by label. */
  roles: Record<string, SpeakerRole>;

  requestHint: (meetingId: string) => Promise<string | null>;
  setSpeakerSide: (
    meetingId: string,
    label: string,
    side: SpeakerSide,
  ) => Promise<string | null>;
  setViewing: (meetingId: string, viewing: boolean) => void;

  // Backend event handlers
  applySuggestion: (
    meetingId: string,
    isAuto: boolean,
    cards: SuggestionCard[],
  ) => void;
  applyLoading: (meetingId: string, loading: boolean) => void;
  applyRoles: (meetingId: string, roles: SpeakerRole[]) => void;
}

/** The state of a meeting with nothing yet. */
const empty = () => ({
  hints: [] as HintItem[],
  loading: false,
  unread: 0,
  roles: {} as Record<string, SpeakerRole>,
});

let counter = 0;

const rolesByLabel = (roles: SpeakerRole[]): Record<string, SpeakerRole> =>
  Object.fromEntries(roles.map((role) => [role.label, role]));

export const useLiveHintsStore = create<LiveHintsStore>()((set, get) => {
  /** Another meeting speaks: what was kept for the earlier one goes. */
  const forMeeting = (meetingId: string) =>
    get().meetingId === meetingId
      ? {}
      : { meetingId, viewing: false, ...empty() };

  return {
    meetingId: null,
    viewing: false,
    ...empty(),

    requestHint: async (meetingId) => {
      const result = await commands.meetingLiveRequestSuggestion(meetingId);
      return result.status === "error" ? result.error : null;
    },

    setSpeakerSide: async (meetingId, label, side) => {
      const previous =
        get().meetingId === meetingId ? get().roles[label] : null;
      const mark = (value: SpeakerSide) =>
        set((s) => {
          if (s.meetingId !== meetingId) return s;
          const roles = { ...s.roles };
          const name = roles[label]?.name ?? null;
          if (value === null && name === null) delete roles[label];
          else roles[label] = { label, side: value, name };
          return { roles };
        });
      mark(side);
      const result = await commands.meetingLiveSetSpeakerRole(
        meetingId,
        label,
        side,
        null,
      );
      if (result.status === "error") {
        const restored = previous?.side;
        mark(restored === "self" || restored === "opponent" ? restored : null);
        return result.error;
      }
      return null;
    },

    setViewing: (meetingId, viewing) =>
      set((s) => {
        if (s.meetingId !== meetingId) {
          return viewing ? { ...forMeeting(meetingId), viewing } : s;
        }
        return viewing ? { viewing, unread: 0 } : { viewing };
      }),

    applySuggestion: (meetingId, isAuto, cards) => {
      if (cards.length === 0) return;
      const at = Date.now();
      const items = cards.map((card) => ({
        key: `hint-${++counter}`,
        card,
        isAuto,
        at,
      }));
      set((s) => {
        const fresh =
          s.meetingId === meetingId ? s : { ...s, ...forMeeting(meetingId) };
        return {
          ...fresh,
          hints: [...items, ...fresh.hints].slice(0, MAX_HINTS),
          unread:
            isAuto && !fresh.viewing
              ? fresh.unread + cards.length
              : fresh.unread,
        };
      });
    },

    applyLoading: (meetingId, loading) =>
      set(() => ({ ...forMeeting(meetingId), loading })),

    applyRoles: (meetingId, roles) =>
      set(() => ({ ...forMeeting(meetingId), roles: rolesByLabel(roles) })),
  };
});
