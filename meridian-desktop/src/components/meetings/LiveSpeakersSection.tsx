import React, { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import type { Segment } from "@/bindings";
import { formatDiarizedSpeaker } from "@/lib/utils/liveSegment";
import { useLiveHintsStore, type SpeakerSide } from "@/stores/liveHintsStore";
import { useMeetingStore } from "@/stores/meetingStore";

const SIDES: { side: SpeakerSide; key: string }[] = [
  { side: "self", key: "self" },
  { side: "opponent", key: "opponent" },
  { side: null, key: "unknown" },
];

/** Labels of the server's speakers in the order they first spoke. */
const speakerLabels = (segments: Segment[]): string[] => {
  const labels: string[] = [];
  for (const segment of segments) {
    const label = segment.speaker?.trim();
    if (label && !labels.includes(label)) labels.push(label);
  }
  return labels;
};

interface LiveSpeakersSectionProps {
  meetingId: string;
  /** Sides can be set: the meeting is recorded here and the link is online. */
  editable: boolean;
}

/** The speakers the server told apart, with the side of each (us / opponent). */
export const LiveSpeakersSection: React.FC<LiveSpeakersSectionProps> = ({
  meetingId,
  editable,
}) => {
  const { t } = useTranslation();
  const segments = useMeetingStore((s) => s.details?.segments);
  const roles = useLiveHintsStore((s) =>
    s.meetingId === meetingId ? s.roles : null,
  );
  const setSpeakerSide = useLiveHintsStore((s) => s.setSpeakerSide);
  const labels = useMemo(() => speakerLabels(segments ?? []), [segments]);
  if (labels.length === 0) return null;

  const handleSide = async (label: string, side: SpeakerSide) => {
    const error = await setSpeakerSide(meetingId, label, side);
    if (error) {
      toast.error(t("meetings.errors.voiceSideFailed"), { description: error });
    }
  };

  return (
    <ul className="flex flex-col gap-2">
      {labels.map((label) => {
        const role = roles?.[label];
        const side: SpeakerSide =
          role?.side === "self" || role?.side === "opponent" ? role.side : null;
        const title =
          role?.name ??
          formatDiarizedSpeaker(label, t("meetings.speaker.prefix"), (count) =>
            t("meetings.speaker.session", { count }),
          );
        return (
          <li key={label} className="meeting-enter">
            <p className="truncate text-xs font-semibold text-text">{title}</p>
            <div
              role="radiogroup"
              aria-label={t("meetings.speakers.sideLabel", { voice: title })}
              className="mt-0.5 flex rounded-md border border-border bg-elevated p-0.5"
            >
              {SIDES.map((option) => (
                <button
                  key={option.key}
                  type="button"
                  role="radio"
                  aria-checked={side === option.side}
                  disabled={!editable}
                  title={
                    editable
                      ? t(`meetings.voice.${option.key}`)
                      : t("meetings.speakers.liveOnly")
                  }
                  onClick={() => {
                    if (side !== option.side)
                      void handleSide(label, option.side);
                  }}
                  className={`min-h-7 cursor-pointer rounded px-2 text-xs font-medium transition-colors duration-200 focus:outline-none focus-visible:ring-1 focus-visible:ring-logo-primary disabled:cursor-not-allowed disabled:opacity-60 motion-reduce:transition-none ${
                    option.side === null ? "w-8" : "flex-1"
                  } ${
                    side === option.side
                      ? "bg-logo-primary text-on-accent"
                      : "text-muted hover:text-text"
                  }`}
                >
                  {option.side === null
                    ? "?"
                    : t(`meetings.voice.${option.key}`)}
                </button>
              ))}
            </div>
          </li>
        );
      })}
    </ul>
  );
};
