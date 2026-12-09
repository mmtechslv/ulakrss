import { Clock, RefreshCw, Shield, ShieldCheck, ShieldOff, Users } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { type AdminUser, type AdminUserList, apiClient, type User } from "@/api";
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

interface AdminViewProps {
  currentUser: User;
  onNotice: (msg: string) => void;
}

export function AdminView({ currentUser, onNotice }: AdminViewProps) {
  const [data, setData] = useState<AdminUserList | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);

  const isMainAdmin = currentUser.role === "main_admin";

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiClient.listAdminUsers();
      setData(res);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, [onNotice]);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  async function handleDelegate(target: AdminUser) {
    setBusyUserId(target.id);
    try {
      await apiClient.delegateAdmin(target.id);
      await loadUsers();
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
      await loadUsers();
      onNotice(`Revoked delegated admin role from ${target.display_name ?? target.email ?? target.id}.`);
    } catch (err) {
      onNotice((err as Error).message);
    } finally {
      setBusyUserId(null);
    }
  }

  const delegatedCount = data?.delegated_admin_id ? 1 : 0;
  const maxDelegated = data?.max_delegated_admins ?? 1;

  return (
    <Card className="mx-auto max-w-4xl">
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <Users className="size-4 text-muted-foreground" />
            <CardTitle>Admin &amp; Role Delegation</CardTitle>
          </div>
          <CardDescription>
            View signed-in OIDC users. Only the main admin may delegate the single admin role to an
            OIDC user after their first login.
          </CardDescription>
        </div>
        <div className="flex items-center gap-2">
          <Badge variant="secondary">
            {delegatedCount} / {maxDelegated} Delegated Admin
          </Badge>
          <Button size="sm" variant="outline" onClick={loadUsers} disabled={loading}>
            <RefreshCw className="size-3.5" />
            Refresh
          </Button>
        </div>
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
            const slotFull = Boolean(data.delegated_admin_id && data.delegated_admin_id !== u.id);
            const canAssign = isMainAdmin && !isMain && !isDelegated && u.has_logged_in && !slotFull;

            return (
              <div
                key={u.id}
                className="flex flex-col gap-3 py-3.5 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-sm">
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
  );
}
