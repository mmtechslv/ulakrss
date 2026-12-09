import {
  Archive,
  CheckCheck,
  Download,
  ExternalLink,
  Keyboard,
  Mail,
  MailOpen,
  RefreshCw,
  Search,
  Star,
  Tag,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";

import {
  apiClient,
  type Entry,
  type EntryStats,
  type Subscription,
  type TagCount,
} from "@/api";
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
  stats: EntryStats;
  onStatsChange: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function ReaderView({ subscriptions, stats, onStatsChange, onNotice }: ReaderViewProps) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshingFeed, setRefreshingFeed] = useState(false);
  const [showShortcuts, setShowShortcuts] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [starredOnly, setStarredOnly] = useState(false);
  const [selectedFeedId, setSelectedFeedId] = useState<string>("");
  const [selectedTag, setSelectedTag] = useState<string>("");
  const [topTags, setTopTags] = useState<TagCount[]>([]);
  const [selectedEntry, setSelectedEntry] = useState<Entry | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  const loadTags = useCallback(async () => {
    try {
      const tags = await apiClient.listEntryTags(40);
      setTopTags(tags);
    } catch {
      // ignore non-critical tag facet error
    }
  }, []);

  const loadEntries = useCallback(
    async (opts: { append?: boolean; cursor?: string } = {}) => {
      if (!opts.append) setLoading(true);
      try {
        const page = await apiClient.listEntries({
          limit: 25,
          cursor: opts.cursor,
          feed_id: selectedFeedId || undefined,
          tag: selectedTag || undefined,
          q: activeQuery || undefined,
          unread_only: unreadOnly,
          starred_only: starredOnly,
        });
        setEntries((prev) => (opts.append ? [...prev, ...page.items] : page.items));
        setNextCursor(page.next_cursor);
        setHasMore(page.has_more);
        if (!opts.append) {
          void loadTags();
        }
      } catch (err) {
        onNotice((err as Error).message);
      } finally {
        setLoading(false);
      }
    },
    [selectedFeedId, selectedTag, activeQuery, unreadOnly, starredOnly, loadTags, onNotice],
  );

  useEffect(() => {
    void loadEntries();
  }, [loadEntries]);

  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    setActiveQuery(searchInput.trim());
  }

  const handleSelectEntry = useCallback(
    async (entry: Entry) => {
      setSelectedEntry(entry);
      if (!entry.is_read) {
        const updated = { ...entry, is_read: true };
        setSelectedEntry(updated);
        setEntries((prev) => prev.map((e) => (e.id === entry.id ? updated : e)));
        try {
          await apiClient.updateEntryState(entry.id, { is_read: true });
          await onStatsChange();
        } catch (err) {
          onNotice((err as Error).message);
        }
      }
    },
    [onStatsChange, onNotice],
  );

  const handleToggleRead = useCallback(async () => {
    if (!selectedEntry) return;
    const nextRead = !selectedEntry.is_read;
    const updated = { ...selectedEntry, is_read: nextRead };
    setSelectedEntry(updated);
    setEntries((prev) => prev.map((e) => (e.id === selectedEntry.id ? updated : e)));
    try {
      await apiClient.updateEntryState(selectedEntry.id, { is_read: nextRead });
      await onStatsChange();
    } catch (err) {
      onNotice((err as Error).message);
    }
  }, [selectedEntry, onStatsChange, onNotice]);

  const handleToggleStar = useCallback(async () => {
    if (!selectedEntry) return;
    const nextStar = !selectedEntry.is_starred;
    const updated = { ...selectedEntry, is_starred: nextStar };
    setSelectedEntry(updated);
    setEntries((prev) => prev.map((e) => (e.id === selectedEntry.id ? updated : e)));
    try {
      await apiClient.updateEntryState(selectedEntry.id, { is_starred: nextStar });
      await onStatsChange();
    } catch (err) {
      onNotice((err as Error).message);
    }
  }, [selectedEntry, onStatsChange, onNotice]);

  // Keyboard shortcuts: j/k navigate, s star, m read/unread, o/v open original, / search, ? help
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      const isTyping =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable);
      if (isTyping || e.metaKey || e.ctrlKey || e.altKey) return;

      if (e.key === "/") {
        e.preventDefault();
        searchInputRef.current?.focus();
        return;
      }
      if (e.key === "?") {
        e.preventDefault();
        setShowShortcuts((v) => !v);
        return;
      }
      if (e.key === "j" || e.key === "k") {
        if (entries.length === 0) return;
        e.preventDefault();
        const currentIdx = selectedEntry
          ? entries.findIndex((item) => item.id === selectedEntry.id)
          : -1;
        const nextIdx =
          e.key === "j"
            ? Math.min(currentIdx + 1, entries.length - 1)
            : Math.max(currentIdx - 1, 0);
        const nextEntry = entries[nextIdx];
        if (nextEntry) {
          void handleSelectEntry(nextEntry);
          document
            .querySelector<HTMLButtonElement>(`[data-entry-id="${nextEntry.id}"]`)
            ?.scrollIntoView({ block: "nearest" });
        }
        return;
      }
      if (e.key === "s" && selectedEntry) {
        e.preventDefault();
        void handleToggleStar();
        return;
      }
      if (e.key === "m" && selectedEntry) {
        e.preventDefault();
        void handleToggleRead();
        return;
      }
      if ((e.key === "o" || e.key === "v") && selectedEntry?.url) {
        e.preventDefault();
        window.open(selectedEntry.url, "_blank", "noopener,noreferrer");
      }
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [entries, selectedEntry, handleSelectEntry, handleToggleStar, handleToggleRead]);

  async function handleBulkMarkRead() {
    try {
      const res = await apiClient.bulkMarkRead(
        selectedFeedId ? { feed_id: selectedFeedId } : {},
      );
      onNotice(`Marked ${res.updated_count} entries as read.`);
      await Promise.all([loadEntries(), onStatsChange()]);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleRefreshSelectedFeed() {
    const sub = subscriptions.find((s) => s.feed_id === selectedFeedId);
    if (!sub) return;
    setRefreshingFeed(true);
    try {
      const res = await apiClient.refreshSubscription(sub.id);
      if (res.status === "error") {
        onNotice(`Feed refresh failed: ${res.error ?? "unknown error"}`);
      } else {
        onNotice(
          res.status === "not_modified"
            ? "Feed is already up to date (304 Not Modified)."
            : `Polled feed: ${res.new_entries} new article(s).`,
        );
        await Promise.all([loadEntries(), onStatsChange()]);
      }
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setRefreshingFeed(false);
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
    <div className="space-y-3">
      {showShortcuts && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-card px-4 py-2 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">Shortcuts:</span>
          <span>
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">j</kbd> /{" "}
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">k</kbd> next/prev
          </span>
          <span>
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">s</kbd> star
          </span>
          <span>
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">m</kbd> read/unread
          </span>
          <span>
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">o</kbd> open original
          </span>
          <span>
            <kbd className="rounded border bg-muted px-1.5 py-0.5 font-mono">/</kbd> search
          </span>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[360px_1fr]">
        <Card className="flex max-h-[calc(100vh-8.5rem)] flex-col gap-3 py-4">
          <CardHeader className="space-y-3 px-4">
            <form onSubmit={handleSearchSubmit} className="flex gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-2.5 left-2.5 size-4 text-muted-foreground" />
                <Input
                  ref={searchInputRef}
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Full-text search (press /)..."
                  className="pl-8"
                />
              </div>
              <Button type="submit" variant="secondary" size="sm" className="h-9">
                Search
              </Button>
            </form>

            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-1.5">
                <select
                  aria-label="Filter by feed"
                  value={selectedFeedId}
                  onChange={(e) => setSelectedFeedId(e.target.value)}
                  className="h-8 max-w-[175px] rounded-md border border-input bg-background px-2 text-xs outline-none"
                >
                  <option value="">All feeds ({stats.total_unread} unread)</option>
                  {subscriptions.map((s) => {
                    const count = stats.unread_by_feed[s.feed_id] ?? 0;
                    const label = s.custom_title ?? s.feed.title ?? s.feed.url;
                    return (
                      <option key={s.id} value={s.feed_id}>
                        {label} {count > 0 ? `(${count})` : ""}
                      </option>
                    );
                  })}
                </select>
                {selectedFeedId && (
                  <Button
                    variant="outline"
                    size="icon"
                    className="size-8"
                    onClick={handleRefreshSelectedFeed}
                    disabled={refreshingFeed}
                    title="Poll feed now"
                  >
                    <RefreshCw className={cn("size-3.5", refreshingFeed && "animate-spin")} />
                  </Button>
                )}
              </div>
              <div className="flex items-center gap-1">
                <Button variant="ghost" size="sm" onClick={handleBulkMarkRead}>
                  <CheckCheck className="size-3.5" />
                  Mark read
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  className="size-8"
                  onClick={() => setShowShortcuts((v) => !v)}
                  title="Keyboard shortcuts (?)"
                >
                  <Keyboard className="size-3.5" />
                </Button>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
              <label className="flex items-center gap-1.5 cursor-pointer">
                <Switch checked={unreadOnly} onCheckedChange={setUnreadOnly} />
                Unread ({stats.total_unread})
              </label>
              <label className="flex items-center gap-1.5 cursor-pointer">
                <Switch checked={starredOnly} onCheckedChange={setStarredOnly} />
                Starred ({stats.total_starred})
              </label>
            </div>

            {(topTags.length > 0 || selectedTag) && (
              <div className="flex flex-wrap items-center gap-2 pt-0.5">
                <Tag className="size-3.5 shrink-0 text-muted-foreground" />
                <select
                  aria-label="Filter by tag"
                  value={selectedTag}
                  onChange={(e) => setSelectedTag(e.target.value)}
                  className="h-7 flex-1 min-w-0 rounded-md border border-input bg-background px-2 text-xs shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <option value="">All tags</option>
                  {topTags.map((item) => (
                    <option key={item.tag} value={item.tag}>
                      #{item.tag} ({item.count})
                    </option>
                  ))}
                  {selectedTag && !topTags.some((t) => t.tag === selectedTag) && (
                    <option value={selectedTag}>#{selectedTag}</option>
                  )}
                </select>
                {selectedTag && (
                  <Badge
                    variant="secondary"
                    className="cursor-pointer gap-1 text-[11px]"
                    onClick={() => setSelectedTag("")}
                    title="Clear tag filter"
                  >
                    #{selectedTag} ×
                  </Badge>
                )}
              </div>
            )}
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
                    data-entry-id={entry.id}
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
                    {entry.tags && entry.tags.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {entry.tags.slice(0, 3).map((tag) => (
                          <Badge
                            key={tag}
                            variant={selectedTag === tag ? "default" : "secondary"}
                            className="px-1.5 py-0 text-[10px] font-normal cursor-pointer"
                            onClick={(e) => {
                              e.stopPropagation();
                              setSelectedTag((prev) => (prev === tag ? "" : tag));
                            }}
                          >
                            #{tag}
                          </Badge>
                        ))}
                      </div>
                    )}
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
                Press <kbd className="rounded border bg-muted px-1 font-mono">j</kbd> to start
                reading, or <kbd className="rounded border bg-muted px-1 font-mono">?</kbd> for
                shortcuts.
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
                {selectedEntry.tags && selectedEntry.tags.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {selectedEntry.tags.map((tag) => (
                      <Badge
                        key={tag}
                        variant={selectedTag === tag ? "default" : "outline"}
                        className="cursor-pointer text-xs font-normal"
                        onClick={() => setSelectedTag((prev) => (prev === tag ? "" : tag))}
                      >
                        #{tag}
                      </Badge>
                    ))}
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <Button variant="outline" size="sm" onClick={handleToggleRead}>
                    {selectedEntry.is_read ? (
                      <Mail className="size-3.5" />
                    ) : (
                      <MailOpen className="size-3.5" />
                    )}
                    {selectedEntry.is_read ? "Mark Unread" : "Mark Read"}
                  </Button>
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
    </div>
  );
}
