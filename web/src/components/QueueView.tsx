import {
  AlertCircle,
  Ban,
  CheckCircle2,
  Clock,
  FileText,
  ListChecks,
  Loader2,
  RefreshCw,
  Sparkles,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { apiClient, type QueueItem, type QueueItemStatus } from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";

interface QueueViewProps {
  onQueueCountChange: (activeCount: number) => void;
  onNotice: (msg: string) => void;
}

type FilterMode = "all" | "active" | "completed" | "stopped";

function statusBadge(status: QueueItemStatus) {
  switch (status) {
    case "generating":
      return (
        <Badge className="gap-1 bg-blue-600 text-white hover:bg-blue-600">
          <Loader2 className="size-3 animate-spin" />
          Generating
        </Badge>
      );
    case "pending":
      return (
        <Badge variant="secondary" className="gap-1">
          <Clock className="size-3" />
          Pending
        </Badge>
      );
    case "completed":
      return (
        <Badge variant="outline" className="gap-1 border-emerald-500/40 text-emerald-600 dark:text-emerald-400">
          <CheckCircle2 className="size-3" />
          Completed
        </Badge>
      );
    case "cancelled":
      return (
        <Badge variant="outline" className="gap-1 border-amber-500/40 text-amber-600 dark:text-amber-400">
          <Ban className="size-3" />
          Cancelled
        </Badge>
      );
    case "failed":
      return (
        <Badge variant="destructive" className="gap-1">
          <XCircle className="size-3" />
          Failed
        </Badge>
      );
  }
}

export function QueueView({ onQueueCountChange, onNotice }: QueueViewProps) {
  const [items, setItems] = useState<QueueItem[]>([]);
  const [activeCount, setActiveCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [cancellingKey, setCancellingKey] = useState<string | null>(null);
  const [filter, setFilter] = useState<FilterMode>("all");

  const loadQueue = useCallback(
    async (silent = false) => {
      if (!silent) setRefreshing(true);
      try {
        const res = await apiClient.listQueue("all", 50);
        setItems(res.items);
        setActiveCount(res.active_count);
        onQueueCountChange(res.active_count);
      } catch (err) {
        if (!silent) onNotice((err as Error).message);
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [onNotice, onQueueCountChange],
  );

  useEffect(() => {
    void loadQueue(true);
  }, [loadQueue]);

  useEffect(() => {
    const intervalMs = activeCount > 0 ? 3000 : 10000;
    const id = window.setInterval(() => {
      void loadQueue(true);
    }, intervalMs);
    return () => window.clearInterval(id);
  }, [activeCount, loadQueue]);

  async function handleCancel(item: QueueItem) {
    const key = `${item.kind}:${item.id}`;
    setCancellingKey(key);
    try {
      await apiClient.cancelQueueItem(item.kind, item.id);
      onNotice(`Cancelled "${item.title}".`);
      await loadQueue(true);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setCancellingKey(null);
    }
  }

  const completedCount = items.filter((i) => i.status === "completed").length;
  const stoppedCount = items.filter((i) => i.status === "cancelled" || i.status === "failed").length;

  const visibleItems = items.filter((item) => {
    if (filter === "active") return item.status === "pending" || item.status === "generating";
    if (filter === "completed") return item.status === "completed";
    if (filter === "stopped") return item.status === "cancelled" || item.status === "failed";
    return true;
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="flex items-center gap-2 text-xl font-semibold tracking-tight">
            <ListChecks className="size-5" />
            Action Queue
          </h1>
          <p className="text-sm text-muted-foreground">
            Monitor queued and running AI digests or PDF archives and cancel items mid-run.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => void loadQueue(false)} disabled={refreshing}>
          <RefreshCw className={`size-4 ${refreshing ? "animate-spin" : ""}`} />
          Refresh
        </Button>
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Active / Queued</CardDescription>
            <CardTitle className="text-2xl">{activeCount}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Completed</CardDescription>
            <CardTitle className="text-2xl">{completedCount}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>Cancelled / Failed</CardDescription>
            <CardTitle className="text-2xl">{stoppedCount}</CardTitle>
          </CardHeader>
        </Card>
      </div>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="text-base">Recent Background Actions</CardTitle>
            <CardDescription className="text-xs">
              Auto-refreshes every {activeCount > 0 ? "3s while jobs are active" : "10s"}.
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {(
              [
                { id: "all", label: `All (${items.length})` },
                { id: "active", label: `Active (${activeCount})` },
                { id: "completed", label: `Completed (${completedCount})` },
                { id: "stopped", label: `Cancelled / Failed (${stoppedCount})` },
              ] as const
            ).map((tab) => (
              <Button
                key={tab.id}
                size="sm"
                variant={filter === tab.id ? "default" : "outline"}
                onClick={() => setFilter(tab.id)}
              >
                {tab.label}
              </Button>
            ))}
          </div>
        </CardHeader>
        <Separator />
        <CardContent className="pt-4">
          {loading ? (
            <div className="flex items-center justify-center py-10 text-sm text-muted-foreground">
              <Loader2 className="mr-2 size-4 animate-spin" />
              Loading action queue...
            </div>
          ) : visibleItems.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No matching actions in the queue.
            </p>
          ) : (
            <div className="space-y-2.5">
              {visibleItems.map((item) => {
                const key = `${item.kind}:${item.id}`;
                const isCancelling = cancellingKey === key;
                return (
                  <div
                    key={key}
                    className="flex flex-col justify-between gap-3 rounded-lg border p-3 sm:flex-row sm:items-center"
                  >
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        {item.kind === "dashboard_digest" ? (
                          <Badge variant="outline" className="gap-1 text-[11px]">
                            <Sparkles className="size-3" />
                            Digest
                          </Badge>
                        ) : (
                          <Badge variant="outline" className="gap-1 text-[11px]">
                            <FileText className="size-3" />
                            PDF Archive
                          </Badge>
                        )}
                        {statusBadge(item.status)}
                        <span className="truncate text-sm font-medium">{item.title}</span>
                      </div>
                      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        {item.subtitle && <span>{item.subtitle}</span>}
                        {item.model_used && <span>· {item.model_used}</span>}
                        <span>· {new Date(item.created_at).toLocaleString()}</span>
                      </div>
                      {item.error && (
                        <p className="flex items-center gap-1 text-xs text-destructive">
                          <AlertCircle className="size-3.5 shrink-0" />
                          {item.error}
                        </p>
                      )}
                    </div>
                    {item.cancellable && (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={isCancelling}
                        onClick={() => void handleCancel(item)}
                        className="shrink-0 border-destructive/40 text-destructive hover:bg-destructive/10"
                      >
                        {isCancelling ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <Ban className="size-3.5" />
                        )}
                        Cancel
                      </Button>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
