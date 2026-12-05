# Fermion Open Core Architecture

Fermion is structured as two repositories:

- **`Fermion`** *(Open Core — Apache-2.0; `fermion_track` MIT)*: the cluster runtime (`nexus-agent`, `nexus-coordinator`, `nexus` CLI), experiment tracker (`fermion_track`, with `nexus_track` compatibility alias), local LLM/image gateway (`/llm/v1`, `/img/v1`), and the self-hosted web dashboard served directly by the coordinator with zero cloud dependencies.
- **`Fermion-Pro`** *(Proprietary)*: the multi-tenant Cloud Relay, the native iOS app (`ios/`, Face ID ticket approvals, APNs lock-screen actions, Live Activities, widgets), notarized Desktop installers (`electron/`), cloud artifact sync, and team RBAC/quotas.

---

## Phase 1: Zero-Firebase Local Mode (`Fermion` Core)

In Direct Mode, the web dashboard communicates directly with `nexus-coordinator` (`:7420`) over HTTP + SSE without Firebase Auth, Firestore, or any external cloud account.

### Mode Selection

`src/lib/mode.ts` resolves the frontend mode in order:

1. `VITE_NEXUS_MODE` (`"direct"` or `"firebase"`)
2. `window.__NEXUS_MODE__` (injected into `index.html` as `"direct"` when served by `nexus-coordinator`)
3. `VITE_COORDINATOR_URL` set → `"direct"`
4. No `VITE_FIREBASE_API_KEY` / `VITE_FIREBASE_PROJECT_ID` configured → `"direct"`
5. Default → `"firebase"`

### Running Locally (Zero Firebase)

Build the web UI and serve it straight from the coordinator:

```bash
bun install
bun run build
nexus-coordinator --config ~/.duet/cluster.toml --ui dist/
```

Then open `http://localhost:7420` (or `http://<coordinator-lan-ip>:7420`).

- If `--ui` is omitted, `nexus-coordinator` checks `$NEXUS_UI_DIR` and then auto-detects `dist/` at the repository root (pass `--no-ui` to disable).
- If the coordinator has a token configured, the UI prompts for `~/.duet/token` (full access) or `~/.duet/request-token` (ticket-only access) and stores an `HttpOnly` `nexus_session` cookie via `POST /v1/ui/session`.

### Frontend Development Against a Local Coordinator

```bash
VITE_NEXUS_MODE=direct VITE_COORDINATOR_PROXY=http://localhost:7420 bun run dev
```

Vite proxies `/v1`, `/llm`, `/img`, and `/healthz` to the coordinator so cookies and SSE streams work same-origin at `http://localhost:9000`.

### Direct-Mode Endpoints

- `GET /v1/ui/auth`, `POST /v1/ui/session`, `DELETE /v1/ui/session` — token/cookie authentication and edition metadata (`edition: "core"`, `core_repo: "Fermion"`, `pro_repo: "Fermion-Pro"`)
- `GET /v1/ui/snapshot`, `GET /v1/ui/stream` — initial state snapshot + incremental SSE updates (`pods`, `runs`, `inference`, `artifacts`, `notifications`, `models`)
- `DELETE /v1/jobs/{id}`, `GET /v1/jobs/{id}/points`, `GET /v1/jobs/{id}/media`, `GET /v1/ui/artifacts/{name}/v{n}/files`
- `POST /v1/nodes/{id}/start`, `POST /v1/inference/delete`, `POST /v1/inference/images/serve`, `POST /v1/inference/images/stop`, `POST /v1/inference/remote`
- `/v1/notifications/*` and `/v1/registry/*` — local SQLite persistence (`local_ui.db`) for notifications and the model registry

---

## Roadmap

1. **Phase 1 (Done):** Zero-Firebase Local Mode (`DirectTransport` + SSE + static SPA serving on `:7420`).
2. **Phase 2 (Done):** Python `entry_points` plugin seams (`nexus_cluster.relays`, `auth`, `notifiers`, `storage`), `GET /v1/capabilities`, `nexus init` / `nexus login` / `nexus logout`, Fermion capability flags in `src/lib/auth.ts`, and personal-ref cleanup.
3. **Phase 3 (Done locally):** Apache-2.0 (`Fermion`, `cluster/`) and MIT (`fermion-track`) licensing, standalone `fermion-track` sdist/wheel build, and `scripts/export-open-core.sh` exporting a clean single-commit repo with privacy audit.
4. **Phase 4 (Built locally):** `Fermion-Pro` repository (`../Fermion-Pro`) containing `nexus-cloud-relay` (multi-tenant WebSocket tunnel + device pairing + tenant-scoped SSE/RPC), `CloudRelayPlugin`, `TeamRbacPlugin` + GPU quotas, and `ProNotifierPlugin` (HMAC-signed webhooks + opaque ES256 APNs).

---

## Publish Checklist (When Ready)

1. **Publish `Fermion` (Open Core, public):**
   ```bash
   ./scripts/export-open-core.sh ../Fermion-OpenCore-Staging/Fermion
   cd ../Fermion-OpenCore-Staging/Fermion
   gh repo create razeenwasif/Fermion --public --source=. --push
   ```
2. **Publish `fermion-track` (MIT) to PyPI:**
   ```bash
   cd cluster/client && python -m build && twine check dist/* && twine upload dist/*
   ```
3. **Host `Fermion-Pro` (Proprietary, private):**
   ```bash
   cd ../Fermion-Pro
   gh repo create razeenwasif/Fermion-Pro --private --source=. --push
   ```
