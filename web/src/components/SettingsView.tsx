import { Check, Copy, Cpu, KeyRound, Loader2, Lock, PlugZap, Plus, Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";

import { apiClient, type AIConfig, type AIConfigTestResult, type APIToken } from "@/api";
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
  aiConfigs: AIConfig[];
  tokens: APIToken[];
  onReload: () => Promise<void>;
  onNotice: (msg: string) => void;
}

export function SettingsView({ aiConfigs, tokens, onReload, onNotice }: SettingsViewProps) {
  const [provider, setProvider] = useState("openai");
  const [modelName, setModelName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");

  const [tokenName, setTokenName] = useState("");
  const [createdToken, setCreatedToken] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, AIConfigTestResult>>({});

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
      <Card>
        <CardHeader>
          <div className="flex items-center gap-2">
            <Cpu className="size-4 text-muted-foreground" />
            <CardTitle className="text-base">BYOK AI Providers</CardTitle>
          </div>
          <CardDescription className="text-xs">
            Bring your own OpenAI, Anthropic, Gemini, Ollama, or vLLM key. Keys are encrypted at
            rest with Fernet.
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
