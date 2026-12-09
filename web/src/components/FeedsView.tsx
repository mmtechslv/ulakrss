import {
  Compass,
  Download,
  FileUp,
  Plus,
  RefreshCw,
  Rss,
  Trash2,
} from "lucide-react";
import { type FormEvent, useState } from "react";

import { apiClient, type DiscoveredFeed, type Subscription } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

interface FeedsViewProps {
  subscriptions: Subscription[];
  unreadByFeed: Record<string, number>;
  onReload: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function FeedsView({ subscriptions, unreadByFeed, onReload, onNotice }: FeedsViewProps) {
  const [feedUrl, setFeedUrl] = useState("");
  const [category, setCategory] = useState("");
  const [autoArchive, setAutoArchive] = useState(false);
  const [discovered, setDiscovered] = useState<DiscoveredFeed[]>([]);
  const [opmlXml, setOpmlXml] = useState("");
  const [pollingSubId, setPollingSubId] = useState<string | null>(null);

  async function handleSubscribe(e: FormEvent) {
    e.preventDefault();
    try {
      await apiClient.createSubscription({
        url: feedUrl.trim(),
        category: category.trim() || null,
        auto_archive_enabled: autoArchive,
      });
      setFeedUrl("");
      setCategory("");
      setAutoArchive(false);
      setDiscovered([]);
      await onReload();
      onNotice("Subscribed to feed. Worker will poll new entries shortly.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDiscover() {
    if (!feedUrl.trim()) return;
    try {
      const results = await apiClient.discoverFeeds(feedUrl.trim());
      setDiscovered(results);
      if (results.length === 0) {
        onNotice("No RSS/Atom feed links found at that URL.");
      }
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleToggleAutoArchive(sub: Subscription, enabled: boolean) {
    try {
      await apiClient.updateSubscription(sub.id, { auto_archive_enabled: enabled });
      await onReload();
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDelete(id: string) {
    try {
      await apiClient.deleteSubscription(id);
      await onReload();
      onNotice("Unsubscribed from feed.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handlePollNow(sub: Subscription) {
    setPollingSubId(sub.id);
    try {
      const res = await apiClient.refreshSubscription(sub.id);
      await onReload();
      if (res.status === "error") {
        onNotice(`Poll failed: ${res.error ?? "unknown error"}`);
      } else if (res.status === "not_modified") {
        onNotice("Feed is up to date (304 Not Modified).");
      } else {
        onNotice(`Polled feed: ${res.new_entries} new article(s).`);
      }
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setPollingSubId(null);
    }
  }

  async function handleOpmlImport(e: FormEvent) {
    e.preventDefault();
    if (!opmlXml.trim()) return;
    try {
      const res = await apiClient.importOpml(opmlXml);
      setOpmlXml("");
      await onReload();
      onNotice(
        `OPML import complete: ${res.imported} added, ${res.skipped_existing} existing, ${res.rejected_ssrf} rejected.`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleOpmlExport() {
    try {
      const blob = await apiClient.downloadBlob("/api/v1/subscriptions/export/opml");
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "ulakrss-subscriptions.opml";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[400px_1fr]">
      <div className="space-y-6">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Add RSS / Atom Feed</CardTitle>
            <CardDescription className="text-xs">
              Paste a feed URL directly or click Discover on any website URL.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <form onSubmit={handleSubscribe} className="space-y-3">
              <div className="space-y-1.5">
                <Label htmlFor="feed-url">Feed or Website URL</Label>
                <div className="flex gap-2">
                  <Input
                    id="feed-url"
                    type="url"
                    placeholder="https://hackaday.com/feed/"
                    value={feedUrl}
                    onChange={(e) => setFeedUrl(e.target.value)}
                    required
                  />
                  <Button type="button" variant="outline" size="sm" onClick={handleDiscover}>
                    <Compass className="size-4" />
                    Discover
                  </Button>
                </div>
              </div>

              {discovered.length > 0 && (
                <div className="space-y-1.5 rounded-lg border bg-muted/40 p-2.5">
                  <p className="text-xs font-medium text-muted-foreground">Discovered Feeds:</p>
                  {discovered.map((item) => (
                    <button
                      key={item.url}
                      type="button"
                      onClick={() => setFeedUrl(item.url)}
                      className="block w-full truncate rounded px-2 py-1 text-left text-xs hover:bg-accent cursor-pointer"
                    >
                      <strong>{item.title ?? "Feed"}</strong> — {item.url}
                    </button>
                  ))}
                </div>
              )}

              <div className="space-y-1.5">
                <Label htmlFor="feed-cat">Category (optional)</Label>
                <Input
                  id="feed-cat"
                  placeholder="e.g. Tech, Geopolitics, Security"
                  value={category}
                  onChange={(e) => setCategory(e.target.value)}
                />
              </div>

              <div className="flex items-center justify-between rounded-lg border p-3">
                <div className="space-y-0.5">
                  <Label htmlFor="auto-arch-new">Auto-archive PDFs</Label>
                  <p className="text-xs text-muted-foreground">
                    Automatically save new entries as WeasyPrint PDFs
                  </p>
                </div>
                <Switch
                  id="auto-arch-new"
                  checked={autoArchive}
                  onCheckedChange={setAutoArchive}
                />
              </div>

              <Button type="submit" className="w-full">
                <Plus className="size-4" />
                Subscribe
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-base">OPML 2.0 Import / Export</CardTitle>
            <CardDescription className="text-xs">
              Migrate feeds in or out of UlakRSS cleanly.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <form onSubmit={handleOpmlImport} className="space-y-3">
              <Textarea
                rows={4}
                placeholder="Paste OPML 2.0 XML here..."
                value={opmlXml}
                onChange={(e) => setOpmlXml(e.target.value)}
              />
              <div className="flex gap-2">
                <Button type="submit" variant="secondary" size="sm">
                  <FileUp className="size-4" />
                  Import OPML
                </Button>
                <Button type="button" variant="outline" size="sm" onClick={handleOpmlExport}>
                  <Download className="size-4" />
                  Export OPML
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader className="flex flex-row items-center justify-between space-y-0">
          <div>
            <CardTitle className="text-base">Subscriptions</CardTitle>
            <CardDescription className="text-xs">
              Feeds are deduplicated globally across users while state stays private.
            </CardDescription>
          </div>
          <Badge variant="secondary">{subscriptions.length} active</Badge>
        </CardHeader>
        <Separator />
        <CardContent className="divide-y pt-2">
          {subscriptions.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-16 text-center text-muted-foreground">
              <Rss className="mb-3 size-7" />
              <p className="text-sm font-medium text-foreground">No subscriptions yet</p>
              <p className="mt-1 text-xs">Add your first RSS/Atom feed on the left.</p>
            </div>
          ) : (
            subscriptions.map((sub) => (
              <div
                key={sub.id}
                className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <p className="truncate text-sm font-medium">
                      {sub.custom_title ?? sub.feed.title ?? sub.feed.url}
                    </p>
                    {(unreadByFeed[sub.feed_id] ?? 0) > 0 && (
                      <Badge variant="secondary">{unreadByFeed[sub.feed_id]} unread</Badge>
                    )}
                    {sub.category && <Badge variant="outline">{sub.category}</Badge>}
                    {sub.feed.failure_count > 0 && (
                      <Badge variant="destructive">failures: {sub.feed.failure_count}</Badge>
                    )}
                  </div>
                  <p className="truncate text-xs text-muted-foreground">{sub.feed.url}</p>
                </div>

                <div className="flex shrink-0 items-center gap-3">
                  <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
                    <Switch
                      checked={sub.auto_archive_enabled}
                      onCheckedChange={(checked) => handleToggleAutoArchive(sub, checked)}
                    />
                    Auto-PDF
                  </label>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={pollingSubId === sub.id}
                    onClick={() => handlePollNow(sub)}
                  >
                    <RefreshCw
                      className={cn("size-3.5", pollingSubId === sub.id && "animate-spin")}
                    />
                    Poll
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    onClick={() => handleDelete(sub.id)}
                    aria-label="Unsubscribe"
                  >
                    <Trash2 className="size-4 text-muted-foreground hover:text-destructive" />
                  </Button>
                </div>
              </div>
            ))
          )}
        </CardContent>
      </Card>
    </div>
  );
}
