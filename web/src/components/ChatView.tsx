import {
  Bot,
  ExternalLink,
  Filter,
  Send,
  Sparkles,
  Square,
  Trash2,
  User as UserIcon,
} from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";

import {
  type AIConfig,
  apiClient,
  type Subscription,
  type TagCount,
  type User,
} from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { buildChatPayload, CHAT_TIMEFRAME_OPTIONS } from "@/chat";
import { cn } from "@/lib/utils";

interface ChatSource {
  entry_id: string;
  title: string;
  url: string | null;
}

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  sources?: ChatSource[];
  modelUsed?: string;
  aborted?: boolean;
}

interface ChatViewProps {
  onNotice: (msg: string) => void;
  currentUser?: User;
  subscriptions?: Subscription[];
  aiConfigs?: AIConfig[];
}

const STARTER_PROMPTS = [
  "What are the biggest stories across my feeds this week?",
  "Summarize any security advisories or software releases.",
  "What recurring themes appeared across my subscriptions recently?",
];

export function ChatView({
  onNotice,
  currentUser,
  subscriptions: initialSubs,
  aiConfigs: initialConfigs,
}: ChatViewProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [timeframeDays, setTimeframeDays] = useState<number>(14);
  const [selectedFeedIds, setSelectedFeedIds] = useState<string[]>([]);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [availableTags, setAvailableTags] = useState<TagCount[]>([]);
  const [selectedAiConfigId, setSelectedAiConfigId] = useState<string>("");
  const [showFilters, setShowFilters] = useState(false);
  const [subscriptions, setSubscriptions] = useState<Subscription[]>(initialSubs ?? []);
  const [aiConfigs, setAiConfigs] = useState<AIConfig[]>(initialConfigs ?? []);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (initialSubs) setSubscriptions(initialSubs);
    if (initialConfigs) setAiConfigs(initialConfigs);
  }, [initialSubs, initialConfigs]);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const [subs, configs, tags] = await Promise.all([
          initialSubs ? Promise.resolve(initialSubs) : apiClient.listSubscriptions(),
          initialConfigs ? Promise.resolve(initialConfigs) : apiClient.listAIConfigs(),
          apiClient.listEntryTags(24),
        ]);
        if (!active) return;
        setSubscriptions(subs);
        setAiConfigs(configs);
        setAvailableTags(tags);
      } catch {
        // Scope controls remain optional if metadata fails to load.
      }
    })();
    return () => {
      active = false;
    };
  }, [initialSubs, initialConfigs]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  function toggleFeed(feedId: string) {
    setSelectedFeedIds((prev) =>
      prev.includes(feedId) ? prev.filter((id) => id !== feedId) : [...prev, feedId],
    );
  }

  function toggleTag(tag: string) {
    setSelectedTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag],
    );
  }

  function handleStop() {
    abortRef.current?.abort();
  }

  function handleClear() {
    if (streaming) return;
    setMessages([]);
  }

  async function submitPrompt(rawPrompt: string) {
    const prompt = rawPrompt.trim();
    if (!prompt || streaming) return;

    const isManaged = Boolean(currentUser?.ai_managed_by_admin);
    const payload = buildChatPayload({
      message: prompt,
      history: messages.map((m) => ({ role: m.role, content: m.content })),
      selectedFeedIds,
      selectedTags,
      timeframeDays,
      aiConfigId: isManaged ? null : selectedAiConfigId || null,
    });

    const controller = new AbortController();
    abortRef.current = controller;

    setInput("");
    setStreaming(true);
    setMessages((prev) => [
      ...prev,
      { role: "user", content: prompt },
      { role: "assistant", content: "", sources: [] },
    ]);

    try {
      await apiClient.streamSSE(
        "/api/v1/chat/stream",
        {
          method: "POST",
          body: JSON.stringify(payload),
          signal: controller.signal,
        },
        (event, data) => {
          if (event === "sources" && typeof data === "object" && data && "sources" in data) {
            const turnSources = (data as { sources: ChatSource[] }).sources;
            setMessages((prev) => {
              const next = [...prev];
              const last = next[next.length - 1];
              if (last && last.role === "assistant") {
                next[next.length - 1] = { ...last, sources: turnSources };
              }
              return next;
            });
          } else if (event === "delta" && typeof data === "object" && data && "content" in data) {
            const delta = String((data as { content: string }).content);
            setMessages((prev) => {
              const next = [...prev];
              const last = next[next.length - 1];
              if (last && last.role === "assistant") {
                next[next.length - 1] = { ...last, content: last.content + delta };
              }
              return next;
            });
          } else if (event === "done" && typeof data === "object" && data && "model_used" in data) {
            const used = String((data as { model_used: string }).model_used);
            setMessages((prev) => {
              const next = [...prev];
              const last = next[next.length - 1];
              if (last && last.role === "assistant") {
                next[next.length - 1] = { ...last, modelUsed: used };
              }
              return next;
            });
          } else if (event === "error" && typeof data === "object" && data && "detail" in data) {
            onNotice(String((data as { detail: string }).detail));
          }
        },
      );
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        setMessages((prev) => {
          const next = [...prev];
          const last = next[next.length - 1];
          if (last && last.role === "assistant") {
            next[next.length - 1] = { ...last, aborted: true };
          }
          return next;
        });
      } else {
        onNotice((err as Error).message);
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
    }
  }

  function handleSend(e: FormEvent) {
    e.preventDefault();
    void submitPrompt(input);
  }

  return (
    <Card className="mx-auto flex max-w-4xl flex-col">
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between space-y-0">
        <div>
          <CardTitle>Interactive News Agent Chat</CardTitle>
          <CardDescription>
            Retrieves relevant subscribed RSS entries via full-text search and streams cited answers.
          </CardDescription>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant={
              showFilters || selectedFeedIds.length > 0 || selectedTags.length > 0
                ? "secondary"
                : "outline"
            }
            size="sm"
            onClick={() => setShowFilters((v) => !v)}
          >
            <Filter className="size-3.5" />
            Scope
            {selectedFeedIds.length + selectedTags.length > 0 && (
              <Badge variant="default" className="ml-1 px-1.5 text-[10px]">
                {selectedFeedIds.length + selectedTags.length}
              </Badge>
            )}
          </Button>
          {messages.length > 0 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleClear}
              disabled={streaming}
              aria-label="Clear conversation"
            >
              <Trash2 className="size-3.5" />
              Clear
            </Button>
          )}
        </div>
      </CardHeader>

      {showFilters && (
        <>
          <Separator />
          <div className="space-y-3 bg-muted/20 px-6 py-4 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-medium text-muted-foreground">Timeframe:</span>
                {CHAT_TIMEFRAME_OPTIONS.map((days) => (
                  <Button
                    key={days}
                    type="button"
                    size="sm"
                    variant={timeframeDays === days ? "default" : "outline"}
                    className="h-7 px-2.5 text-xs"
                    onClick={() => setTimeframeDays(days)}
                  >
                    {days}d
                  </Button>
                ))}
              </div>

              {currentUser?.ai_managed_by_admin ? (
                <Badge variant="secondary">
                  Managed AI: {currentUser.effective_ai_label ?? "Admin Default"}
                </Badge>
              ) : (
                aiConfigs.length > 0 && (
                  <div className="flex items-center gap-2">
                    <label
                      htmlFor="chat-model-select"
                      className="font-medium text-muted-foreground"
                    >
                      Model:
                    </label>
                    <select
                      id="chat-model-select"
                      value={selectedAiConfigId}
                      onChange={(e) => setSelectedAiConfigId(e.target.value)}
                      className="h-7 rounded-md border bg-background px-2 text-xs"
                    >
                      <option value="">
                        Default ({aiConfigs[0]?.provider}/{aiConfigs[0]?.model_name})
                      </option>
                      {aiConfigs.map((cfg) => (
                        <option key={cfg.id} value={cfg.id}>
                          {cfg.provider} / {cfg.model_name}
                        </option>
                      ))}
                    </select>
                  </div>
                )
              )}
            </div>

            {availableTags.length > 0 && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-muted-foreground">
                    Filter Tags (
                    {selectedTags.length === 0 ? "All topics" : `${selectedTags.length} selected`}):
                  </span>
                  {selectedTags.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setSelectedTags([])}
                      className="text-xs text-primary hover:underline cursor-pointer"
                    >
                      Clear tags
                    </button>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {availableTags.map((item) => {
                    const active = selectedTags.includes(item.tag);
                    return (
                      <button
                        key={item.tag}
                        type="button"
                        onClick={() => toggleTag(item.tag)}
                        className={cn(
                          "rounded-md border px-2 py-0.5 text-xs transition-colors cursor-pointer",
                          active
                            ? "border-primary bg-primary text-primary-foreground"
                            : "bg-background text-muted-foreground hover:text-foreground",
                        )}
                      >
                        #{item.tag} ({item.count})
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {subscriptions.length > 0 && (
              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <span className="font-medium text-muted-foreground">
                    Filter Feeds ({selectedFeedIds.length === 0 ? "All subscribed" : `${selectedFeedIds.length} selected`}):
                  </span>
                  {selectedFeedIds.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setSelectedFeedIds([])}
                      className="text-xs text-primary hover:underline cursor-pointer"
                    >
                      Reset to all feeds
                    </button>
                  )}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {subscriptions.map((sub) => {
                    const active = selectedFeedIds.includes(sub.feed_id);
                    const label = sub.custom_title || sub.feed.title || sub.feed.url;
                    return (
                      <button
                        key={sub.id}
                        type="button"
                        onClick={() => toggleFeed(sub.feed_id)}
                        className={cn(
                          "rounded-md border px-2 py-1 text-xs transition-colors cursor-pointer",
                          active
                            ? "border-primary bg-primary text-primary-foreground"
                            : "bg-background text-muted-foreground hover:text-foreground",
                        )}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </>
      )}

      <Separator />
      <CardContent className="min-h-[420px] space-y-4 pt-6">
        {messages.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-12 text-center text-muted-foreground">
            <Bot className="mb-3 size-8" />
            <p className="text-sm font-medium text-foreground">Ask anything about your feeds</p>
            <p className="mt-1 max-w-md text-xs">
              Searching across{" "}
              {selectedFeedIds.length === 0
                ? "all subscribed feeds"
                : `${selectedFeedIds.length} selected feed(s)`}{" "}
              from the last {timeframeDays} days.
            </p>
            <div className="mt-5 flex max-w-xl flex-wrap justify-center gap-2">
              {STARTER_PROMPTS.map((starter) => (
                <Button
                  key={starter}
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-auto py-1.5 text-xs"
                  onClick={() => void submitPrompt(starter)}
                >
                  <Sparkles className="size-3" />
                  {starter}
                </Button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((msg, idx) => (
            <div
              key={idx}
              className={cn(
                "space-y-3 rounded-lg border p-3.5 text-sm",
                msg.role === "user" ? "bg-muted/40" : "bg-card",
              )}
            >
              <div className="flex gap-3">
                <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md border bg-background">
                  {msg.role === "user" ? (
                    <UserIcon className="size-4" />
                  ) : (
                    <Bot className="size-4" />
                  )}
                </div>
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="whitespace-pre-wrap leading-relaxed">
                    {msg.content ||
                      (streaming && idx === messages.length - 1
                        ? "Thinking..."
                        : msg.aborted
                          ? "(Generation stopped)"
                          : "")}
                  </div>
                  {(msg.modelUsed || msg.aborted) && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      {msg.modelUsed && (
                        <Badge variant="secondary" className="text-[10px]">
                          {msg.modelUsed}
                        </Badge>
                      )}
                      {msg.aborted && (
                        <Badge variant="outline" className="text-[10px]">
                          Stopped
                        </Badge>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {msg.role === "assistant" && msg.sources && msg.sources.length > 0 && (
                <div className="rounded-md border bg-muted/30 p-2.5">
                  <p className="mb-2 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                    Retrieved Context Articles ({msg.sources.length})
                  </p>
                  <div className="flex flex-wrap gap-1.5">
                    {msg.sources.map((s) =>
                      s.url ? (
                        <Button key={s.entry_id} variant="outline" size="sm" className="h-7 text-xs" asChild>
                          <a href={s.url} target="_blank" rel="noopener noreferrer">
                            {s.title}
                            <ExternalLink className="size-3" />
                          </a>
                        </Button>
                      ) : (
                        <Badge key={s.entry_id} variant="secondary">
                          {s.title}
                        </Badge>
                      ),
                    )}
                  </div>
                </div>
              )}
            </div>
          ))
        )}
      </CardContent>
      <Separator />
      <CardFooter className="pt-4">
        <form onSubmit={handleSend} className="flex w-full gap-2">
          <Input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Ask a question across your subscribed RSS feeds..."
            disabled={streaming}
          />
          {streaming ? (
            <Button type="button" variant="destructive" onClick={handleStop}>
              <Square className="size-3.5" />
              Stop
            </Button>
          ) : (
            <Button type="submit" disabled={!input.trim()}>
              <Send className="size-4" />
              Send
            </Button>
          )}
        </form>
      </CardFooter>
    </Card>
  );
}
