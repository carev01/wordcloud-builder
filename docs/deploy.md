# Deployment: k3s, namespace `wordcloud-builder`

Deployed on 2026-12-14. The collection runs in the cluster; nothing needs the workstation.

## What runs where

| Piece | Kubernetes object | Notes |
| --- | --- | --- |
| Database | StatefulSet `wordcloud-builder-postgres` (PostgreSQL 16, 5 Gi volume, default storage class) | Password in Secret `wordcloud-builder-secrets`, created by hand, not in git |
| Collection | CronJob `wordcloud-builder-collect`, **suspended** | Runs `cwc collect`: discovery, then scraping. An init container runs the migrations. |
| Analysis | CronJob `wordcloud-builder-analyze`, **suspended** | Runs `cwc analyze`: cleans and tokenizes new or changed documents, then counts terms. Reads only the database. First full pass about 15 minutes. |
| Settings | ConfigMap `wordcloud-builder-config` | `FIRECRAWL_URL=http://firecrawl-firecrawl-api.firecrawl.svc:3002` (the service, not the ingress) |
| Image | `ghcr.io/carev01/wordcloud-builder:latest` | Built by GitHub Actions on every push to `main`; public, so no pull secret |

There is no web app or ingress yet; that is Phase 4.

## Pipeline

`.github/workflows/ci.yml` on every push and pull request: all tests on SQLite, the database tests on
PostgreSQL 16, `helm lint`. On `main` and on `v*` tags it then builds the image and pushes
`latest`, `sha-<commit>` and the tag name to ghcr.io. The workflow does not deploy; the cluster is
not reachable from GitHub.

## Commands

```bash
NS=wordcloud-builder

# Start a collection by hand (the schedule is suspended)
kubectl -n $NS create job --from=cronjob/wordcloud-builder-collect collect-$(date +%m%d-%H%M)

# Run the analysis by hand (after a collection)
kubectl -n $NS create job --from=cronjob/wordcloud-builder-analyze analyze-$(date +%m%d-%H%M)

# Follow it: a progress line per vendor every minute
kubectl -n $NS logs -f job/<job-name> -c collect

# Stop it. The run is marked interrupted and the next job resumes it.
kubectl -n $NS delete job <job-name>

# Any other cwc command (status, inventory, sample, pause, retry-failed, terms --distinctive ...)
kubectl -n $NS create job --from=cronjob/wordcloud-builder-collect tmp-status --dry-run=client -o json \
  | jq '.spec.template.spec.containers[0].args=["status"]' | kubectl -n $NS apply -f -

# Upgrade after a chart change
helm upgrade --install wordcloud-builder deploy/helm/wordcloud-builder -n $NS \
  -f deploy/helm/wordcloud-builder/values-homelab.yaml

# First install only
kubectl create namespace $NS
kubectl -n $NS create secret generic wordcloud-builder-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)"
```

## How a collection behaves in the cluster

- **One pod at a time.** `concurrencyPolicy: Forbid`, and the pacing of 1 request per 2 seconds per
  domain lives inside that one process. Do not run two collection jobs side by side.
- **Restarts resume.** `cwc collect` exits non-zero while a run is unfinished, the pod restarts
  (`restartPolicy: OnFailure`, up to 6 times) and carries on from the database. If a run is
  unfinished, discovery is skipped.
- **Firecrawl down** pauses the run; the restarted pod resumes it when Firecrawl answers again.
- **Paused by hand** (`cwc pause`) stays paused until `cwc resume`.
- **Deadline:** 6 hours per job.

## To enable the weekly schedule

Set `collect.suspend: false` in `values-homelab.yaml` and upgrade. The default schedule is Mondays
06:00 UTC. Until Phase 5 (incremental refresh) a scheduled run only fetches URLs that have no
document yet, so it picks up new pages and posts but does not re-check changed ones.

## Known gaps

- No backup of the PostgreSQL volume (vendorkb has a Kasten policy that could be copied).
- `playwright-service` is unused; the plain HTTP engine needs no browser.
- The local SQLite database from the trial runs (`data/cwc.sqlite3`, 137 documents) was not copied
  to the cluster; the cluster collection starts from zero.
