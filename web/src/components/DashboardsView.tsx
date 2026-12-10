import {
  Ban,
  CalendarClock,
  ExternalLink,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
} from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { apiClient, type Dashboard, type DashboardSnapshot, type Subscription } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

interface DashboardsViewProps {
  dashboards: Dashboard[];
  subscriptions: Subscription[];
  onReload: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function DashboardsView({
  dashboards,
  subscriptions,
  onReload,
  onNotice,
}: DashboardsViewProps) {
  const [activeId, setActiveId] = useState<string | null>(dashboards[0]?.id ?? null);
  const [snapshots, setSnapshots] = useState<DashboardSnapshot[]>([]);
  const [activeSnapId, setActiveSnapId] = useState<string | null>(null);
  const [refreshStatus, setRefreshStatus] = useState<string | null>(null);
  const [activeRefreshSnapId, setActiveRefreshSnapId] = useState<string | null>(null);
  const [cooldownSeconds, setCooldownSeconds] = useState(0);
  const refreshLockRef = useRef(false);

  useEffect(() => {
    if (cooldownSeconds <= 0) return;
    const timer = window.setTimeout(() => {
      setCooldownSeconds((prev) => Math.max(0, prev - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [cooldownSeconds]);

  // Shared Create / Edit dialog state
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [timeframeDays, setTimeframeDays] = useState("7");
  const [selectedFeedIds, setSelectedFeedIds] = useState<string[]>([]);
  const [autoSchedule, setAutoSchedule] = useState(false);
  const [scheduleCron, setScheduleCron] = useState("0 8 * * 0");
  const [maxSnapshots, setMaxSnapshots] = useState("12");

  useEffect(() => {
    if (!activeId && dashboards.length > 0) {
      setActiveId(dashboards[0].id);
    } else if (activeId && !dashboards.some((d) => d.id === activeId)) {
      setActiveId(dashboards[0]?.id ?? null);
    }
  }, [dashboards, activeId]);

  useEffect(() => {
    if (!activeId) {
      setSnapshots([]);
      setActiveSnapId(null);
      return;
    }
    let cancelled = false;
    void apiClient.listSnapshots(activeId).then((page) => {
      if (cancelled) return;
      setSnapshots(page.items);
      setActiveSnapId((prev) =>
        prev && page.items.some((s) => s.id === prev) ? prev : (page.items[0]?.id ?? null),
      );
    });
    return () => {
      cancelled = true;
    };
  }, [activeId]);

  const activeDashboard = dashboards.find((d) => d.id === activeId) ?? null;
  const activeSnapshot = snapshots.find((s) => s.id === activeSnapId) ?? null;
  const digest = activeSnapshot?.content_json ?? null;

  function openCreateDialog() {
    setEditingId(null);
    setTitle("");
    setPrompt("");
    setTimeframeDays("7");
    setSelectedFeedIds([]);
    setAutoSchedule(false);
    setScheduleCron("0 8 * * 0");
    setMaxSnapshots("12");
    setDialogOpen(true);
  }

  function openEditDialog(dashboard: Dashboard) {
    setEditingId(dashboard.id);
    setTitle(dashboard.title);
    setPrompt(dashboard.prompt);
    setTimeframeDays(String(dashboard.timeframe_days));
    setSelectedFeedIds(dashboard.feed_ids ?? []);
    setAutoSchedule(dashboard.auto_schedule_enabled);
    setScheduleCron(dashboard.schedule_cron ?? "0 8 * * 0");
    setMaxSnapshots(
      dashboard.max_archived_snapshots ? String(dashboard.max_archived_snapshots) : "12",
    );
    setDialogOpen(true);
  }

  function toggleFeedSelection(feedId: string) {
    setSelectedFeedIds((prev) =>
      prev.includes(feedId) ? prev.filter((id) => id !== feedId) : [...prev, feedId],
    );
  }

  async function handleSaveDashboard(e: FormEvent) {
    e.preventDefault();
    const payload = {
      title: title.trim(),
      prompt: prompt.trim(),
      feed_ids: selectedFeedIds.length > 0 ? selectedFeedIds : null,
      timeframe_days: Number(timeframeDays) || 7,
      auto_schedule_enabled: autoSchedule,
      schedule_cron: autoSchedule ? scheduleCron.trim() : null,
      max_archived_snapshots: autoSchedule && maxSnapshots ? Number(maxSnapshots) : null,
    };

    try {
      if (editingId) {
        await apiClient.updateDashboard(editingId, payload);
        setDialogOpen(false);
        await onReload();
        onNotice(`Updated dashboard "${payload.title}".`);
      } else {
        const created = await apiClient.createDashboard(payload);
        setDialogOpen(false);
        await onReload();
        setActiveId(created.id);
        onNotice(`Created dashboard "${created.title}".`);
      }
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDelete(id: string) {
    try {
      await apiClient.deleteDashboard(id);
      await onReload();
      onNotice("Deleted dashboard.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDeleteSnapshot(snapshotId: string) {
    if (!activeId) return;
    try {
      await apiClient.deleteSnapshot(snapshotId);
      const page = await apiClient.listSnapshots(activeId);
      setSnapshots(page.items);
      setActiveSnapId(page.items[0]?.id ?? null);
      onNotice("Deleted snapshot.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleRefresh() {
    if (!activeId || refreshLockRef.current || refreshStatus !== null || cooldownSeconds > 0) {
      return;
    }
    refreshLockRef.current = true;
    setCooldownSeconds(3);
    setRefreshStatus("Queued snapshot...");
    try {
      const res = await apiClient.refreshDashboard(activeId);
      setActiveRefreshSnapId(res.snapshot_id);
      let wasCancelled = false;
      await apiClient.streamSSE(res.stream_url, { method: "GET" }, (event, data) => {
        if (event === "status" && typeof data === "object" && data && "status" in data) {
          const st = (data as { status: string }).status;
          if (st === "cancelled") {
            wasCancelled = true;
            setRefreshStatus(null);
            setActiveRefreshSnapId(null);
          } else {
            setRefreshStatus(`Status: ${st}`);
          }
        } else if (event === "snapshot") {
          setRefreshStatus(null);
          setActiveRefreshSnapId(null);
          setActiveSnapId(res.snapshot_id);
        }
      });
      if (wasCancelled) {
        onNotice("Digest generation cancelled.");
      }
      const page = await apiClient.listSnapshots(activeId);
      setSnapshots(page.items);
      setActiveSnapId(res.snapshot_id);
    } catch (err) {
      setRefreshStatus(null);
      setActiveRefreshSnapId(null);
      onNotice((err as Error).message);
    } finally {
      refreshLockRef.current = false;
    }
  }

  async function handleCancelRefresh() {
    if (!activeRefreshSnapId) return;
    try {
      await apiClient.cancelSnapshot(activeRefreshSnapId);
      setRefreshStatus(null);
      setActiveRefreshSnapId(null);
      onNotice("Digest generation cancelled.");
      if (activeId) {
        const page = await apiClient.listSnapshots(activeId);
        setSnapshots(page.items);
        setActiveSnapId(activeRefreshSnapId);
      }
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[300px_1fr]">
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editingId ? "Edit Smart Dashboard" : "Create Smart Dashboard"}</DialogTitle>
            <DialogDescription>
              Define a topic prompt, optional feed subset, and timeframe to synthesize briefings.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={handleSaveDashboard} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="dash-title">Title</Label>
              <Input
                id="dash-title"
                placeholder="e.g. Hardware & Security Radar"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                required
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="dash-prompt">Briefing Prompt</Label>
              <Textarea
                id="dash-prompt"
                placeholder="Summarize key stories from the last 7 days grouped by topic..."
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                required
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="dash-days">Timeframe (days)</Label>
              <Input
                id="dash-days"
                type="number"
                min={1}
                max={90}
                value={timeframeDays}
                onChange={(e) => setTimeframeDays(e.target.value)}
              />
            </div>

            {subscriptions.length > 0 && (
              <div className="space-y-2">
                <Label>
                  Scope to Feeds{" "}
                  <span className="text-xs font-normal text-muted-foreground">
                    ({selectedFeedIds.length === 0 ? "All feeds" : `${selectedFeedIds.length} selected`})
                  </span>
                </Label>
                <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto rounded-lg border p-2">
                  {subscriptions.map((sub) => {
                    const selected = selectedFeedIds.includes(sub.feed_id);
                    const label = sub.custom_title ?? sub.feed.title ?? sub.feed.url;
                    return (
                      <button
                        key={sub.id}
                        type="button"
                        onClick={() => toggleFeedSelection(sub.feed_id)}
                        className={cn(
                          "rounded-md border px-2 py-1 text-xs transition-colors cursor-pointer",
                          selected
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-muted/40 text-foreground hover:bg-accent",
                        )}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            <div className="flex items-center justify-between rounded-lg border p-3">
              <div className="space-y-0.5">
                <Label htmlFor="dash-cron-switch">Scheduled Archive Mode</Label>
                <p className="text-xs text-muted-foreground">
                  Opt-in cron job to archive periodic snapshots automatically
                </p>
              </div>
              <Switch
                id="dash-cron-switch"
                checked={autoSchedule}
                onCheckedChange={setAutoSchedule}
              />
            </div>
            {autoSchedule && (
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1.5">
                  <Label htmlFor="dash-cron">Cron Expression</Label>
                  <Input
                    id="dash-cron"
                    value={scheduleCron}
                    onChange={(e) => setScheduleCron(e.target.value)}
                    placeholder="0 8 * * 0"
                    required
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="dash-max">Keep Snapshots</Label>
                  <Input
                    id="dash-max"
                    type="number"
                    min={1}
                    max={365}
                    value={maxSnapshots}
                    onChange={(e) => setMaxSnapshots(e.target.value)}
                  />
                </div>
              </div>
            )}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setDialogOpen(false)}>
                Cancel
              </Button>
              <Button type="submit">{editingId ? "Save Changes" : "Create Dashboard"}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Card className="h-fit">
        <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-3">
          <div>
            <CardTitle className="text-base">Smart Dashboards</CardTitle>
            <CardDescription className="text-xs">On-demand &amp; scheduled AI briefings</CardDescription>
          </div>
          <Button size="icon" variant="outline" onClick={openCreateDialog} aria-label="New dashboard">
            <Plus className="size-4" />
          </Button>
        </CardHeader>
        <CardContent className="space-y-1.5">
          {dashboards.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground">
              No dashboards yet. Click <strong>+</strong> to create one.
            </p>
          ) : (
            dashboards.map((d) => (
              <div
                key={d.id}
                className={cn(
                  "group flex items-center justify-between rounded-lg border px-3 py-2.5 text-sm transition-colors",
                  d.id === activeId
                    ? "border-primary/40 bg-accent text-accent-foreground"
                    : "border-transparent hover:bg-muted/60",
                )}
              >
                <button
                  type="button"
                  onClick={() => setActiveId(d.id)}
                  className="flex flex-1 flex-col items-start gap-0.5 text-left cursor-pointer"
                >
                  <span className="font-medium leading-snug">{d.title}</span>
                  <span className="flex items-center gap-2 text-xs text-muted-foreground">
                    <span>Last {d.timeframe_days}d</span>
                    {d.feed_ids && d.feed_ids.length > 0 && (
                      <span>· {d.feed_ids.length} feed(s)</span>
                    )}
                    {d.auto_schedule_enabled && (
                      <span className="inline-flex items-center gap-1">
                        <CalendarClock className="size-3" />
                        {d.schedule_cron}
                      </span>
                    )}
                  </span>
                </button>
                <div className="flex items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100">
                  <Button
                    size="icon"
                    variant="ghost"
                    className="size-7"
                    onClick={() => openEditDialog(d)}
                    aria-label={`Edit ${d.title}`}
                  >
                    <Pencil className="size-3.5 text-muted-foreground" />
                  </Button>
                  <Button
                    size="icon"
                    variant="ghost"
                    className="size-7"
                    onClick={() => handleDelete(d.id)}
                    aria-label={`Delete ${d.title}`}
                  >
                    <Trash2 className="size-3.5 text-muted-foreground hover:text-destructive" />
                  </Button>
                </div>
              </div>
            ))
          )}
        </CardContent>
      </Card>

      <div className="space-y-4">
        {!activeDashboard ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center py-16 text-center">
              <Sparkles className="mb-3 size-8 text-muted-foreground" />
              <p className="font-medium">Select or create a Smart Dashboard</p>
              <p className="mt-1 max-w-md text-sm text-muted-foreground">
                Configure an AI provider in Settings, then generate grounded briefings from your
                subscribed RSS feeds on-demand or on a schedule.
              </p>
            </CardContent>
          </Card>
        ) : (
          <Card>
            <CardHeader className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <CardTitle className="text-xl">{activeDashboard.title}</CardTitle>
                  <Badge variant="secondary">Last {activeDashboard.timeframe_days}d</Badge>
                  {activeDashboard.feed_ids && activeDashboard.feed_ids.length > 0 && (
                    <Badge variant="outline">{activeDashboard.feed_ids.length} scoped feed(s)</Badge>
                  )}
                </div>
                <CardDescription>{activeDashboard.prompt}</CardDescription>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {snapshots.length > 0 && (
                  <div className="flex items-center gap-1">
                    <select
                      aria-label="Snapshot archive switcher"
                      value={activeSnapId ?? ""}
                      onChange={(e) => setActiveSnapId(e.target.value)}
                      className="h-9 rounded-md border border-input bg-background px-2.5 text-xs shadow-xs outline-none focus-visible:border-ring"
                    >
                      {snapshots.map((s) => (
                        <option key={s.id} value={s.id}>
                          {new Date(s.created_at).toLocaleString()} ({s.status})
                        </option>
                      ))}
                    </select>
                    {activeSnapshot && (
                      <Button
                        size="icon"
                        variant="ghost"
                        className="size-8"
                        onClick={() => handleDeleteSnapshot(activeSnapshot.id)}
                        title="Delete snapshot"
                      >
                        <Trash2 className="size-3.5 text-muted-foreground hover:text-destructive" />
                      </Button>
                    )}
                  </div>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => openEditDialog(activeDashboard)}
                >
                  <Pencil className="size-3.5" />
                  Edit
                </Button>
                <Button
                  onClick={handleRefresh}
                  disabled={refreshStatus !== null || cooldownSeconds > 0}
                  size="sm"
                  className={cn(
                    "transition-all",
                    cooldownSeconds > 0 && refreshStatus === null && "opacity-75",
                  )}
                >
                  {refreshStatus ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <RefreshCw
                      className={cn("size-4", cooldownSeconds > 0 && "animate-spin")}
                    />
                  )}
                  {refreshStatus ??
                    (cooldownSeconds > 0 ? `Cooldown ${cooldownSeconds}s` : "Refresh Digest")}
                </Button>
                {refreshStatus !== null && activeRefreshSnapId && (
                  <Button
                    onClick={handleCancelRefresh}
                    size="sm"
                    variant="outline"
                    className="border-destructive/40 text-destructive hover:bg-destructive/10"
                  >
                    <Ban className="size-3.5" />
                    Cancel
                  </Button>
                )}
              </div>
            </CardHeader>
            <Separator />
            <CardContent className="pt-6">
              {!activeSnapshot ? (
                <p className="py-10 text-center text-sm text-muted-foreground">
                  No snapshots generated yet. Click <strong>Refresh Digest</strong> to run an
                  on-demand briefing.
                </p>
              ) : activeSnapshot.status !== "completed" || !digest ? (
                <div className="rounded-lg border bg-muted/40 p-4 text-sm">
                  <div className="flex items-center gap-2 font-medium">
                    <Badge variant={activeSnapshot.status === "failed" ? "destructive" : "outline"}>
                      {activeSnapshot.status}
                    </Badge>
                    <span>Snapshot status</span>
                  </div>
                  {digest?.error && (
                    <p className="mt-2 text-xs text-destructive">{digest.error}</p>
                  )}
                </div>
              ) : (
                <article className="space-y-6">
                  <div className="space-y-1.5">
                    <h2 className="text-2xl font-semibold tracking-tight">{digest.headline}</h2>
                    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                      {activeSnapshot.model_used && (
                        <Badge variant="outline" className="font-mono text-[11px]">
                          {activeSnapshot.model_used}
                        </Badge>
                      )}
                      {activeSnapshot.token_usage?.total_tokens !== undefined && (
                        <Badge variant="secondary" className="text-[11px]">
                          {activeSnapshot.token_usage.total_tokens.toLocaleString()} tokens
                        </Badge>
                      )}
                    </div>
                  </div>

                  {digest.key_takeaways.length > 0 && (
                    <div className="rounded-lg border bg-muted/40 p-4">
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                        Key Takeaways
                      </h3>
                      <ul className="list-disc space-y-1.5 pl-5 text-sm">
                        {digest.key_takeaways.map((item, idx) => (
                          <li key={idx}>{item}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <div className="grid gap-4 md:grid-cols-2">
                    {digest.sections.map((section, idx) => (
                      <Card key={idx} className="gap-3 py-4">
                        <CardHeader className="px-4">
                          <CardTitle className="text-base">{section.heading}</CardTitle>
                        </CardHeader>
                        <CardContent className="px-4 text-sm leading-relaxed text-muted-foreground">
                          {section.summary}
                        </CardContent>
                      </Card>
                    ))}
                  </div>

                  {digest.citations.length > 0 && (
                    <div className="space-y-2 border-t pt-4">
                      <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                        Cited Sources ({digest.citations.length})
                      </h3>
                      <div className="flex flex-wrap gap-2">
                        {digest.citations.map((c) =>
                          c.url ? (
                            <Button key={c.entry_id} variant="outline" size="sm" asChild>
                              <a href={c.url} target="_blank" rel="noopener noreferrer">
                                {c.title}
                                <ExternalLink className="size-3" />
                              </a>
                            </Button>
                          ) : (
                            <Badge key={c.entry_id} variant="secondary">
                              {c.title}
                            </Badge>
                          ),
                        )}
                      </div>
                    </div>
                  )}
                </article>
              )}
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
