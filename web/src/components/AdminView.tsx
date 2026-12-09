import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cpu,
  Database,
  Layers,
  Loader2,
  PlugZap,
  Plus,
  RefreshCw,
  RotateCcw,
  Shield,
  ShieldCheck,
  ShieldOff,
  Star,
  Tags,
  Trash2,
  Users,
} from "lucide-react";
import { type FormEvent, useCallback, useEffect, useState } from "react";

import {
  type AdminDiagnostics,
  type AdminUser,
  type AdminUserList,
  type AIConfigTestResult,
  type AIGroup,
  apiClient,
  type FeedHealthItem,
  type GlobalAIConfig,
  type JobQueueSummary,
  type SystemAISettings,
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

interface AdminViewProps {
  currentUser: User;
  onUserRefresh?: () => Promise<void>;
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

export function AdminView({ currentUser, onUserRefresh, onNotice }: AdminViewProps) {
  const [data, setData] = useState<AdminUserList | null>(null);
  const [diagnostics, setDiagnostics] = useState<AdminDiagnostics | null>(null);
  const [globalConfigs, setGlobalConfigs] = useState<GlobalAIConfig[]>([]);
  const [sysSettings, setSysSettings] = useState<SystemAISettings | null>(null);
  const [aiGroups, setAiGroups] = useState<AIGroup[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [busyFeedId, setBusyFeedId] = useState<string | null>(null);

  // Global AI Provider creation form
  const [gaName, setGaName] = useState("");
  const [gaProvider, setGaProvider] = useState("openai");
  const [gaModel, setGaModel] = useState("");
  const [gaBaseUrl, setGaBaseUrl] = useState("");
  const [gaApiKey, setGaApiKey] = useState("");
  const [gaIsDefault, setGaIsDefault] = useState(true);
  const [savingGlobalAi, setSavingGlobalAi] = useState(false);
  const [testingGlobalId, setTestingGlobalId] = useState<string | null>(null);
  const [globalTestResults, setGlobalTestResults] = useState<Record<string, AIConfigTestResult>>(
    {},
  );

  // Global AI & Tagging Policy form
  const [polDefaultCfgId, setPolDefaultCfgId] = useState("");
  const [polTagMethod, setPolTagMethod] = useState<"yake" | "ai">("yake");
  const [polTagCfgId, setPolTagCfgId] = useState("");
  const [polTagModelOverride, setPolTagModelOverride] = useState("");
  const [polMaxTags, setPolMaxTags] = useState("5");
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [retaggingGlobal, setRetaggingGlobal] = useState(false);

  // Dedicated AI Group creation form
  const [grpName, setGrpName] = useState("");
  const [grpDesc, setGrpDesc] = useState("");
  const [grpAiCfgId, setGrpAiCfgId] = useState("");
  const [grpTagMethod, setGrpTagMethod] = useState<"inherit" | "yake" | "ai">("inherit");
  const [grpTagCfgId, setGrpTagCfgId] = useState("");
  const [grpTagModelOverride, setGrpTagModelOverride] = useState("");
  const [savingGroup, setSavingGroup] = useState(false);

  const isMainAdmin = currentUser.role === "main_admin";

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [usersRes, diagRes, gConfigs, sSettings, groupsRes] = await Promise.all([
        apiClient.listAdminUsers(),
        apiClient.getAdminDiagnostics(),
        apiClient.listGlobalAIConfigs(),
        apiClient.getAdminAISettings(),
        apiClient.listAIGroups(),
      ]);
      setData(usersRes);
      setDiagnostics(diagRes);
      setGlobalConfigs(gConfigs);
      setSysSettings(sSettings);
      setAiGroups(groupsRes);

      setPolDefaultCfgId(sSettings.default_global_ai_config_id ?? "");
      setPolTagMethod(sSettings.tagging_method);
      setPolTagCfgId(sSettings.tagging_ai_config_id ?? "");
      setPolTagModelOverride(sSettings.tagging_model_override ?? "");
      setPolMaxTags(String(sSettings.tagging_max_tags));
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

  async function handleToggleUserManaged(target: AdminUser, managed: boolean) {
    setBusyUserId(target.id);
    try {
      await apiClient.updateUserAIManagement(target.id, { ai_managed_by_admin: managed });
      await loadAll();
      await onUserRefresh?.();
      onNotice(
        `${managed ? "Enabled" : "Disabled"} admin-managed AI for ${target.display_name ?? target.email ?? target.id}.`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyUserId(null);
    }
  }

  async function handleChangeUserGroup(target: AdminUser, groupId: string) {
    setBusyUserId(target.id);
    try {
      await apiClient.updateUserAIManagement(target.id, { ai_group_id: groupId || null });
      await loadAll();
      await onUserRefresh?.();
      onNotice(
        groupId
          ? `Assigned ${target.display_name ?? target.email ?? target.id} to AI group.`
          : `Removed AI group from ${target.display_name ?? target.email ?? target.id}.`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyUserId(null);
    }
  }

  async function handleCreateGlobalAI(e: FormEvent) {
    e.preventDefault();
    setSavingGlobalAi(true);
    try {
      await apiClient.createGlobalAIConfig({
        name: gaName.trim(),
        provider: gaProvider.trim(),
        model_name: gaModel.trim(),
        base_url: gaBaseUrl.trim() || null,
        api_key: gaApiKey.trim() || null,
        is_default: gaIsDefault,
      });
      setGaName("");
      setGaModel("");
      setGaBaseUrl("");
      setGaApiKey("");
      await loadAll();
      await onUserRefresh?.();
      onNotice("Added global AI provider.");
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setSavingGlobalAi(false);
    }
  }

  async function handleSetDefaultGlobalAI(cfg: GlobalAIConfig) {
    try {
      await apiClient.updateGlobalAIConfig(cfg.id, { is_default: true });
      await loadAll();
      await onUserRefresh?.();
      onNotice(`Set ${cfg.name} as default global AI provider.`);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleTestGlobalAI(cfg: GlobalAIConfig) {
    setTestingGlobalId(cfg.id);
    try {
      const res = await apiClient.testGlobalAIConfig(cfg.id);
      setGlobalTestResults((prev) => ({ ...prev, [cfg.id]: res }));
      onNotice(
        res.ok
          ? `Global AI OK: ${res.model} (${res.latency_ms}ms)`
          : `Global AI test failed: ${res.error}`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setTestingGlobalId(null);
    }
  }

  async function handleDeleteGlobalAI(cfg: GlobalAIConfig) {
    try {
      await apiClient.deleteGlobalAIConfig(cfg.id);
      await loadAll();
      await onUserRefresh?.();
      onNotice(`Deleted global AI provider ${cfg.name}.`);
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleSaveAdminAISettings(e: FormEvent) {
    e.preventDefault();
    setSavingPolicy(true);
    try {
      const parsedMax = Math.min(10, Math.max(1, Number.parseInt(polMaxTags, 10) || 5));
      await apiClient.updateAdminAISettings({
        default_global_ai_config_id: polDefaultCfgId || null,
        tagging_method: polTagMethod,
        tagging_ai_config_id: polTagMethod === "ai" ? polTagCfgId || null : null,
        tagging_model_override: polTagMethod === "ai" ? polTagModelOverride.trim() || null : null,
        tagging_max_tags: parsedMax,
      });
      await loadAll();
      await onUserRefresh?.();
      onNotice("Saved global AI & auto-tagging policy.");
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setSavingPolicy(false);
    }
  }

  async function handleGlobalRetag(onlyUntagged: boolean) {
    setRetaggingGlobal(true);
    try {
      const res = await apiClient.retagGlobalEntries({ limit: 50, only_untagged: onlyUntagged });
      onNotice(`Globally tagged ${res.tagged_count} article(s).`);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setRetaggingGlobal(false);
    }
  }

  async function handleCreateGroup(e: FormEvent) {
    e.preventDefault();
    setSavingGroup(true);
    try {
      await apiClient.createAIGroup({
        name: grpName.trim(),
        description: grpDesc.trim() || null,
        ai_config_id: grpAiCfgId || null,
        tagging_method: grpTagMethod,
        tagging_ai_config_id: grpTagMethod === "ai" ? grpTagCfgId || null : null,
        tagging_model_override: grpTagMethod === "ai" ? grpTagModelOverride.trim() || null : null,
      });
      setGrpName("");
      setGrpDesc("");
      setGrpAiCfgId("");
      setGrpTagMethod("inherit");
      setGrpTagCfgId("");
      setGrpTagModelOverride("");
      await loadAll();
      onNotice("Created managed AI group.");
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setSavingGroup(false);
    }
  }

  async function handleDeleteGroup(group: AIGroup) {
    try {
      await apiClient.deleteAIGroup(group.id);
      await loadAll();
      await onUserRefresh?.();
      onNotice(`Deleted AI group ${group.name}.`);
    } catch (err) {
      onNotice((err as Error).message);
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
          <TabsTrigger value="ai" className="gap-1.5">
            <Cpu className="size-3.5" />
            Global AI &amp; Tagging
            {globalConfigs.length > 0 && (
              <Badge variant="secondary" className="ml-1 px-1.5 text-[10px]">
                {globalConfigs.length}
              </Badge>
            )}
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
                          {u.ai_managed_by_admin && (
                            <Badge variant="secondary">Managed AI</Badge>
                          )}
                          {u.ai_group_name && (
                            <Badge variant="outline">{u.ai_group_name}</Badge>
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

                      <div className="flex flex-wrap shrink-0 items-center gap-3">
                        <label className="flex items-center gap-1.5 text-xs text-muted-foreground cursor-pointer">
                          <Switch
                            checked={u.ai_managed_by_admin}
                            disabled={busyUserId === u.id}
                            onCheckedChange={(checked) => handleToggleUserManaged(u, checked)}
                          />
                          Managed AI
                        </label>
                        <select
                          aria-label={`AI group for ${u.display_name ?? u.email ?? u.id}`}
                          value={u.ai_group_id ?? ""}
                          disabled={busyUserId === u.id}
                          onChange={(e) => handleChangeUserGroup(u, e.target.value)}
                          className="h-8 rounded-md border border-input bg-background px-2 text-xs shadow-xs"
                        >
                          <option value="">No Group (Global Default)</option>
                          {aiGroups.map((g) => (
                            <option key={g.id} value={g.id}>
                              Group: {g.name}
                            </option>
                          ))}
                        </select>

                        {isMainAdmin && !isMain && (
                          isDelegated ? (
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
                          )
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="ai" className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader>
                <div className="flex items-center gap-2">
                  <Cpu className="size-4 text-muted-foreground" />
                  <CardTitle className="text-base">Global AI Providers</CardTitle>
                </div>
                <CardDescription className="text-xs">
                  Shared LLM providers managed by admins for managed user groups and system-wide
                  mini-model tagging.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form onSubmit={handleCreateGlobalAI} className="space-y-3">
                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1.5">
                      <Label htmlFor="ga-name">Label</Label>
                      <Input
                        id="ga-name"
                        value={gaName}
                        onChange={(e) => setGaName(e.target.value)}
                        placeholder="Team OpenAI"
                        required
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="ga-provider">Provider</Label>
                      <Input
                        id="ga-provider"
                        value={gaProvider}
                        onChange={(e) => setGaProvider(e.target.value)}
                        placeholder="openai"
                        required
                      />
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1.5">
                      <Label htmlFor="ga-model">Model Name</Label>
                      <Input
                        id="ga-model"
                        value={gaModel}
                        onChange={(e) => setGaModel(e.target.value)}
                        placeholder="gpt-4o-mini"
                        required
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="ga-base">Base URL (optional)</Label>
                      <Input
                        id="ga-base"
                        type="url"
                        value={gaBaseUrl}
                        onChange={(e) => setGaBaseUrl(e.target.value)}
                        placeholder="https://api.openai.com/v1"
                      />
                    </div>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="ga-key">API Key (encrypted at rest)</Label>
                    <Input
                      id="ga-key"
                      type="password"
                      value={gaApiKey}
                      onChange={(e) => setGaApiKey(e.target.value)}
                      placeholder="sk-..."
                    />
                  </div>
                  <div className="flex items-center justify-between">
                    <label className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer">
                      <Switch checked={gaIsDefault} onCheckedChange={setGaIsDefault} />
                      Set as default global provider
                    </label>
                    <Button type="submit" size="sm" disabled={savingGlobalAi}>
                      {savingGlobalAi ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        <Plus className="size-3.5" />
                      )}
                      Add Global Provider
                    </Button>
                  </div>
                </form>

                <Separator />

                <div className="space-y-2">
                  {globalConfigs.length === 0 ? (
                    <p className="text-xs text-muted-foreground">
                      No global AI providers configured yet.
                    </p>
                  ) : (
                    globalConfigs.map((cfg) => {
                      const testRes = globalTestResults[cfg.id];
                      return (
                        <div
                          key={cfg.id}
                          className="flex flex-col gap-2 rounded-md border bg-muted/20 p-2.5 sm:flex-row sm:items-center sm:justify-between"
                        >
                          <div className="min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <span className="text-sm font-medium">{cfg.name}</span>
                              {cfg.is_default && (
                                <Badge variant="default" className="gap-1 text-[10px]">
                                  <Star className="size-2.5" /> Default
                                </Badge>
                              )}
                              {cfg.has_api_key && (
                                <Badge variant="outline" className="text-[10px]">
                                  key saved
                                </Badge>
                              )}
                            </div>
                            <p className="truncate font-mono text-[11px] text-muted-foreground">
                              {cfg.provider} / {cfg.model_name}
                              {cfg.base_url ? ` @ ${cfg.base_url}` : ""}
                            </p>
                            {testRes && (
                              <p
                                className={
                                  testRes.ok
                                    ? "text-xs text-emerald-600 dark:text-emerald-400"
                                    : "text-xs text-destructive"
                                }
                              >
                                {testRes.ok
                                  ? `Connected (${testRes.latency_ms}ms)`
                                  : testRes.error}
                              </p>
                            )}
                          </div>
                          <div className="flex shrink-0 items-center gap-1">
                            {!cfg.is_default && (
                              <Button
                                size="sm"
                                variant="ghost"
                                onClick={() => handleSetDefaultGlobalAI(cfg)}
                              >
                                Set Default
                              </Button>
                            )}
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={testingGlobalId === cfg.id}
                              onClick={() => handleTestGlobalAI(cfg)}
                            >
                              {testingGlobalId === cfg.id ? (
                                <Loader2 className="size-3.5 animate-spin" />
                              ) : (
                                <PlugZap className="size-3.5" />
                              )}
                              Test
                            </Button>
                            <Button
                              size="icon"
                              variant="ghost"
                              onClick={() => handleDeleteGlobalAI(cfg)}
                              aria-label="Delete global AI provider"
                            >
                              <Trash2 className="size-4 text-muted-foreground hover:text-destructive" />
                            </Button>
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Tags className="size-4 text-muted-foreground" />
                    <CardTitle className="text-base">Global Auto-Tagging Policy</CardTitle>
                  </div>
                  {sysSettings && (
                    <Badge variant="outline">
                      Method: {sysSettings.tagging_method.toUpperCase()}
                    </Badge>
                  )}
                </div>
                <CardDescription className="text-xs">
                  Configure system-wide tag extraction (YAKE by default or a small/mini LLM) and the
                  fallback global provider for managed users.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4">
                <form onSubmit={handleSaveAdminAISettings} className="space-y-3">
                  <div className="space-y-1.5">
                    <Label htmlFor="pol-default-cfg">Default Managed User Provider</Label>
                    <select
                      id="pol-default-cfg"
                      value={polDefaultCfgId}
                      onChange={(e) => setPolDefaultCfgId(e.target.value)}
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                    >
                      <option value="">None (use provider marked Default)</option>
                      {globalConfigs.map((cfg) => (
                        <option key={cfg.id} value={cfg.id}>
                          {cfg.name} ({cfg.provider} / {cfg.model_name})
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="grid grid-cols-2 gap-3">
                    <div className="space-y-1.5">
                      <Label htmlFor="pol-tag-method">Global Tagging Method</Label>
                      <select
                        id="pol-tag-method"
                        value={polTagMethod}
                        onChange={(e) => setPolTagMethod(e.target.value as "yake" | "ai")}
                        className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                      >
                        <option value="yake">YAKE (Local Keyword Extractor)</option>
                        <option value="ai">AI Small / Mini Model</option>
                      </select>
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="pol-max-tags">Max Tags (1-10)</Label>
                      <Input
                        id="pol-max-tags"
                        type="number"
                        min={1}
                        max={10}
                        value={polMaxTags}
                        onChange={(e) => setPolMaxTags(e.target.value)}
                      />
                    </div>
                  </div>

                  {polTagMethod === "ai" && (
                    <div className="space-y-3 rounded-md border bg-muted/20 p-3">
                      <div className="space-y-1.5">
                        <Label htmlFor="pol-tag-cfg">Global Tagging AI Provider</Label>
                        <select
                          id="pol-tag-cfg"
                          value={polTagCfgId}
                          onChange={(e) => setPolTagCfgId(e.target.value)}
                          className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                        >
                          <option value="">Use Default Global Provider</option>
                          {globalConfigs.map((cfg) => (
                            <option key={cfg.id} value={cfg.id}>
                              {cfg.name} ({cfg.provider} / {cfg.model_name})
                            </option>
                          ))}
                        </select>
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="pol-tag-override">
                          Small / Mini Model Override{" "}
                          <span className="text-muted-foreground">(optional)</span>
                        </Label>
                        <Input
                          id="pol-tag-override"
                          value={polTagModelOverride}
                          onChange={(e) => setPolTagModelOverride(e.target.value)}
                          placeholder="e.g. gpt-4o-mini, llama3.2:3b"
                        />
                      </div>
                    </div>
                  )}

                  <div className="flex flex-wrap gap-2 pt-1">
                    <Button type="submit" size="sm" disabled={savingPolicy}>
                      {savingPolicy && <Loader2 className="size-3.5 animate-spin" />}
                      Save Policy
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={retaggingGlobal}
                      onClick={() => handleGlobalRetag(true)}
                    >
                      {retaggingGlobal && <Loader2 className="size-3.5 animate-spin" />}
                      Retag Untagged (50)
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={retaggingGlobal}
                      onClick={() => handleGlobalRetag(false)}
                    >
                      Retag Recent (50)
                    </Button>
                  </div>
                </form>
              </CardContent>
            </Card>
          </div>

          <Card>
            <CardHeader>
              <div className="flex items-center gap-2">
                <Layers className="size-4 text-muted-foreground" />
                <CardTitle className="text-base">Dedicated Managed AI Groups</CardTitle>
              </div>
              <CardDescription className="text-xs">
                Assign users to a dedicated group in Users &amp; Delegation to lock personal BYOK
                settings and route them to a specific admin-managed AI provider and tagging mode.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <form onSubmit={handleCreateGroup} className="space-y-3 rounded-md border p-3">
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <div className="space-y-1.5">
                    <Label htmlFor="grp-name">Group Name</Label>
                    <Input
                      id="grp-name"
                      value={grpName}
                      onChange={(e) => setGrpName(e.target.value)}
                      placeholder="editorial-team"
                      required
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="grp-ai">Assigned AI Provider</Label>
                    <select
                      id="grp-ai"
                      value={grpAiCfgId}
                      onChange={(e) => setGrpAiCfgId(e.target.value)}
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                    >
                      <option value="">Use Default Global Provider</option>
                      {globalConfigs.map((cfg) => (
                        <option key={cfg.id} value={cfg.id}>
                          {cfg.name} ({cfg.provider} / {cfg.model_name})
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="grp-tag-method">Group Tagging Mode</Label>
                    <select
                      id="grp-tag-method"
                      value={grpTagMethod}
                      onChange={(e) =>
                        setGrpTagMethod(e.target.value as "inherit" | "yake" | "ai")
                      }
                      className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                    >
                      <option value="inherit">Inherit Global Policy</option>
                      <option value="yake">YAKE Only</option>
                      <option value="ai">AI Small / Mini Model</option>
                    </select>
                  </div>
                </div>

                {grpTagMethod === "ai" && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <Label htmlFor="grp-tag-ai">Group Tagging Provider (optional)</Label>
                      <select
                        id="grp-tag-ai"
                        value={grpTagCfgId}
                        onChange={(e) => setGrpTagCfgId(e.target.value)}
                        className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs"
                      >
                        <option value="">Use Group/Global Provider</option>
                        {globalConfigs.map((cfg) => (
                          <option key={cfg.id} value={cfg.id}>
                            {cfg.name} ({cfg.provider} / {cfg.model_name})
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="grp-tag-override">Mini Model Override (optional)</Label>
                      <Input
                        id="grp-tag-override"
                        value={grpTagModelOverride}
                        onChange={(e) => setGrpTagModelOverride(e.target.value)}
                        placeholder="e.g. gpt-4o-mini"
                      />
                    </div>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-3">
                  <Input
                    value={grpDesc}
                    onChange={(e) => setGrpDesc(e.target.value)}
                    placeholder="Description (optional)"
                    className="flex-1 min-w-48"
                  />
                  <Button type="submit" size="sm" disabled={savingGroup}>
                    {savingGroup ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <Plus className="size-3.5" />
                    )}
                    Create Group
                  </Button>
                </div>
              </form>

              <div className="divide-y">
                {aiGroups.length === 0 ? (
                  <p className="py-4 text-center text-xs text-muted-foreground">
                    No managed AI groups created yet.
                  </p>
                ) : (
                  aiGroups.map((g) => {
                    const boundCfg = globalConfigs.find((c) => c.id === g.ai_config_id);
                    return (
                      <div
                        key={g.id}
                        className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-medium">{g.name}</span>
                            <Badge variant="secondary">
                              {g.member_count} member{g.member_count === 1 ? "" : "s"}
                            </Badge>
                            <Badge variant="outline">Tagging: {g.tagging_method}</Badge>
                          </div>
                          {g.description && (
                            <p className="text-xs text-muted-foreground">{g.description}</p>
                          )}
                          <p className="font-mono text-[11px] text-muted-foreground">
                            Model:{" "}
                            {boundCfg
                              ? `${boundCfg.name} (${boundCfg.provider}/${boundCfg.model_name})`
                              : "Default Global Provider"}
                            {g.tagging_model_override
                              ? ` · Tag model: ${g.tagging_model_override}`
                              : ""}
                          </p>
                        </div>
                        <Button
                          size="icon"
                          variant="ghost"
                          onClick={() => handleDeleteGroup(g)}
                          aria-label={`Delete group ${g.name}`}
                        >
                          <Trash2 className="size-4 text-muted-foreground hover:text-destructive" />
                        </Button>
                      </div>
                    );
                  })
                )}
              </div>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
