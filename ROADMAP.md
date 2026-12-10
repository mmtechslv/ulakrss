# UlakRSS Roadmap

This document outlines the high-level direction and upcoming milestones for **UlakRSS**. Milestones are intentionally broad and subject to community feedback.

---

## Completed Foundation (`0.1.0-alpha` – `0.3.0-alpha`)

- **Core Self-Hosted Platform:** Multi-user RSS/Atom ingestion, dual-database support (SQLite & PostgreSQL), full-text search, OPML import/export, and server-side HTML sanitization.
- **AI Intelligence & Governance:** Smart Dashboards with SSE streaming and scheduled archives, Smart Agent Chat, automatic YAKE/AI article tagging, BYOK keys, and admin-managed Global AI Groups.
- **Integrations & Packaging:** Native `/mcp` server, opt-in WeasyPrint PDF archiving (filesystem & S3), shadcn/ui Web UI, multi-arch GHCR Docker images, and OCI Kubernetes Helm chart.

---

## Mobile Apps (Flutter — Android & iOS)

The mobile companion app will be built from a single **Flutter** codebase targeting both **Android** and **iOS**, connecting directly to any self-hosted UlakRSS server.

### Phase 1 — App Foundation & Sign-In
- Cross-platform Flutter project setup for Android and iOS.
- Self-hosted server URL configuration and connection verification.
- Secure sign-in via OIDC (with system browser authentication) and Personal Access Token support, backed by encrypted on-device credential storage.

### Phase 2 — Core RSS Reading Experience
- Unified inbox, feed list, category navigation, and `#tag` filtering.
- Distraction-free mobile article reader with light/dark theme support, typography controls, and read/star state syncing.
- Feed discovery, subscribing/unsubscribing, full-text search, and local caching for smooth offline reading.

### Phase 3 — AI Dashboards & Agent Chat on Mobile
- Native Smart Dashboards view with live streaming updates, historical snapshot switching, and clickable source citations.
- Interactive Agent Chat interface with feed, tag, and timeframe scoping.
- Viewing and downloading archived article PDFs on mobile.

### Phase 4 — Platform Polish & Release Channels
- OS integrations (share sheet for adding feeds, deep links, background sync, and optional notifications for scheduled briefings).
- Automated mobile builds and distribution:
  - **Android:** GitHub Releases APK, F-Droid, and Google Play Store.
  - **iOS:** TestFlight beta and Apple App Store.

---

## Platform & Server Milestones (`0.3.x` → `1.0.0`)

- **Deeper Tag & Dashboard Workflows:** Tag-scoped Smart Dashboards and enhanced topic discovery.
- **Agentic Research Improvements:** Multi-step retrieval and long-horizon synthesis across large article archives.
- **Beta & General Availability (`1.0.0-beta` → `1.0.0`):** API stability guarantees, incremental forward/backward database migrations, and long-term upgrade paths for self-hosters.
