import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ChevronRight, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { ComposedContext } from "./api";
import { armRows, DEGRADATION_LABEL, formatTokens, isSummarised, type ArmRow } from "./contexts";
import { useContextPreview } from "./queries";

/**
 * The strategy picker's evidence: one question, composed five ways.
 *
 * Opened from a question the reader already sent, so every row answers "what
 * would this strategy have sent here", with a size beside it. The strategy
 * that really composes this message is marked and starts expanded. Choosing a
 * strategy for what comes next stays with the composer's control; this is
 * what that choice is made from.
 *
 * Native `<dialog>`, mounted to open, the same way as `ConfirmDialog`.
 */
export function ContextInspector({
  conversationId,
  messageId,
  question,
  onClose,
}: {
  conversationId: string;
  messageId: string;
  question: string;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const preview = useContextPreview(conversationId, messageId);
  const [open, setOpen] = useState<string | null>(null);

  useEffect(() => {
    ref.current?.showModal();
  }, []);

  const rows = preview.data ? armRows(preview.data) : [];
  // Until the reader picks one, the strategy that really runs is the one open.
  const expanded = open ?? rows.find((row) => row.runsHere)?.strategy ?? null;

  // Portalled to the body. Mounted where the button is, it would sit inside the
  // thread, whose selection listener would then see text picked out of the
  // prompt here as a selection in a message.
  return createPortal(
    <dialog
      ref={ref}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onClick={(event) => {
        if (event.target === ref.current) onClose();
      }}
      aria-labelledby="context-inspector-title"
      className="m-auto max-h-[min(46rem,calc(100dvh-2rem))] w-[min(46rem,calc(100vw-2rem))] overflow-hidden rounded-xl border border-line-strong bg-surface p-0 text-ink backdrop:bg-scrim backdrop:backdrop-blur-[3px]"
    >
      <div className="flex max-h-[inherit] flex-col">
        <header className="flex items-start gap-3 border-b border-line px-5 py-4">
          <div className="min-w-0 flex-1">
            <h2
              id="context-inspector-title"
              className="text-[15px] leading-[1.35] font-semibold text-ink"
            >
              What each strategy sends
            </h2>
            <p className="mt-1 truncate text-[13px] leading-[1.5] text-muted">
              For “{question}”
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="-mr-1 rounded-md p-1 text-muted transition-colors hover:bg-accent-tint hover:text-ink"
          >
            <X className="size-4" />
          </button>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
          {preview.isPending ? (
            <p className="px-2 py-6 text-center text-[13px] text-muted">Composing…</p>
          ) : preview.isError ? (
            <p className="px-2 py-6 text-center text-[13px] text-danger">
              {preview.error.message}
            </p>
          ) : (
            <ul className="flex flex-col gap-1">
              {rows.map((row, index) => (
                <li key={row.strategy}>
                  <Arm
                    row={row}
                    context={preview.data.arms[index].context}
                    expanded={expanded === row.strategy}
                    onToggle={() =>
                      setOpen(expanded === row.strategy ? "" : row.strategy)
                    }
                  />
                </li>
              ))}
            </ul>
          )}
        </div>

        <footer className="border-t border-line px-5 py-3 text-[12px] leading-[1.5] text-muted">
          Token counts are estimates made here, not the bill. They leave out a few
          tokens of framing per turn, so the real cost reads slightly higher.
        </footer>
      </div>
    </dialog>,
    document.body,
  );
}

function Arm({
  row,
  context,
  expanded,
  onToggle,
}: {
  row: ArmRow;
  context: ComposedContext | null;
  expanded: boolean;
  onToggle: () => void;
}) {
  const unavailable = context === null;

  return (
    <div
      className={cn(
        "rounded-lg border",
        row.runsHere ? "border-accent" : "border-transparent",
        expanded && "bg-raised",
      )}
    >
      <button
        type="button"
        onClick={onToggle}
        disabled={unavailable}
        aria-expanded={unavailable ? undefined : expanded}
        className="flex w-full items-start gap-2 rounded-lg px-3 py-[10px] text-left transition-colors enabled:hover:bg-raised"
      >
        <ChevronRight
          className={cn(
            "mt-[2px] size-[14px] shrink-0 text-muted transition-transform",
            expanded && "rotate-90",
            unavailable && "invisible",
          )}
        />
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <span className="truncate font-mono text-[12.5px] text-ink">{row.strategy}</span>
            {row.runsHere ? (
              <span className="shrink-0 rounded-full bg-accent-tint px-2 py-[1px] text-[11px] font-medium text-accent">
                runs here
              </span>
            ) : null}
            <span className="ml-auto shrink-0 font-mono text-[12px] text-ink">
              {row.tokens === null ? "—" : formatTokens(row.tokens)}
            </span>
          </div>

          <div className="mt-[7px] h-[4px] overflow-hidden rounded-full bg-line">
            <div
              className={cn("h-full rounded-full", row.runsHere ? "bg-accent" : "bg-muted")}
              style={{ width: `${row.share * 100}%` }}
            />
          </div>

          <p className="mt-[6px] flex flex-wrap gap-x-3 gap-y-1 text-[12px] leading-[1.45] text-muted">
            {unavailable ? (
              <span>Nothing to send: this message continues the thread, so it has no highlighted span.</span>
            ) : (
              <>
                <span>
                  {row.turns} {row.turns === 1 ? "turn" : "turns"}
                  {row.summarised > 0 ? `, ${row.summarised} as summaries` : ""}
                </span>
                {row.fellBackTo ? (
                  <span className="text-warn">ran as {row.fellBackTo}</span>
                ) : null}
                {row.degradations.map((degradation) => (
                  <span key={degradation} className="text-warn">
                    {DEGRADATION_LABEL[degradation] ?? degradation}
                  </span>
                ))}
              </>
            )}
          </p>
        </div>
      </button>

      {expanded && context !== null ? <Prompt context={context} /> : null}
    </div>
  );
}

/**
 * The prompt as it would be sent, oldest turn first and the question last.
 * Plain text on purpose: this is the literal payload, and rendering its
 * markdown would show what the reader sees rather than what the model gets.
 */
function Prompt({ context }: { context: ComposedContext }) {
  return (
    <div className="flex flex-col gap-2 px-3 pt-1 pb-3 pl-[30px]">
      <details className="rounded-md border border-line bg-surface">
        <summary className="cursor-pointer px-3 py-2 font-mono text-[11px] text-muted">
          system
        </summary>
        <p className="border-t border-line px-3 py-2 text-[12.5px] leading-[1.55] whitespace-pre-wrap text-muted">
          {context.system}
        </p>
      </details>

      {context.messages.map((turn, index) => {
        const summary = isSummarised(turn);
        return (
          <div key={index} className="rounded-md border border-line bg-surface px-3 py-2">
            <p className="mb-1 flex gap-2 font-mono text-[11px] text-muted">
              <span>{turn.role}</span>
              {summary ? <span className="text-accent">summary</span> : null}
              {index === context.messages.length - 1 ? <span>question</span> : null}
            </p>
            <p
              className={cn(
                "max-h-[14rem] overflow-y-auto text-[12.5px] leading-[1.55] break-words whitespace-pre-wrap",
                summary ? "text-muted" : "text-ink",
              )}
            >
              {turn.content}
            </p>
          </div>
        );
      })}
    </div>
  );
}
