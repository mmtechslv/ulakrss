/** Pure helpers for building Interactive Agent Chat SSE request payloads. */

export interface ChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface ChatPayloadOptions {
  message: string;
  history: ChatTurn[];
  selectedFeedIds: string[];
  selectedTags?: string[];
  timeframeDays: number;
  aiConfigId: string | null;
}

export interface ChatRequestPayload {
  message: string;
  history: ChatTurn[];
  timeframe_days: number;
  feed_ids?: string[];
  tags?: string[];
  ai_config_id?: string;
}

export const CHAT_TIMEFRAME_OPTIONS = [3, 7, 14, 30, 90] as const;

export function buildChatPayload(opts: ChatPayloadOptions): ChatRequestPayload {
  const cleanHistory = opts.history
    .filter((m) => m.content.trim().length > 0)
    .slice(-10)
    .map((m) => ({ role: m.role, content: m.content }));

  const payload: ChatRequestPayload = {
    message: opts.message.trim(),
    history: cleanHistory,
    timeframe_days: opts.timeframeDays,
  };

  if (opts.selectedFeedIds.length > 0) {
    payload.feed_ids = opts.selectedFeedIds;
  }
  const cleanTags = (opts.selectedTags ?? [])
    .map((t) => t.trim().toLowerCase().replace(/^#/, ""))
    .filter(Boolean);
  if (cleanTags.length > 0) {
    payload.tags = Array.from(new Set(cleanTags));
  }
  if (opts.aiConfigId) {
    payload.ai_config_id = opts.aiConfigId;
  }
  return payload;
}
