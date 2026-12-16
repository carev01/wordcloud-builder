# Deployment: k3s, namespace `wordcloud-builder`

Deployed on 2026-12-14. The collection runs in the cluster; nothing needs the workstation.

## What runs where

| Piece | Kubernetes object | Notes |
| --- | --- | --- |
| Database | StatefulSet `wordcloud-builder-postgres` (PostgreSQL 16, 5 Gi volume, default storage class) | Password in Secret `wordcloud-builder-secrets`, created by hand, not in git |
| Web UI | Deployment `wordcloud-builder-web` (1 replica), Service, Ingress `wordcloud-builder.k3s.home.lan` | Runs `cwc web`. No login. |
| Worker | Deployment `wordcloud-builder-worker` (**always 1 replica**, `Recreate`) | Runs `cwc worker`: executes the runs requested from the UI. The only process that scrapes. |
| Schedule | CronJob `wordcloud-builder-schedule`, Mondays 06:00 UTC (enabled in the homelab since 2026-12-16; suspended by default) | Runs `cwc enqueue full`: only requests a run; the worker executes it. |
| Settings | ConfigMap `wordcloud-builder-config` | `FIRECRAWL_URL=http://firecrawl-firecrawl-api.firecrawl.svc:3002` (the service, not the ingress) |
| Image | `ghcr.io/carev01/wordcloud-builder:latest` | Built by GitHub Actions on every push to `main`; public, so no pull secret |

Both the web pod and the worker migrate the database when they start.

## Pipeline

`.github/workflows/ci.yml` on every push and pull request: all tests on SQLite, the database tests on
PostgreSQL 16, `helm lint`. On `main` and on `v*` tags it then builds the image and pushes
`latest`, `sha-<commit>` and the tag name to ghcr.io. The workflow does not deploy; the cluster is
not reachable from GitHub.

## Commands

Day to day, use the web UI: the Runs screen starts, pauses, resumes and cancels runs.

```bash
NS=wordcloud-builder

# What the worker is doing
kubectl -n $NS logs -f deploy/wordcloud-builder-worker

# Request a run without the UI
kubectl -n $NS exec deploy/wordcloud-builder-worker -- cwc enqueue full
kubectl -n $NS exec deploy/wordcloud-builder-worker -- cwc status

# Pick up a new image after CI has built it
kubectl -n $NS rollout restart deploy/wordcloud-builder-worker deploy/wordcloud-builder-web

# Upgrade after a chart change
helm upgrade --install wordcloud-builder deploy/helm/wordcloud-builder -n $NS \
  -f deploy/helm/wordcloud-builder/values-homelab.yaml

# First install only
kubectl create namespace $NS
kubectl -n $NS create secret generic wordcloud-builder-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)"
```

## How a run behaves in the cluster

- **One worker.** It takes one run at a time, oldest first. The pacing of 1 request per 2 seconds
  per domain lives inside it. Never scale it above one replica.
- **Restarts resume.** A restarted worker marks nothing as lost: it picks the unfinished run up at
  the stage it had reached; a job caught mid-request comes back when its 5-minute lease expires.
  Restarting the worker during a collection is safe (it gets 150 seconds to finish requests in flight).
- **Firecrawl down** pauses the run; the worker retries it every minute until Firecrawl answers.
- **Paused from the UI** stays paused until resumed from the UI.

## To enable the weekly schedule

Set `schedule.suspend: false` in `values-homelab.yaml` and upgrade. The default is Mondays 06:00
UTC: a full run (discover, scrape, analyze). A run only fetches pages that are new, changed on the
site, or past their refresh age (see `docs/phase5.md`), so a weekly run is a few minutes on a quiet week.

## Known gaps

- No backup of the PostgreSQL volume (vendorkb has a Kasten policy that could be copied).
- `playwright-service` is unused; the plain HTTP engine needs no browser.
- The UI has no login; it relies on the LAN.

## Publishing the reader view (Cloudflare tunnel, SharePoint embed)

`reader.enabled: true` adds a second copy of the web UI, `wordcloud-builder-reader`, started with
`CWC_READER_ONLY=1`: Word clouds, Summary and Pages only. `/admin`, Runs and every operation answer
404 there, whatever cookie the request carries.

- **Public address:** `reader.publicIngress` creates the Ingress `wordcloud-builder-reader-public`
  for `wordcloud-builder.area51.pp.ua` on Traefik's `websecure` entrypoint, like the sibling
  projects. Its certificate is `cloudflare-origin-ca`, copied into this namespace once:
  `kubectl -n docextractor get secret cloudflare-origin-ca -o json | jq '{apiVersion, kind, type, data, metadata: {name: .metadata.name, namespace: "wordcloud-builder"}}' | kubectl apply -f -`
- **Tunnel:** in the Cloudflare dashboard, add the public hostname to the tunnel with the same
  service as the other published hosts (Traefik over HTTPS). The admin instance only answers on
  the LAN host name, which Cloudflare never sends.
- **Who may open it:** a Cloudflare firewall rule that blocks requests whose referrer is neither the
  SharePoint tenant nor the published hostname itself (the clicks inside the frame). This is
  obscurity, not security: a referrer can be faked. Expression (Security, WAF, Custom rules, Block):
  `(http.host eq "wordcloud-builder.area51.pp.ua" and not starts_with(http.referer, "https://<tenant>.sharepoint.com/") and not starts_with(http.referer, "https://wordcloud-builder.area51.pp.ua/"))`
- **Framing:** set `reader.frameAncestors` to the tenant (`https://<tenant>.sharepoint.com`) so
  only that site can show the page in a frame. Empty, any site can.
- **SharePoint:** add the published hostname to the site's allowed domains for embedding (HTML
  Field Security), then use the Embed web part with the `https://` address.
- **Try it from the LAN:** `kubectl -n wordcloud-builder port-forward svc/wordcloud-builder-reader 8080:80`.

Embedding was dropped on 2026-12-15 (SharePoint blocks the domain). Executives now sign in with
Entra ID on an Azure App Service proxy in front of the public address: `docs/azure-proxy.md`.
