import {
  Check,
  Copy,
  Cpu,
  KeyRound,
  Loader2,
  Lock,
  PlugZap,
  Plus,
  RefreshCw,
  ShieldCheck,
  Tags,
  Trash2,
} from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";

import {
  apiClient,
  type AIConfig,
  type AIConfigTestResult,
  type APIToken,
  type User,
  type UserTaggingSettings,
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

interface SettingsViewProps {
  currentUser: User;
  aiConfigs: AIConfig[];
  tokens: APIToken[];
  onReload: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function SettingsView({
  currentUser,
  aiConfigs,
  tokens,
  onReload,
  onNotice,
}: SettingsViewProps) {
  const [provider, setProvider] = useState("openai");
  const [modelName, setModelName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");

  const [tokenName, setTokenName] = useState("");
  const [createdToken, setCreatedToken] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, AIConfigTestResult>>({});

  const [taggingSettings, setTaggingSettings] = useState<UserTaggingSettings | null>(null);
  const [tagMethod, setTagMethod] = useState<"default" | "yake" | "ai">("default");
  const [tagAiConfigId, setTagAiConfigId] = useState("");
  const [tagModelOverride, setTagModelOverride] = useState("");
  const [tagMaxTags, setTagMaxTags] = useState("5");
  const [savingTagging, setSavingTagging] = useState(false);
  const [retagging, setRetagging] = useState(false);

  const isManaged = currentUser.ai_managed_by_admin;

  useEffect(() => {
    if (isManaged) return;
    let active = true;
    void (async () => {
      try {
        const res = await apiClient.getUserTaggingSettings();
        if (!active) return;
        setTaggingSettings(res);
        setTagMethod(res.tagging_method);
        setTagAiConfigId(res.tagging_ai_config_id ?? "");
        setTagModelOverride(res.tagging_model_override ?? "");
        setTagMaxTags(String(res.tagging_max_tags));
      } catch {
        // Ignore transient tagging load errors
      }
    })();
    return () => {
      active = false;
    };
  }, [isManaged]);

  async function handleSaveTagging(e: FormEvent) {
    e.preventDefault();
    setSavingTagging(true);
    try {
      const parsedMax = Math.min(10, Math.max(1, Number.parseInt(tagMaxTags, 10) || 5));
      const updated = await apiClient.updateUserTaggingSettings({
        tagging_method: tagMethod,
        tagging_ai_config_id: tagMethod === "ai" ? tagAiConfigId || null : null,
        tagging_model_override: tagMethod === "ai" ? tagModelOverride.trim() || null : null,
        tagging_max_tags: parsedMax,
      });
      setTaggingSettings(updated);
      setTagMaxTags(String(updated.tagging_max_tags));
      await onReload();
      onNotice("Saved article auto-tagging preferences.");
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setSavingTagging(false);
    }
  }

  async function handleRetagRecent() {
    setRetagging(true);
    try {
      const res = await apiClient.retagUserEntries();
      onNotice(`Tagged ${res.tagged_count} recent article(s) using your preferences.`);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setRetagging(false);
    }
  }

  async function handleSaveAI(e: FormEvent) {
    e.preventDefault();
    try {
      await apiClient.createAIConfig({
        provider: provider.trim(),
        model_name: modelName.trim(),
        base_url: baseUrl.trim() || null,
        api_key: apiKey.trim() || null,
      });
      setModelName("");
      setBaseUrl("");
      setApiKey("");
      await onReload();
      onNotice("Saved BYOK AI provider configuration (API key encrypted with Fernet).");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDeleteAI(id: string) {
    try {
      await apiClient.deleteAIConfig(id);
      await onReload();
      onNotice("Deleted AI configuration.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleTestAI(id: string) {
    setTestingId(id);
    try {
      const res = await apiClient.testAIConfig(id);
      setTestResults((prev) => ({ ...prev, [id]: res }));
      onNotice(
        res.ok
          ? `Connected to ${res.model} (${res.latency_ms}ms).`
          : `Connection failed for ${res.model}: ${res.error ?? "unknown error"}`,
      );
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setTestingId(null);
    }
  }

  async function handleCreateToken(e: FormEvent) {
    e.preventDefault();
    try {
      const created = await apiClient.createToken(tokenName.trim(), [
        "feeds:read",
        "feeds:write",
        "ai:read",
        "ai:write",
        "mcp",
      ]);
      setTokenName("");
      setCreatedToken(created.token ?? null);
      setCopied(false);
      await onReload();
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleDeleteToken(id: string) {
    try {
      await apiClient.deleteToken(id);
      await onReload();
      onNotice("Revoked Personal Access Token.");
    } catch (err) {
      onNotice((err as Error).message);
    }
  }

  async function handleCopyToken() {
    if (!createdToken) return;
    await navigator.clipboard.writeText(createdToken);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <div className="space-y-6">
        {isManaged ? (
          <Card>
            <CardHeader>
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="size-4 text-primary" />
                  <CardTitle className="text-base">
                    AI &amp; Tagging Managed by Administrator
                  </CardTitle>
                </div>
                <Badge variant="secondary">Managed by Admin</Badge>
              </div>
              <CardDescription className="text-xs">
                Your AI provider, chat/digest model, and article tagging settings are centrally
                managed by an administrator. Personal BYOK setup is disabled for your account.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-sm">
              <div className="flex items-center justify-between rounded-md border bg-muted/20 px-3 py-2">
                <span className="text-xs text-muted-foreground">Assigned Group</span>
                <Badge variant="outline">
                  {currentUser.ai_group_name ?? "Global Default Policy"}
                </Badge>
              </div>
              <div className="flex items-center justify-between rounded-md border bg-muted/20 px-3 py-2">
                <span className="text-xs text-muted-foreground">Active AI Model</span>
                <span className="font-mono text-xs font-medium">
                  {currentUser.effective_ai_label ?? "Configured by Administrator"}
                </span>
              </div>
              <div className="flex items-center justify-between rounded-md border bg-muted/20 px-3 py-2">
                <span className="text-xs text-muted-foreground">Effective Tagging Method</span>
                <Badge variant="outline">{currentUser.effective_tagging_method}</Badge>
              </div>
            </CardContent>
          </Card>
        ) : (
          <>
            <Card>
              <CardHeader>
                <div className="flex items-center gap-2">
                  <Cpu className="size-4 text-muted-foreground" />
                  <CardTitle className="text-base">BYOK AI Providers</CardTitle>
                </div>
                <CardDescription className="text-xs">
                  Bring your own OpenAI, Anthropic, Gemini, Ollama, or vLLM key. Keys are encrypted
                  at rest with Fernet.
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-5">
                <form onSubmit={handleSaveAI} className="space-y-3">
                  <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="ai-provider">Provider</Label>
                <Input
                  id="ai-provider"
                  value={provider}
                  onChange={(e) => setProvider(e.target.value)}
                  placeholder="openai / anthropic / gemini / ollama"
                  required
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="ai-model">Model Name</Label>
                <Input
                  id="ai-model"
                  value={modelName}
                  onChange={(e) => setModelName(e.target.value)}
                  placeholder="gpt-4o-mini / gemini-2.5-flash"
                  required
                />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="ai-base-url">Base URL (optional, for Ollama/vLLM)</Label>
              <Input
                id="ai-base-url"
                type="url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="http://ollama:11434"
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="ai-key">API Key</Label>
              <Input
                id="ai-key"
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder="sk-... (optional for local Ollama)"
              />
            </div>
            <Button type="submit" className="w-full">
              <Plus className="size-4" />
              Save AI Provider
            </Button>
          </form>

          <Separator />

          <div className="space-y-2">
            {aiConfigs.length === 0 ? (
              <p className="text-center text-xs text-muted-foreground">No providers configured.</p>
            ) : (
              aiConfigs.map((cfg) => {
                const testRes = testResults[cfg.id];
                return (
                  <div
                    key={cfg.id}
                    className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-sm"
                  >
                    <div className="min-w-0 space-y-1">
                      <p className="font-medium">
                        {cfg.provider} / {cfg.model_name}
                      </p>
                      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        {cfg.has_api_key && (
                          <span className="inline-flex items-center gap-1">
                            <Lock className="size-3" /> Encrypted key
                          </span>
                        )}
                        {cfg.base_url && <span className="truncate">{cfg.base_url}</span>}
                        {testRes && (
                          <Badge variant={testRes.ok ? "secondary" : "destructive"}>
                            {testRes.ok
                              ? `OK · ${testRes.latency_ms}ms`
                              : `Failed: ${testRes.error ?? "error"}`}
                          </Badge>
                        )}
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={testingId === cfg.id}
                        onClick={() => handleTestAI(cfg.id)}
                      >
                        {testingId === cfg.id ? (
                          <Loader2 className="size-3.5 animate-spin" />
                        ) : (
                          <PlugZap className="size-3.5" />
                        )}
                        Test
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        onClick={() => handleDeleteAI(cfg.id)}
                        aria-label="Delete AI config"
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
              <CardTitle className="text-base">Automatic Article Tagging</CardTitle>
            </div>
            <Badge variant="outline">
              Active: {taggingSettings?.effective_method ?? currentUser.effective_tagging_method}
            </Badge>
          </div>
          <CardDescription className="text-xs">
            Automatically extract topic tags on incoming articles with local YAKE keywords or a
            dedicated small/mini AI model from your configured providers.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <form onSubmit={handleSaveTagging} className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="user-tag-method">Tagging Method</Label>
                <select
                  id="user-tag-method"
                  value={tagMethod}
                  onChange={(e) => setTagMethod(e.target.value as "default" | "yake" | "ai")}
                  className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <option value="default">Default (Follow Global Policy)</option>
                  <option value="yake">YAKE (Local Keyword Extractor)</option>
                  <option value="ai">AI Small / Mini Model</option>
                </select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="user-tag-max">Max Tags (1-10)</Label>
                <Input
                  id="user-tag-max"
                  type="number"
                  min={1}
                  max={10}
                  value={tagMaxTags}
                  onChange={(e) => setTagMaxTags(e.target.value)}
                />
              </div>
            </div>

            {tagMethod === "ai" && (
              <div className="space-y-3 rounded-md border bg-muted/20 p-3">
                <div className="space-y-1.5">
                  <Label htmlFor="user-tag-provider">Provider for Tagging</Label>
                  <select
                    id="user-tag-provider"
                    value={tagAiConfigId}
                    onChange={(e) => setTagAiConfigId(e.target.value)}
                    className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                  >
                    <option value="">Use Primary BYOK Provider</option>
                    {aiConfigs.map((cfg) => (
                      <option key={cfg.id} value={cfg.id}>
                        {cfg.provider} / {cfg.model_name}
                      </option>
                    ))}
                  </select>
                  {aiConfigs.length === 0 && (
                    <p className="text-xs text-amber-600 dark:text-amber-400">
                      Add a BYOK AI provider above to enable mini-model tagging (falls back to YAKE
                      until configured).
                    </p>
                  )}
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="user-tag-model-override">
                    Small / Mini Model Override <span className="text-muted-foreground">(optional)</span>
                  </Label>
                  <Input
                    id="user-tag-model-override"
                    value={tagModelOverride}
                    onChange={(e) => setTagModelOverride(e.target.value)}
                    placeholder="e.g. gpt-4o-mini, gemini-2.0-flash-lite, llama3.2:3b"
                  />
                </div>
              </div>
            )}

            <div className="flex flex-wrap gap-2">
              <Button type="submit" size="sm" disabled={savingTagging}>
                {savingTagging && <Loader2 className="size-3.5 animate-spin" />}
                Save Tagging Settings
              </Button>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={retagging}
                onClick={handleRetagRecent}
              >
                {retagging ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="size-3.5" />
                )}
                Retag Recent Articles
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
          </>
        )}
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <KeyRound className="size-4 text-muted-foreground" />
            <CardTitle className="text-base">Personal Access Tokens (MCP / CLI)</CardTitle>
          </div>
          <CardDescription className="text-xs">
            Use Bearer tokens to connect MCP clients (<code className="font-mono">/mcp/</code>) or
            automation scripts.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          <form onSubmit={handleCreateToken} className="flex gap-2">
            <Input
              value={tokenName}
              onChange={(e) => setTokenName(e.target.value)}
              placeholder="Token name (e.g. Claude Desktop)"
              required
            />
            <Button type="submit">Create</Button>
          </form>

          {createdToken && (
            <div className="space-y-2 rounded-lg border border-primary/30 bg-muted/50 p-3">
              <p className="text-xs font-medium">Copy your new token now (shown once):</p>
              <div className="flex items-center gap-2">
                <code className="flex-1 truncate rounded bg-background px-2.5 py-1.5 font-mono text-xs border">
                  {createdToken}
                </code>
                <Button size="sm" variant="outline" onClick={handleCopyToken}>
                  {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
                  {copied ? "Copied" : "Copy"}
                </Button>
              </div>
            </div>
          )}

          <Separator />

          <div className="space-y-2">
            {tokens.length === 0 ? (
              <p className="text-center text-xs text-muted-foreground">No API tokens created.</p>
            ) : (
              tokens.map((tok) => (
                <div
                  key={tok.id}
                  className="flex items-center justify-between rounded-lg border px-3 py-2.5 text-sm"
                >
                  <div className="min-w-0 space-y-1">
                    <p className="font-medium">{tok.name}</p>
                    <div className="flex flex-wrap gap-1">
                      {tok.scopes.map((s) => (
                        <Badge key={s} variant="secondary" className="text-[10px]">
                          {s}
                        </Badge>
                      ))}
                    </div>
                  </div>
                  <Button
                    size="icon"
                    variant="ghost"
                    onClick={() => handleDeleteToken(tok.id)}
                    aria-label={`Revoke ${tok.name}`}
                  >
                    <Trash2 className="size-4 text-muted-foreground hover:text-destructive" />
                  </Button>
                </div>
              ))
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
