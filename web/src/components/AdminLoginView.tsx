import { ArrowLeft, ShieldAlert, ShieldCheck } from "lucide-react";
import { type FormEvent, useState } from "react";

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

interface AdminLoginViewProps {
  onAdminLogin: (username: string, password: string) => Promise<void>;
  onBackToRegularLogin: () => void;
  error: string | null;
}

export function AdminLoginView({
  onAdminLogin,
  onBackToRegularLogin,
  error,
}: AdminLoginViewProps) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setSubmitting(true);
    try {
      await onAdminLogin(username.trim(), password);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/30 p-4">
      <Card className="w-full max-w-md shadow-sm">
        <CardHeader className="space-y-2 text-center">
          <div className="mx-auto flex size-11 items-center justify-center rounded-xl bg-primary text-primary-foreground shadow-xs">
            <ShieldCheck className="size-5" />
          </div>
          <div className="flex justify-center">
            <Badge variant="outline" className="text-[11px]">
              IP-Restricted · Main Admin Only
            </Badge>
          </div>
          <CardTitle className="text-2xl tracking-tight">Admin Sign In</CardTitle>
          <CardDescription>
            Local password sign-in is restricted to the primary admin account from allowlisted
            source IP addresses.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <form onSubmit={handleSubmit} className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="admin-username">Admin Username</Label>
              <Input
                id="admin-username"
                autoComplete="username"
                placeholder="admin"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="admin-password">Password</Label>
              <Input
                id="admin-password"
                type="password"
                autoComplete="current-password"
                placeholder="••••••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
              />
            </div>
            <Button type="submit" className="w-full" size="lg" disabled={submitting}>
              {submitting ? "Signing in..." : "Sign in as Main Admin"}
            </Button>
          </form>

          {error && (
            <div className="flex items-start gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="w-full"
            onClick={onBackToRegularLogin}
          >
            <ArrowLeft className="size-3.5" />
            Back to OIDC sign-in
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
