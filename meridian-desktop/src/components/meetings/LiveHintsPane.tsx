import React from "react";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { Lightbulb } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { useLiveHintsStore, type HintItem } from "@/stores/liveHintsStore";
import { useMeetingStore } from "@/stores/meetingStore";

const KNOWN_TYPES = new Set([
  "say_now",
  "ask",
  "counter",
  "risk",
  "fixation",
  "trade_concession",
  "pause",
  "clarify",
  "summarize",
]);

const NO_HINTS: HintItem[] = [];

const timeOf = (at: number): string =>
  new Date(at).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });

interface LiveHintsPaneProps {
  meetingId: string;
  /** The meeting is being recorded here, so the assistant can be asked. */
  recording: boolean;
}

/** The assistant's hints of a live meeting, the newest on top. */
export const LiveHintsPane: React.FC<LiveHintsPaneProps> = ({
  meetingId,
  recording,
}) => {
  const { t } = useTranslation();
  const mine = useLiveHintsStore((s) => s.meetingId === meetingId);
  const allHints = useLiveHintsStore((s) => s.hints);
  const hints = mine ? allHints : NO_HINTS;
  const loading = useLiveHintsStore(
    (s) => s.meetingId === meetingId && s.loading,
  );
  const requestHint = useLiveHintsStore((s) => s.requestHint);
  const online = useMeetingStore((s) => s.live.state === "online");
  const canAsk = recording && online;

  const handleAsk = async () => {
    const error = await requestHint(meetingId);
    if (error)
      toast.error(t("meetings.hints.requestFailed"), { description: error });
  };

  return (
    <section
      aria-label={t("meetings.hints.title")}
      className="flex min-h-0 flex-1 flex-col rounded-2xl border border-border bg-surface"
    >
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <Button
          variant="primary-soft"
          size="sm"
          disabled={!canAsk || loading}
          title={canAsk ? undefined : t("meetings.hints.askUnavailable")}
          onClick={() => void handleAsk()}
          className="inline-flex items-center gap-1.5"
        >
          <Lightbulb className="h-3.5 w-3.5" aria-hidden="true" />
          {t("meetings.hints.ask")}
        </Button>
        {loading && (
          <span
            role="status"
            className="animate-pulse text-xs text-muted motion-reduce:animate-none"
          >
            {t("meetings.hints.loading")}
          </span>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-3">
        {!mine || hints.length === 0 ? (
          <p className="mt-6 text-center text-sm text-muted">
            {recording
              ? t("meetings.hints.empty")
              : t("meetings.hints.emptyStopped")}
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {hints.map(({ key, card, isAuto, at }) => (
              <li
                key={key}
                className="meeting-enter min-w-0 rounded-xl border border-border bg-elevated p-3"
              >
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span className="rounded border border-logo-primary/50 px-1.5 font-mono text-[10px] uppercase leading-4 tracking-wide text-logo-primary">
                    {KNOWN_TYPES.has(card.type)
                      ? t(`meetings.hints.types.${card.type}`)
                      : card.type}
                  </span>
                  {!isAuto && (
                    <span className="text-[11px] text-muted">
                      {t("meetings.hints.asked")}
                    </span>
                  )}
                  <span className="ms-auto font-mono text-[11px] tabular-nums text-muted">
                    {timeOf(at)}
                  </span>
                </div>
                {card.title && (
                  <p className="mt-1.5 break-words text-sm font-semibold text-text">
                    {card.title}
                  </p>
                )}
                <p className="mt-1 whitespace-pre-line break-words text-sm text-text">
                  {card.text}
                </p>
                {card.why && (
                  <p className="mt-1.5 break-words text-xs text-muted">
                    {t("meetings.hints.why")}: {card.why}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
};
