import {
  BookOpen,
  LayoutDashboard,
  ListChecks,
  LogOut,
  MessageSquare,
  Moon,
  Rss,
  Settings,
  ShieldCheck,
  Sun,
  X,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  type AIConfig,
  type APIToken,
  apiClient,
  type Dashboard,
  type EntryStats,
  type Subscription,
  type User,
} from "@/api";
import { AdminLoginView } from "@/components/AdminLoginView";
import { AdminView } from "@/components/AdminView";
import { BrandLogo } from "@/components/BrandLogo";
import { ChatView } from "@/components/ChatView";
import { DashboardsView } from "@/components/DashboardsView";
import { FeedsView } from "@/components/FeedsView";
import { LoginView } from "@/components/LoginView";
import { QueueView } from "@/components/QueueView";
import { ReaderView } from "@/components/ReaderView";
import { SettingsView } from "@/components/SettingsView";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { cn } from "@/lib/utils";

type NavTab = "dashboards" | "reader" | "chat" | "feeds" | "queue" | "settings" | "admin";

export function App() {
  const [user, setUser] = useState<User | null>(null);
  const [booting, setBooting] = useState(true);
  const [authError, setAuthError] = useState<string | null>(null);
  const [isAdminLoginRoute, setIsAdminLoginRoute] = useState<boolean>(
    () => window.location.pathname === "/admin/login",
  );
  const [activeTab, setActiveTab] = useState<NavTab>("reader");
  const [dark, setDark] = useState<boolean>(() => {
    const stored = localStorage.getItem("ulakrss_theme");
    if (stored) return stored === "dark";
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  });

  const [subscriptions, setSubscriptions] = useState<Subscription[]>([]);
  const [dashboards, setDashboards] = useState<Dashboard[]>([]);
  const [aiConfigs, setAiConfigs] = useState<AIConfig[]>([]);
  const [tokens, setTokens] = useState<APIToken[]>([]);
  const [stats, setStats] = useState<EntryStats>({
    total_unread: 0,
    total_starred: 0,
    unread_by_feed: {},
    unread_by_category: {},
  });
  const [notice, setNotice] = useState<string | null>(null);
  const [activeQueueCount, setActiveQueueCount] = useState(0);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
    localStorage.setItem("ulakrss_theme", dark ? "dark" : "light");
  }, [dark]);

  const refreshStats = useCallback(async () => {
    try {
      const next = await apiClient.getEntryStats();
      setStats(next);
    } catch {
      // ignore transient stats error
    }
  }, []);

  const loadWorkspace = useCallback(async () => {
    const [me, subs, dashes, configs, pats, entryStats, queuePage] = await Promise.all([
      apiClient.getMe(),
      apiClient.listSubscriptions(),
      apiClient.listDashboards(),
      apiClient.listAIConfigs(),
      apiClient.listTokens(),
      apiClient.getEntryStats(),
      apiClient.listQueue("active", 50).catch(() => ({ active_count: 0, items: [] })),
    ]);
    setUser(me);
    setSubscriptions(subs);
    setDashboards(dashes);
    setAiConfigs(configs);
    setTokens(pats);
    setStats(entryStats);
    setActiveQueueCount(queuePage.active_count);
  }, []);

  useEffect(() => {
    const savedPat = sessionStorage.getItem("ulakrss_pat");
    if (savedPat) apiClient.setBearerToken(savedPat);

    void (async () => {
      try {
        const me = await apiClient.getMe();
        setUser(me);
        await loadWorkspace();
      } catch {
        setUser(null);
      } finally {
        setBooting(false);
      }
    })();
  }, [loadWorkspace]);

  async function handlePatLogin(token: string) {
    apiClient.setBearerToken(token);
    try {
      const me = await apiClient.getMe();
      sessionStorage.setItem("ulakrss_pat", token);
      setAuthError(null);
      setUser(me);
      await loadWorkspace();
    } catch (err) {
      apiClient.setBearerToken(null);
      setAuthError((err as Error).message);
    }
  }

  async function handleAdminLogin(username: string, password: string) {
    try {
      const me = await apiClient.adminLogin(username, password);
      setAuthError(null);
      setUser(me);
      if (window.location.pathname === "/admin/login") {
        window.history.replaceState({}, "", "/");
        setIsAdminLoginRoute(false);
      }
      await loadWorkspace();
    } catch (err) {
      setAuthError((err as Error).message);
    }
  }

  async function handleLogout() {
    try {
      await apiClient.logout();
    } catch {
      // ignore
    }
    sessionStorage.removeItem("ulakrss_pat");
    apiClient.setBearerToken(null);
    setUser(null);
  }

  if (booting) {
    return (
      <div className="flex min-h-screen items-center justify-center text-sm text-muted-foreground">
        Loading UlakRSS...
      </div>
    );
  }

  if (!user) {
    if (isAdminLoginRoute) {
      return (
        <AdminLoginView
          onAdminLogin={handleAdminLogin}
          onBackToRegularLogin={() => {
            window.history.replaceState({}, "", "/");
            setIsAdminLoginRoute(false);
            setAuthError(null);
          }}
          error={authError}
        />
      );
    }
    return <LoginView onPatLogin={handlePatLogin} error={authError} />;
  }

  const isAdmin = user.role === "main_admin" || user.role === "admin";
  const navItems: Array<{ id: NavTab; label: string; icon: typeof Rss; count?: number }> = [
    { id: "dashboards", label: "Smart Dashboards", icon: LayoutDashboard, count: dashboards.length },
    { id: "reader", label: "Reader", icon: BookOpen, count: stats.total_unread },
    { id: "chat", label: "Agent Chat", icon: MessageSquare },
    { id: "feeds", label: "Feeds & OPML", icon: Rss, count: subscriptions.length },
    { id: "queue", label: "Queue", icon: ListChecks, count: activeQueueCount },
    { id: "settings", label: "Settings", icon: Settings },
    ...(isAdmin ? [{ id: "admin" as NavTab, label: "Admin", icon: ShieldCheck }] : []),
  ];

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      {/* Sidebar */}
      <aside className="flex w-full shrink-0 flex-col border-b bg-sidebar text-sidebar-foreground md:w-64 md:border-r md:border-b-0">
        <div className="flex h-14 items-center justify-between px-4">
          <div className="flex items-center gap-2">
            <BrandLogo variant="mark" className="size-8 shrink-0" />
            <div className="flex items-center">
              <span className="text-sm font-bold tracking-tight">
                Ulak<span className="text-[#FA5A05]">RSS</span>
              </span>
              <Badge variant="outline" className="ml-2 text-[10px]">
                0.3.0-alpha
              </Badge>
            </div>
          </div>
          <Button
            size="icon"
            variant="ghost"
            onClick={() => setDark((d) => !d)}
            aria-label="Toggle color theme"
          >
            {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </Button>
        </div>
        <Separator />

        <nav className="flex flex-1 gap-1 overflow-x-auto p-2 md:flex-col">
          {navItems.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setActiveTab(item.id);
                  setNotice(null);
                }}
                className={cn(
                  "flex items-center justify-between gap-2.5 rounded-md px-3 py-2 text-sm font-medium whitespace-nowrap transition-colors cursor-pointer",
                  active
                    ? "bg-accent text-accent-foreground"
                    : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                <span className="flex items-center gap-2.5">
                  <Icon className="size-4" />
                  {item.label}
                </span>
                {item.count !== undefined && item.count > 0 && (
                  <Badge variant="secondary" className="text-[10px]">
                    {item.count}
                  </Badge>
                )}
              </button>
            );
          })}
        </nav>

        <Separator />
        <div className="flex items-center justify-between gap-2 p-3">
          <div className="min-w-0">
            <p className="truncate text-xs font-medium">{user.display_name ?? "User"}</p>
            <p className="truncate text-[11px] text-muted-foreground">{user.email ?? user.role}</p>
          </div>
          <Button size="icon" variant="ghost" onClick={handleLogout} aria-label="Logout">
            <LogOut className="size-4" />
          </Button>
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 overflow-y-auto p-4 md:p-6">
        {notice && (
          <div className="mb-4 flex items-center justify-between rounded-lg border bg-card px-4 py-2.5 text-sm shadow-xs">
            <span>{notice}</span>
            <Button
              size="icon"
              variant="ghost"
              className="size-6"
              onClick={() => setNotice(null)}
              aria-label="Dismiss notice"
            >
              <X className="size-3.5" />
            </Button>
          </div>
        )}

        {activeTab === "dashboards" && (
          <DashboardsView
            dashboards={dashboards}
            subscriptions={subscriptions}
            onReload={loadWorkspace}
            onNotice={setNotice}
          />
        )}
        {activeTab === "reader" && (
          <ReaderView
            subscriptions={subscriptions}
            stats={stats}
            onStatsChange={refreshStats}
            onNotice={setNotice}
          />
        )}
        {activeTab === "chat" && (
          <ChatView
            currentUser={user}
            subscriptions={subscriptions}
            aiConfigs={aiConfigs}
            onNotice={setNotice}
          />
        )}
        {activeTab === "feeds" && (
          <FeedsView
            subscriptions={subscriptions}
            unreadByFeed={stats.unread_by_feed}
            onReload={loadWorkspace}
            onNotice={setNotice}
          />
        )}
        {activeTab === "queue" && (
          <QueueView onQueueCountChange={setActiveQueueCount} onNotice={setNotice} />
        )}
        {activeTab === "settings" && (
          <SettingsView
            currentUser={user}
            aiConfigs={aiConfigs}
            tokens={tokens}
            onReload={loadWorkspace}
            onNotice={setNotice}
          />
        )}
        {activeTab === "admin" && isAdmin && (
          <AdminView currentUser={user} onUserRefresh={loadWorkspace} onNotice={setNotice} />
        )}
      </main>
    </div>
  );
}
