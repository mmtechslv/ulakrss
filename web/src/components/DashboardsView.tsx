import {
  CalendarClock,
  ExternalLink,
  Loader2,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
} from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import { apiClient, type Dashboard, type DashboardSnapshot } from "@/api";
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
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

interface DashboardsViewProps {
  dashboards: Dashboard[];
  onReload: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function DashboardsView({ dashboards, onReload, onNotice }: DashboardsViewProps) {
  const [activeId, setActiveId] = useState<string | null>(dashboards[0]?.id ?? null);
  const [snapshots, setSnapshots] = useState<DashboardSnapshot[]>([]);
  const [activeSnapId, setActiveSnapId] = useState<string | null>(null);
  const [refreshStatus, setRefreshStatus] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  // Create form state
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [timeframeDays, setTimeframeDays] = useState("7");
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

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    try {
      const created = await apiClient.createDashboard({
        title: title.trim(),
        prompt: prompt.trim(),
        timeframe_days: Number(timeframeDays) || 7,
        auto_schedule_enabled: autoSchedule,
        schedule_cron: autoSchedule ? scheduleCron.trim() : null,
        max_archived_snapshots: autoSchedule && maxSnapshots ? Number(maxSnapshots) : null,
      });
      setTitle("");
      setPrompt("");
      setAutoSchedule(false);
      setDialogOpen(false);
      await onReload();
      setActiveId(created.id);
      onNotice(`Created dashboard "${created.title}".`);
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

  async function handleRefresh() {
    if (!activeId) return;
    setRefreshStatus("Queued snapshot...");
    try {
      const res = await apiClient.refreshDashboard(activeId);
      await apiClient.streamSSE(res.stream_url, { method: "GET" }, (event, data) => {
        if (event === "status" && typeof data === "object" && data && "status" in data) {
          setRefreshStatus(`Status: ${(data as { status: string }).status}`);
        } else if (event === "snapshot") {
          setRefreshStatus(null);
          setActiveSnapId(res.snapshot_id);
        }
      });
      const page = await apiClient.listSnapshots(activeId);
      setSnapshots(page.items);
      setActiveSnapId(res.snapshot_id);
    } catch (err) {
      setRefreshStatus(null);
      onNotice((err as Error).message);
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[300px_1fr]">
      <Card className="h-fit">
        <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-3">
          <div>
            <CardTitle className="text-base">Smart Dashboards</CardTitle>
            <CardDescription className="text-xs">On-demand &amp; scheduled AI briefings</CardDescription>
          </div>
          <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
            <DialogTrigger asChild>
              <Button size="icon" variant="outline" aria-label="New dashboard">
                <Plus className="size-4" />
              </Button>
            </DialogTrigger>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>Create Smart Dashboard</DialogTitle>
                <DialogDescription>
                  Define a topic prompt and timeframe to synthesize articles from your feeds.
                </DialogDescription>
              </DialogHeader>
              <form onSubmit={handleCreate} className="space-y-4">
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
                  <Button type="submit">Create Dashboard</Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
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
                    {d.auto_schedule_enabled && (
                      <span className="inline-flex items-center gap-1">
                        <CalendarClock className="size-3" />
                        {d.schedule_cron}
                      </span>
                    )}
                  </span>
                </button>
                <Button
                  size="icon"
                  variant="ghost"
                  className="size-7 opacity-0 transition-opacity group-hover:opacity-100"
                  onClick={() => handleDelete(d.id)}
                  aria-label={`Delete ${d.title}`}
                >
                  <Trash2 className="size-3.5 text-muted-foreground hover:text-destructive" />
                </Button>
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
                <div className="flex items-center gap-2">
                  <CardTitle className="text-xl">{activeDashboard.title}</CardTitle>
                  <Badge variant="secondary">Last {activeDashboard.timeframe_days}d</Badge>
                </div>
                <CardDescription>{activeDashboard.prompt}</CardDescription>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {snapshots.length > 0 && (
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
                )}
                <Button onClick={handleRefresh} disabled={refreshStatus !== null} size="sm">
                  {refreshStatus ? (
                    <Loader2 className="size-4 animate-spin" />
                  ) : (
                    <RefreshCw className="size-4" />
                  )}
                  {refreshStatus ?? "Refresh Digest"}
                </Button>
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
                  <div className="space-y-1">
                    <h2 className="text-2xl font-semibold tracking-tight">{digest.headline}</h2>
                    {activeSnapshot.model_used && (
                      <p className="text-xs text-muted-foreground">
                        Generated with <code className="font-mono">{activeSnapshot.model_used}</code>
                      </p>
                    )}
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
