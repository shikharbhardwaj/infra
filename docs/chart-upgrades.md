# Helm chart and container image upgrades

Third-party Helm charts and container images are version-pinned in git. [Renovate](https://docs.renovatebot.com/)
(`renovate.json5` + `.github/workflows/renovate.yml`) watches those pins and
opens a PR when a newer version is published. Renovate only **proposes** — a
human reviews and merges, and for most targets a human also applies the result
to the cluster (see the apply matrix below).

## Why review is mandatory (chart version ≠ app version)

A chart's `version` is independent of the `appVersion` it ships. A chart
*patch* bump can carry an application *major* upgrade with breaking changes.

> Real example: immich chart `0.12.0` → `0.12.1` looked like a patch, but it
> moved Immich itself from **v2.6.3 → v3.0.0** — a major release that dropped
> pgvecto.rs support. See the immich `Application` manifest for how that
> upgrade was vetted (VectorChord already in use, x86-64-v2 CPU, removed env
> vars unused).

So Renovate is configured to **never auto-merge** chart updates, and to label
majors `chart-major-review`. Before merging any chart PR:

1. Read the chart `appVersion` delta (in the PR / the chart `Chart.yaml`).
2. Read the upstream **application** release / migration notes for that
   appVersion range — not just the chart changelog.
3. Verify this cluster meets any new preconditions (DB extensions, CPU
   baseline, removed config keys, storage).
4. If the app runs DB migrations on boot, take an on-demand CNPG backup first
   (`kubectl apply` a `Backup` targeting the cluster).

## What Renovate covers

| Target | Pinned in | Source type |
|---|---|---|
| `immich` | `deployment/kubernetes/argocd/immich.yml` | git-tagged chart (`immich-<semver>`) |
| `nextcloud` | `deployment/kubernetes/argocd/nextcloud.yml` | Helm repo |

Container images are covered too, see [Container images](#container-images).

**Not covered / excluded:**

- `liftbook-staging` — your own app, pinned to a git SHA (that's app CD, not a
  dependency update).
- `tdarr` — vendored wrapper chart, `appVersion: latest` (no upstream pin).
- `helm-values/argo-cd/applications/nextcloud-prod.yaml` — stale, references an
  Application that isn't deployed; ignored in `renovate.json5`.
- `nocodb` — a live Argo app, but its `Application` is **not in git** (see
  drift note below), so Renovate can't see it yet.

## Container images

| Images in | Applied after merge by |
|---|---|
| `deployment/kubernetes/kustomize/**` | `cd.yml`, for apps with a `live` environment |
| `deployment/containers/**/*.container` | `cd-containers.yml` |
| `deployment/talos/edmund/apps/**` | `cd-edmund.yml` |

Unlike the chart PRs, **merging an image PR deploys it**, and the container
restarts. PRs are grouped to keep the count low:

- Minor and patch updates share one PR, and the `lscr.io/linuxserver` media
  apps share another. Each major gets its own PR.
- Apps that own data (databases, Paperless, CouchDB, Vaultwarden, LiteLLM, ...)
  are never grouped, and carry the `stateful-review` label. Back up first: a
  revert does not undo a migration. Their majors open only after a tick in the
  dependency dashboard. The media group has the label too, because those apps
  keep SQLite databases.
- `gluetun` also waits for a tick: its DNS handling has broken deluge before.
- At most 6 PRs are open at once. The rest wait in the dashboard.

Renovate only updates a version tag, so it does nothing for `latest`. Pin a new
app to an exact version. To pin a running `latest` without changing it, find the
version tag whose digest equals the running one (`imageID` in the pod status).

**Not covered:**

- `ghcr.io/shikharbhardwaj/*` — own images, tagged by commit SHA.
- CNPG `imageName` — a Postgres major needs an upgrade procedure, not a tag bump.
- `deployment/talos/edmund/patches` — Talos and the kubelet are upgraded with
  `talosctl`.
- Chart versions in `playbooks/bootstrap-edmund.yml`, and `deployment/truenas`,
  which is applied by hand.
- Kustomize apps marked `deprecated` in `config.json`.

**`AutoUpdate=registry` on a pinned quadlet** no longer moves it to a new
version, because podman only checks the same tag for a new digest. Version
updates then come from Renovate.

## Apply matrix — what happens after a chart PR merges

The pins live in git, but no target closes the GitOps loop on its own. They
need the `Application` object re-applied, because their `Application` points at the *upstream* chart repo (not this infra repo), so changing
`targetRevision` in git doesn't reach the cluster until someone applies it.

| Target | After merge to `main` |
|---|---|
| `immich`, `nextcloud` | **Manual.** `kubectl apply -f <the Application yml>` then `argocd app sync <name>` (no automated syncPolicy). |
| `nocodb` (once imported) | Manual apply of the Application; its auto-sync is off while the app is hibernated. |

### Closing the loop (optional, removes the manual apply)

To make immich/nextcloud/nocodb hands-off, add an
**app-of-apps**: a root Argo `Application` that watches
`deployment/kubernetes/argocd/**` in this infra repo with `automated` sync, so
merging a `targetRevision` bump auto-applies the child Application. (Alternative:
a step in `cd.yml` that `kubectl apply`s `deployment/kubernetes/argocd/*.yml` on
push to `main`.) Not yet wired up — the Applications are currently hand-applied.

## Drift: Argo Applications that live only in the cluster

`immich` (now fixed), `nocodb`, and `liftbook-staging`
were all applied to the cluster by hand and are **not** all mirrored in git.
The `argocd/` manifests that *are* in git are not wired into CD
(`deployment/automation/list-live-targets.py` only picks up kustomize dirs with
a live `config.json`) — they're applied by hand, same as the upstream nextcloud
precedent. Import the remaining live Applications into `argocd/` (as immich was)
to bring them under Renovate + review, and to enable the app-of-apps above.

## Setup / operation

- **Secret:** the workflow needs `RENOVATE_TOKEN` — a fine-grained PAT scoped to
  this repo with **Contents: read/write**, **Pull requests: read/write**, and
  **Issues: read/write** (the `:dependencyDashboard` issue and PR label writes
  both need Issues access). (The default `GITHUB_TOKEN` is avoided so
  Renovate's PRs can trigger `ci.yml`.)
- **Cadence:** scheduled weekly (Mon 02:00 IST, a buffer before the PR window
  below); PRs are also gated to a Monday-morning window in `renovate.json5`.
- **Manual run / first test:** `Actions → renovate → Run workflow`, with
  **Dry run** checked to see what it *would* do without opening PRs.
- **Backlog:** Renovate maintains a "Dependency Dashboard" issue listing every
  pending update.
