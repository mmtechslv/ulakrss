import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  RefreshCw,
  RotateCcw,
  Shield,
  ShieldCheck,
  ShieldOff,
  Users,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  type AdminDiagnostics,
  type AdminUser,
  type AdminUserList,
  apiClient,
  type FeedHealthItem,
  type JobQueueSummary,
  type User,
} from "@/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

interface AdminViewProps {
  currentUser: User;
  onNotice: (msg: string) => void;
}

function QueueBadges({ label, queue }: { label: string; queue: JobQueueSummary }) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardDescription className="text-xs font-medium">{label}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-1.5">
        <Badge variant="outline">Pending: {queue.pending}</Badge>
        <Badge variant="secondary">Generating: {queue.generating}</Badge>
        <Badge variant="outline">Completed: {queue.completed}</Badge>
        <Badge variant={queue.failed > 0 ? "destructive" : "outline"}>
          Failed: {queue.failed}
        </Badge>
      </CardContent>
    </Card>
  );
}

export function AdminView({ currentUser, onNotice }: AdminViewProps) {
  const [data, setData] = useState<AdminUserList | null>(null);
  const [diagnostics, setDiagnostics] = useState<AdminDiagnostics | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [busyFeedId, setBusyFeedId] = useState<string | null>(null);

  const isMainAdmin = currentUser.role === "main_admin";

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [usersRes, diagRes] = await Promise.all([
        apiClient.listAdminUsers(),
        apiClient.getAdminDiagnostics(),
      ]);
      setData(usersRes);
      setDiagnostics(diagRes);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, [onNotice]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleDelegate(target: AdminUser) {
    setBusyUserId(target.id);
    try {
      await apiClient.delegateAdmin(target.id);
      await loadAll();
      onNotice(`Delegated admin role to ${target.display_name ?? target.email ?? target.id}.`);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyUserId(null);
    }
  }

  async function handleRevoke(target: AdminUser) {
    setBusyUserId(target.id);
    try {
      await apiClient.revokeDelegatedAdmin(target.id);
      await loadAll();
      onNotice(
        `Revoked delegated admin role from ${target.display_name ?? target.email ?? target.id}.`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyUserId(null);
    }
  }

  async function handleResetBackoff(feed: FeedHealthItem) {
    setBusyFeedId(feed.id);
    try {
      await apiClient.resetFeedBackoff(feed.id);
      await loadAll();
      onNotice(`Reset backoff and queued immediate poll for ${feed.title ?? feed.url}.`);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyFeedId(null);
    }
  }

  const delegatedCount = data?.delegated_admin_id ? 1 : 0;
  const maxDelegated = data?.max_delegated_admins ?? 1;

  return (
    <div className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold tracking-tight">Administration</h1>
          <p className="text-xs text-muted-foreground">
            Manage OIDC role delegation, monitor feed health, and inspect worker job queues.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {diagnostics && (
            <Badge variant="outline" className="gap-1">
              <Database className="size-3" />
              {diagnostics.database_dialect}
            </Badge>
          )}
          <Button size="sm" variant="outline" onClick={loadAll} disabled={loading}>
            <RefreshCw className="size-3.5" />
            Refresh
          </Button>
        </div>
      </div>

      <Tabs defaultValue="diagnostics" className="space-y-4">
        <TabsList>
          <TabsTrigger value="diagnostics" className="gap-1.5">
            <Activity className="size-3.5" />
            Feed Health &amp; Diagnostics
            {diagnostics && diagnostics.failing_feeds_count > 0 && (
              <Badge variant="destructive" className="ml-1 px-1.5 text-[10px]">
                {diagnostics.failing_feeds_count}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger value="users" className="gap-1.5">
            <Users className="size-3.5" />
            Users &amp; Delegation
            <Badge variant="secondary" className="ml-1 px-1.5 text-[10px]">
              {delegatedCount}/{maxDelegated}
            </Badge>
          </TabsTrigger>
        </TabsList>

        <TabsContent value="diagnostics" className="space-y-4">
          {diagnostics ? (
            <>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Card>
                  <CardHeader className="pb-1">
                    <CardDescription className="text-xs">Total Users</CardDescription>
                    <CardTitle className="text-2xl">{diagnostics.total_users}</CardTitle>
                  </CardHeader>
                </Card>
                <Card>
                  <CardHeader className="pb-1">
                    <CardDescription className="text-xs">Shared Feeds</CardDescription>
                    <CardTitle className="text-2xl">{diagnostics.total_feeds}</CardTitle>
                  </CardHeader>
                  <CardContent className="pt-0 text-xs text-muted-foreground">
                    {diagnostics.due_feeds_count} due for poll
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-1">
                    <CardDescription className="text-xs">Failing Feeds</CardDescription>
                    <CardTitle className="text-2xl">{diagnostics.failing_feeds_count}</CardTitle>
                  </CardHeader>
                  <CardContent className="pt-0 text-xs text-muted-foreground">
                    In exponential backoff
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-1">
                    <CardDescription className="text-xs">Ingested Entries</CardDescription>
                    <CardTitle className="text-2xl">{diagnostics.total_entries}</CardTitle>
                  </CardHeader>
                </Card>
              </div>

              <div className="grid gap-3 md:grid-cols-2">
                <QueueBadges label="AI Dashboard Snapshot Queue" queue={diagnostics.snapshots} />
                <QueueBadges label="WeasyPrint PDF Archive Queue" queue={diagnostics.archives} />
              </div>

              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Shared Feed Health</CardTitle>
                  <CardDescription>
                    Feeds are sorted with failing and due feeds first. Resetting backoff clears
                    failure counts and schedules the feed for the next worker poll cycle.
                  </CardDescription>
                </CardHeader>
                <Separator />
                <CardContent className="divide-y pt-2">
                  {diagnostics.feeds.length === 0 ? (
                    <p className="py-8 text-center text-sm text-muted-foreground">
                      No feeds have been subscribed yet.
                    </p>
                  ) : (
                    diagnostics.feeds.map((feed) => (
                      <div
                        key={feed.id}
                        className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="truncate text-sm font-medium">
                              {feed.title || feed.url}
                            </span>
                            {feed.failure_count > 0 ? (
                              <Badge variant="destructive" className="gap-1">
                                <AlertTriangle className="size-3" />
                                {feed.failure_count} failure{feed.failure_count === 1 ? "" : "s"}
                              </Badge>
                            ) : (
                              <Badge variant="secondary" className="gap-1">
                                <CheckCircle2 className="size-3" />
                                Healthy
                              </Badge>
                            )}
                            {feed.is_due && <Badge variant="outline">Due</Badge>}
                          </div>
                          <p className="truncate font-mono text-[11px] text-muted-foreground">
                            {feed.url}
                          </p>
                          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                            <span>
                              {feed.subscriber_count} subscriber
                              {feed.subscriber_count === 1 ? "" : "s"}
                            </span>
                            <span>{feed.entry_count} entries</span>
                            <span className="inline-flex items-center gap-1">
                              <Clock className="size-3" />
                              {feed.last_fetched_at
                                ? `Last fetch ${new Date(feed.last_fetched_at).toLocaleString()}`
                                : "Never fetched"}
                            </span>
                            <span>
                              Next poll {new Date(feed.next_fetch_at).toLocaleString()}
                            </span>
                          </div>
                        </div>

                        <div className="flex shrink-0 items-center">
                          <Button
                            size="sm"
                            variant={feed.failure_count > 0 ? "secondary" : "outline"}
                            disabled={busyFeedId === feed.id}
                            onClick={() => handleResetBackoff(feed)}
                          >
                            <RotateCcw className="size-3.5" />
                            {feed.failure_count > 0 ? "Reset Backoff" : "Queue Now"}
                          </Button>
                        </div>
                      </div>
                    ))
                  )}
                </CardContent>
              </Card>
            </>
          ) : (
            <Card>
              <CardContent className="py-10 text-center text-sm text-muted-foreground">
                {loading ? "Loading diagnostics..." : "Diagnostics unavailable."}
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="users">
          <Card>
            <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <Users className="size-4 text-muted-foreground" />
                  <CardTitle className="text-base">Admin &amp; Role Delegation</CardTitle>
                </div>
                <CardDescription>
                  View signed-in OIDC users. Only the main admin may delegate the single admin role
                  to an OIDC user after their first login.
                </CardDescription>
              </div>
              <Badge variant="secondary">
                {delegatedCount} / {maxDelegated} Delegated Admin
              </Badge>
            </CardHeader>
            <Separator />
            <CardContent className="divide-y pt-2">
              {loading && !data ? (
                <p className="py-10 text-center text-sm text-muted-foreground">Loading users...</p>
              ) : !data || data.users.length === 0 ? (
                <p className="py-10 text-center text-sm text-muted-foreground">No users found.</p>
              ) : (
                data.users.map((u) => {
                  const isMain = u.role === "main_admin";
                  const isDelegated = u.role === "admin";
                  const slotFull = Boolean(
                    data.delegated_admin_id && data.delegated_admin_id !== u.id,
                  );
                  const canAssign =
                    isMainAdmin && !isMain && !isDelegated && u.has_logged_in && !slotFull;

                  return (
                    <div
                      key={u.id}
                      className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">
                            {u.display_name ?? u.email ?? u.id}
                          </span>
                          {isMain ? (
                            <Badge variant="default">
                              <ShieldCheck className="size-3" /> Main Admin
                            </Badge>
                          ) : isDelegated ? (
                            <Badge variant="secondary">
                              <Shield className="size-3" /> Delegated Admin
                            </Badge>
                          ) : (
                            <Badge variant="outline">User</Badge>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
                          {u.email && <span>{u.email}</span>}
                          <span className="truncate font-mono text-[11px]">{u.oidc_issuer}</span>
                          <span className="inline-flex items-center gap-1">
                            <Clock className="size-3" />
                            {u.last_login_at
                              ? `Last login ${new Date(u.last_login_at).toLocaleString()}`
                              : "Never logged in"}
                          </span>
                        </div>
                      </div>

                      {isMainAdmin && !isMain && (
                        <div className="flex shrink-0 items-center gap-2">
                          {isDelegated ? (
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={busyUserId === u.id}
                              onClick={() => handleRevoke(u)}
                            >
                              <ShieldOff className="size-3.5" />
                              Revoke Admin
                            </Button>
                          ) : (
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={!canAssign || busyUserId === u.id}
                              onClick={() => handleDelegate(u)}
                              title={
                                !u.has_logged_in
                                  ? "User must log in via OIDC first"
                                  : slotFull
                                    ? "Revoke existing delegated admin first (max 1)"
                                    : "Delegate admin role to this OIDC user"
                              }
                            >
                              <Shield className="size-3.5" />
                              {!u.has_logged_in
                                ? "Awaiting First Login"
                                : slotFull
                                  ? "Admin Slot Full"
                                  : "Make Admin"}
                            </Button>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
