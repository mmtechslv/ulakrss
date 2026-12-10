import { describe, expect, test } from "bun:test";
import { buildChatPayload } from "../src/chat";

describe("buildChatPayload", () => {
  test("omits optional feed_ids and ai_config_id when unscoped", () => {
    const payload = buildChatPayload({
      message: "  Summarize security news  ",
      history: [
        { role: "user", content: "Hi" },
        { role: "assistant", content: "   " },
        { role: "assistant", content: "Hello!" },
      ],
      selectedFeedIds: [],
      timeframeDays: 14,
      aiConfigId: null,
    });

    expect(payload).toEqual({
      message: "Summarize security news",
      history: [
        { role: "user", content: "Hi" },
        { role: "assistant", content: "Hello!" },
      ],
      timeframe_days: 14,
    });
  });

  test("includes feed_ids, ai_config_id, and caps history to last 10 non-empty turns", () => {
    const longHistory = Array.from({ length: 14 }, (_, i) => ({
      role: (i % 2 === 0 ? "user" : "assistant") as "user" | "assistant",
      content: `msg-${i}`,
    }));

    const payload = buildChatPayload({
      message: "Latest updates?",
      history: longHistory,
      selectedFeedIds: ["feed-1", "feed-2"],
      timeframeDays: 7,
      aiConfigId: "cfg-123",
    });

    expect(payload.feed_ids).toEqual(["feed-1", "feed-2"]);
    expect(payload.ai_config_id).toBe("cfg-123");
    expect(payload.timeframe_days).toBe(7);
    expect(payload.history).toHaveLength(10);
    expect(payload.history[0]?.content).toBe("msg-4");
    expect(payload.history[9]?.content).toBe("msg-13");
  });

  test("normalizes and deduplicates optional selectedTags", () => {
    const payload = buildChatPayload({
      message: "Summarize last 30 days of politics",
      history: [],
      selectedFeedIds: [],
      selectedTags: [" #Politics ", "france", "politics"],
      timeframeDays: 30,
      aiConfigId: null,
    });

    expect(payload.tags).toEqual(["politics", "france"]);
  });
});
