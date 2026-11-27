import type { AnyStrategy, ContextPreview, PromptTurn } from "./api";

/**
 * The prefix the backend puts on an ancestor sent as its summary rather than
 * its own words. Mirrors `SUMMARY_MARKER` in `app/context/base.py`.
 */
export const SUMMARY_MARKER = "[summarised]";

/**
 * A degradation is the composition saying it could not do what it was asked
 * to. Shown in `warn`, which is kept for exactly this kind of signal.
 */
export const DEGRADATION_LABEL: Record<string, string> = {
  walk_truncated: "chain truncated",
  summary_missing: "summaries missing",
  embedding_missing: "retrieval unavailable",
};

/** One strategy, as the inspector lists it. */
export interface ArmRow {
  strategy: AnyStrategy;
  /** Null when this strategy cannot compose for this message at all. */
  tokens: number | null;
  /** Tokens as a share of the largest strategy, 0 to 1, for the bar. */
  share: number;
  /** The strategy that composes this message for real. */
  runsHere: boolean;
  /** Set when the strategy could not do its job and a simpler one ran. */
  fellBackTo: AnyStrategy | null;
  degradations: string[];
  /** Turns sent as summaries, out of the ancestors sent. */
  summarised: number;
  turns: number;
}

/**
 * Flatten the preview into rows, in the server's order.
 *
 * The bar is scaled to the largest strategy rather than to a fixed budget,
 * because the question being answered is "how much does each cost compared
 * with the others", not "how close is this to a limit".
 */
export function armRows(preview: ContextPreview): ArmRow[] {
  const largest = Math.max(
    0,
    ...preview.arms.map((arm) => arm.estimated_tokens ?? 0),
  );

  return preview.arms.map((arm) => {
    const context = arm.context;
    const tokens = arm.estimated_tokens;

    return {
      strategy: arm.strategy,
      tokens,
      share: tokens === null || largest === 0 ? 0 : tokens / largest,
      runsHere: arm.strategy === preview.resolution.strategy,
      fellBackTo:
        context !== null && context.strategy_used !== arm.strategy
          ? context.strategy_used
          : null,
      degradations: context?.degradations ?? [],
      summarised: context?.messages.filter(isSummarised).length ?? 0,
      turns: context?.messages.length ?? 0,
    };
  });
}

export function isSummarised(turn: PromptTurn) {
  return turn.content.startsWith(SUMMARY_MARKER);
}

const grouped = new Intl.NumberFormat(undefined);

/** "≈1,234", the approximation sign because the count is not the bill. */
export function formatTokens(tokens: number) {
  return `≈${grouped.format(tokens)}`;
}
