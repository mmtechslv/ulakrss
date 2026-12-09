import { Bot, ExternalLink, Loader2, Send, User as UserIcon } from "lucide-react";
import { type FormEvent, useState } from "react";

import { apiClient } from "@/api";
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
import { cn } from "@/lib/utils";

interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

interface ChatSource {
  entry_id: string;
  title: string;
  url: string | null;
}

interface ChatViewProps {
  onNotice: (msg: string) => void;
}

export function ChatView({ onNotice }: ChatViewProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [sources, setSources] = useState<ChatSource[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [modelUsed, setModelUsed] = useState<string | null>(null);

  async function handleSend(e: FormEvent) {
    e.preventDefault();
    const prompt = input.trim();
    if (!prompt || streaming) return;

    const history = messages.slice(-10);
    setInput("");
    setStreaming(true);
    setMessages((prev) => [...prev, { role: "user", content: prompt }, { role: "assistant", content: "" }]);

    try {
      await apiClient.streamSSE(
        "/api/v1/chat/stream",
        {
          method: "POST",
          body: JSON.stringify({ message: prompt, history }),
        },
        (event, data) => {
          if (event === "sources" && typeof data === "object" && data && "sources" in data) {
            setSources((data as { sources: ChatSource[] }).sources);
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
            setModelUsed(String((data as { model_used: string }).model_used));
          } else if (event === "error" && typeof data === "object" && data && "detail" in data) {
            onNotice(String((data as { detail: string }).detail));
          }
        },
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setStreaming(false);
    }
  }

  return (
    <Card className="mx-auto flex max-w-4xl flex-col">
      <CardHeader className="flex flex-row items-center justify-between space-y-0">
        <div>
          <CardTitle>Interactive News Agent Chat</CardTitle>
          <CardDescription>
            Retrieves relevant subscribed RSS entries via full-text search and streams cited answers.
          </CardDescription>
        </div>
        {modelUsed && <Badge variant="secondary">{modelUsed}</Badge>}
      </CardHeader>
      <Separator />
      <CardContent className="min-h-[420px] space-y-4 pt-6">
        {messages.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 text-center text-muted-foreground">
            <Bot className="mb-3 size-8" />
            <p className="text-sm font-medium text-foreground">Ask anything about your feeds</p>
            <p className="mt-1 max-w-md text-xs">
              Example: &ldquo;What are the biggest hardware or security stories from my feeds this
              week?&rdquo;
            </p>
          </div>
        ) : (
          messages.map((msg, idx) => (
            <div
              key={idx}
              className={cn(
                "flex gap-3 rounded-lg border p-3.5 text-sm",
                msg.role === "user" ? "bg-muted/40" : "bg-card",
              )}
            >
              <div className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md border bg-background">
                {msg.role === "user" ? (
                  <UserIcon className="size-4" />
                ) : (
                  <Bot className="size-4" />
                )}
              </div>
              <div className="min-w-0 flex-1 whitespace-pre-wrap leading-relaxed">
                {msg.content || (streaming && idx === messages.length - 1 ? "Thinking..." : "")}
              </div>
            </div>
          ))
        )}

        {sources.length > 0 && (
          <div className="rounded-lg border bg-muted/30 p-3">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              Retrieved Context Articles ({sources.length})
            </p>
            <div className="flex flex-wrap gap-1.5">
              {sources.map((s) =>
                s.url ? (
                  <Button key={s.entry_id} variant="outline" size="sm" asChild>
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
          <Button type="submit" disabled={streaming || !input.trim()}>
            {streaming ? <Loader2 className="size-4 animate-spin" /> : <Send className="size-4" />}
            Send
          </Button>
        </form>
      </CardFooter>
    </Card>
  );
}
