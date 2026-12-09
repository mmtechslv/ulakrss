import { KeyRound, LogIn, Rss } from "lucide-react";
import { type FormEvent, useState } from "react";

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

interface LoginViewProps {
  onPatLogin: (token: string) => Promise<void>;
  error: string | null;
}

export function LoginView({ onPatLogin, error }: LoginViewProps) {
  const [token, setToken] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!token.trim()) return;
    setSubmitting(true);
    try {
      await onPatLogin(token.trim());
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/30 p-4">
      <Card className="w-full max-w-md shadow-sm">
        <CardHeader className="space-y-2 text-center">
          <div className="mx-auto flex size-11 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-xs">
            <Rss className="size-5" />
          </div>
          <CardTitle className="text-2xl tracking-tight">UlakRSS</CardTitle>
          <CardDescription>
            Self-hostable RSS reader &amp; AI-powered news intelligence hub
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-5">
          <Button asChild className="w-full" size="lg">
            <a href="/api/v1/auth/oidc/login">
              <LogIn className="size-4" />
              Continue with OIDC
            </a>
          </Button>

          <div className="relative flex items-center py-1">
            <Separator className="flex-1" />
            <span className="px-3 text-xs uppercase tracking-wider text-muted-foreground">
              or local PAT
            </span>
            <Separator className="flex-1" />
          </div>

          <form onSubmit={handleSubmit} className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="pat-input">Personal Access Token</Label>
              <Input
                id="pat-input"
                type="password"
                placeholder="ulak_..."
                value={token}
                onChange={(e) => setToken(e.target.value)}
                required
              />
            </div>
            <Button type="submit" variant="secondary" className="w-full" disabled={submitting}>
              <KeyRound className="size-4" />
              {submitting ? "Signing in..." : "Sign in with PAT"}
            </Button>
          </form>

          {error && (
            <div className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {error}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
