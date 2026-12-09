import {
  Archive,
  CheckCheck,
  Download,
  ExternalLink,
  Search,
  Star,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";

import { apiClient, type Entry, type Subscription } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

interface ReaderViewProps {
  subscriptions: Subscription[];
  onNotice: (msg: string) => void;
}

export function ReaderView({ subscriptions, onNotice }: ReaderViewProps) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [searchInput, setSearchInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [starredOnly, setStarredOnly] = useState(false);
  const [selectedFeedId, setSelectedFeedId] = useState<string>("");
  const [selectedEntry, setSelectedEntry] = useState<Entry | null>(null);

  const loadEntries = useCallback(
    async (opts: { append?: boolean; cursor?: string } = {}) => {
      if (!opts.append) setLoading(true);
      try {
        const page = await apiClient.listEntries({
          limit: 25,
          cursor: opts.cursor,
          feed_id: selectedFeedId || undefined,
          q: activeQuery || undefined,
          unread_only: unreadOnly,
          starred_only: starredOnly,
        });
        setEntries((prev) => (opts.append ? [...prev, ...page.items] : page.items));
        setNextCursor(page.next_cursor);
        setHasMore(page.has_more);
      } catch (err) {
        onNotice((err as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [selectedFeedId, activeQuery, unreadOnly, starredOnly, onNotice],
  );

  useEffect(() => {
    void loadEntries();
  }, [loadEntries]);

  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    setActiveQuery(searchInput.trim());
  }

  async function handleSelectEntry(entry: Entry) {
    setSelectedEntry(entry);
    if (!entry.is_read) {
      const updated = { ...entry, is_read: true };
      setSelectedEntry(updated);
      setEntries((prev) => prev.map((e) => (e.id === entry.id ? updated : e)));
      try {
        await apiClient.updateEntryState(entry.id, { is_read: true });
      } catch (err) {
        onNotice((err as Error).message);
      }
    }
  }

  async function handleToggleStar() {
    if (!selectedEntry) return;
    const nextStar = !selectedEntry.is_starred;
    const updated = { ...selectedEntry, is_starred: nextStar };
    setSelectedEntry(updated);
    setEntries((prev) => prev.map((e) => (e.id === selectedEntry.id ? updated : e)));
    try {
      await apiClient.updateEntryState(selectedEntry.id, { is_starred: nextStar });
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleBulkMarkRead() {
    try {
      const res = await apiClient.bulkMarkRead(
        selectedFeedId ? { feed_id: selectedFeedId } : {},
      );
      onNotice(`Marked ${res.updated_count} entries as read.`);
      await loadEntries();
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleArchive() {
    if (!selectedEntry) return;
    try {
      const res = await apiClient.triggerArchive(selectedEntry.id);
      onNotice(`PDF archive queued (status: ${res.status}).`);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDownloadPdf() {
    if (!selectedEntry) return;
    try {
      const blob = await apiClient.downloadBlob(
        `/api/v1/entries/${selectedEntry.id}/archive/download`,
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `ulakrss-${selectedEntry.id}.pdf`;
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
      <Card className="flex max-h-[calc(100vh-8.5rem)] flex-col gap-3 py-4">
        <CardHeader className="space-y-3 px-4">
          <form onSubmit={handleSearchSubmit} className="flex gap-2">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-muted-foreground" />
              <Input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Full-text search..."
                className="pl-8"
              />
            </div>
            <Button type="submit" variant="secondary" size="sm" className="h-9">
              Search
            </Button>
          </form>

          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <select
              aria-label="Filter by feed"
              value={selectedFeedId}
              onChange={(e) => setSelectedFeedId(e.target.value)}
              className="h-8 max-w-[165px] rounded-md border border-input bg-background px-2 text-xs outline-none"
            >
              <option value="">All feeds ({subscriptions.length})</option>
              {subscriptions.map((s) => (
                <option key={s.id} value={s.feed_id}>
                  {s.custom_title ?? s.feed.title ?? s.feed.url}
                </option>
              ))}
            </select>
            <Button variant="ghost" size="sm" onClick={handleBulkMarkRead}>
              <CheckCheck className="size-3.5" />
              Mark read
            </Button>
          </div>

          <div className="flex items-center gap-4 text-xs text-muted-foreground">
            <label className="flex items-center gap-1.5 cursor-pointer">
              <Switch checked={unreadOnly} onCheckedChange={setUnreadOnly} />
              Unread
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <Switch checked={starredOnly} onCheckedChange={setStarredOnly} />
              Starred
            </label>
          </div>
        </CardHeader>
        <Separator />
        <CardContent className="flex-1 space-y-1.5 overflow-y-auto px-3">
          {loading ? (
            <div className="space-y-2 p-2">
              <Skeleton className="h-14 w-full" />
              <Skeleton className="h-14 w-full" />
              <Skeleton className="h-14 w-full" />
            </div>
          ) : entries.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No articles match your current filter.
            </p>
          ) : (
            <>
              {entries.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  onClick={() => handleSelectEntry(entry)}
                  className={cn(
                    "w-full rounded-lg border px-3 py-2.5 text-left transition-colors cursor-pointer",
                    selectedEntry?.id === entry.id
                      ? "border-primary/40 bg-accent"
                      : "border-transparent hover:bg-muted/60",
                    entry.is_read && "opacity-70",
                  )}
                >
                  <div className="flex items-start justify-between gap-2">
                    <p className="line-clamp-2 text-sm font-medium leading-snug">{entry.title}</p>
                    {entry.is_starred && (
                      <Star className="mt-0.5 size-3.5 shrink-0 fill-amber-400 text-amber-400" />
                    )}
                  </div>
                  <div className="mt-1 flex items-center gap-2 text-xs text-muted-foreground">
                    <span className="truncate">{entry.feed_title ?? "Feed"}</span>
                    <span>·</span>
                    <span className="shrink-0">
                      {new Date(entry.published_at).toLocaleDateString()}
                    </span>
                  </div>
                </button>
              ))}
              {hasMore && nextCursor && (
                <Button
                  variant="outline"
                  size="sm"
                  className="mt-2 w-full"
                  onClick={() => loadEntries({ append: true, cursor: nextCursor })}
                >
                  Load more
                </Button>
              )}
            </>
          )}
        </CardContent>
      </Card>

      <Card className="min-h-[60vh]">
        {!selectedEntry ? (
          <CardContent className="flex h-full flex-col items-center justify-center py-20 text-center text-muted-foreground">
            <p className="text-sm font-medium text-foreground">Select an article to read</p>
            <p className="mt-1 text-xs">
              All article HTML is sanitized server-side with nh3 before storage.
            </p>
          </CardContent>
        ) : (
          <>
            <CardHeader className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="secondary">{selectedEntry.feed_title ?? "RSS Feed"}</Badge>
                <span className="text-xs text-muted-foreground">
                  {selectedEntry.author ? `${selectedEntry.author} · ` : ""}
                  {new Date(selectedEntry.published_at).toLocaleString()}
                </span>
              </div>
              <CardTitle className="text-2xl leading-snug">{selectedEntry.title}</CardTitle>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <Button variant="outline" size="sm" onClick={handleToggleStar}>
                  <Star
                    className={cn(
                      "size-3.5",
                      selectedEntry.is_starred && "fill-amber-400 text-amber-400",
                    )}
                  />
                  {selectedEntry.is_starred ? "Starred" : "Star"}
                </Button>
                <Button variant="outline" size="sm" onClick={handleArchive}>
                  <Archive className="size-3.5" />
                  Archive PDF
                </Button>
                <Button variant="outline" size="sm" onClick={handleDownloadPdf}>
                  <Download className="size-3.5" />
                  Download PDF
                </Button>
                {selectedEntry.url && (
                  <Button size="sm" asChild>
                    <a href={selectedEntry.url} target="_blank" rel="noopener noreferrer">
                      Open Original
                      <ExternalLink className="size-3.5" />
                    </a>
                  </Button>
                )}
              </div>
            </CardHeader>
            <Separator />
            <CardContent className="pt-6">
              {selectedEntry.content_html ? (
                <div
                  className="rss-prose max-w-none"
                  dangerouslySetInnerHTML={{ __html: selectedEntry.content_html }}
                />
              ) : (
                <p className="rss-prose whitespace-pre-wrap">{selectedEntry.content_text}</p>
              )}
            </CardContent>
          </>
        )}
      </Card>
    </div>
  );
}
