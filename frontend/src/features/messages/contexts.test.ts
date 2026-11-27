import { describe, expect, it } from "vitest";
import type { ArmPreview, ContextPreview } from "./api";
import { armRows, formatTokens, isSummarised } from "./contexts";

function arm(
  strategy: ArmPreview["strategy"],
  tokens: number | null,
  overrides: Partial<NonNullable<ArmPreview["context"]>> = {},
): ArmPreview {
  return {
    strategy,
    estimated_tokens: tokens,
    context:
      tokens === null
        ? null
        : {
            system: "system",
            messages: [{ role: "user", content: "q" }],
            strategy_used: strategy,
            degradations: [],
            ...overrides,
          },
  };
}

function preview(arms: ArmPreview[], resolved: ArmPreview["strategy"]): ContextPreview {
  return {
    resolution: { strategy: resolved, source: "conversation_default", edge_id: null },
    arms,
  };
}

describe("armRows", () => {
  it("scales each bar to the largest strategy", () => {
    const rows = armRows(
      preview([arm("FullInheritance", 400), arm("ParentOnly", 100)], "ParentOnly"),
    );
    expect(rows.map((row) => row.share)).toEqual([1, 0.25]);
  });

  it("marks only the strategy that runs here", () => {
    const rows = armRows(
      preview([arm("FullInheritance", 400), arm("ParentOnly", 100)], "ParentOnly"),
    );
    expect(rows.map((row) => row.runsHere)).toEqual([false, true]);
  });

  it("gives a strategy that cannot run no tokens and no bar", () => {
    const [row] = armRows(preview([arm("SpanOnly", null)], "FullInheritance"));
    expect(row.tokens).toBeNull();
    expect(row.share).toBe(0);
    expect(row.turns).toBe(0);
  });

  it("reports a fallback when a different strategy ran", () => {
    const [row] = armRows(
      preview(
        [
          arm("HierarchicalDecayWithRetrieval", 200, {
            strategy_used: "HierarchicalDecay",
          }),
        ],
        "HierarchicalDecayWithRetrieval",
      ),
    );
    expect(row.fellBackTo).toBe("HierarchicalDecay");
  });

  it("does not report a fallback when the strategy ran as asked", () => {
    const [row] = armRows(preview([arm("ParentOnly", 50)], "ParentOnly"));
    expect(row.fellBackTo).toBeNull();
  });

  it("counts the turns sent as summaries", () => {
    const [row] = armRows(
      preview(
        [
          arm("HierarchicalDecay", 300, {
            messages: [
              { role: "user", content: "[summarised] asked about HNSW" },
              { role: "assistant", content: "[summarised] explained recall" },
              { role: "user", content: "and the cost?" },
            ],
          }),
        ],
        "HierarchicalDecay",
      ),
    );
    expect(row.summarised).toBe(2);
    expect(row.turns).toBe(3);
  });

  it("survives every strategy being unavailable", () => {
    const rows = armRows(preview([arm("SpanOnly", null)], "SpanOnly"));
    expect(rows[0].share).toBe(0);
  });
});

describe("isSummarised", () => {
  it("matches only the prefix, not the word anywhere in the text", () => {
    expect(isSummarised({ role: "user", content: "[summarised] x" })).toBe(true);
    expect(isSummarised({ role: "user", content: "was it [summarised]?" })).toBe(false);
  });
});

describe("formatTokens", () => {
  it("marks the number as an estimate", () => {
    expect(formatTokens(12)).toMatch(/^≈12$/);
  });
});
