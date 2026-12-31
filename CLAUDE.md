# infra

Homelab IaC. Four app-hosting hosts, four different deployment mechanisms
(plus arete/thor - the two-node Proxmox cluster `homelab` underneath
tenzing's k3s nodes and a few other VMs - and saras/homi, a separate two-node
Proxmox cluster `lab`;
all ansible-managed for OS updates only, no app deployment mechanism of
their own; see `deployment/hosts.yml` for the full physical/VM host
inventory, including each host's `location`):

**Locations:** arete, thor (and so tenzing) are in **DEL**; saras, homi,
gliese (and saras's VM, truenas-saras) are in **AMS**; tyr is OCI
**Mumbai**. "Same LAN" only holds within a location.

- **tenzing** — Kubernetes cluster (k3s). Hosts most apps via kustomize/Helm
  under `deployment/kubernetes/`. CD via `cd.yml` (self-hosted runner ->
  `deployment/automation/deploy.sh` -> `kubectl`), unconditional on every
  push to `main`. TODO in README: migrate to ArgoCD.
  `tenzing-noble-03` (on thor) is the only control-plane/etcd node, and
  `tenzing-noble-01` (on arete) is an agent. Two etcd members lost quorum
  whenever either one died, and thor already has all the storage, so a second
  member added no safety. etcd snapshots exist only on noble-03's disk.
  Never run `k3s-uninstall.sh`/`k3s-killall.sh` with NAS shares mounted:
  uninstall runs `rm -rf /var/lib/kubelet` even if an unmount failed, which
  deletes the NAS data. Drain the node, stop k3s, and check that
  `grep /var/lib/kubelet /proc/mounts` shows no NFS or iSCSI mount first.
- **tyr** — Oracle Cloud VM (Linux). Runs traefik, crafty, uptime-kuma, and
  `external-routes` (see below) via podman quadlets + `systemd --user`.
  Standard traefik ports (80/443/8080). Also hosts the fleet's monitoring
  stack (VictoriaMetrics + vmagent + Grafana) - see "Hardware/sensor
  monitoring" below.
- **gliese** — Windows machine. Podman actually runs inside **WSL2**, and
  Tailscale is installed *inside that WSL2 distro directly* (not just the
  Windows host) - that's what makes Tailscale SSH land you in the right
  place. Runs traefik, actual-budget, replay-hub, ah-invoices,
  litellm. Non-standard
  traefik ports (8080/8043/8081 for http/https/dashboard) since 80/443 are
  already taken by something else on that host.
- **kepler** — Debian 13 VM 120 on homi, a general rootless podman quadlet
  host deployed exactly like tyr/gliese (`make configure-container-host`, user
  `debian`).
  Home of `saras-kvm` (`spike/saras-kvm`), the browser console for the RTL8117
  KVM of saras. It must keep its session open: the BIOS sees the remote
  keyboard only if a session exists before the restart. It never retries a
  rejected controller login, because that could lock the controller.
- **mac** — MacBook Pro (M4 Max). No CD, no automated install - GUI apps
  (LM Studio, Obsidian) and launch agents applied by hand via
  `deployment/mac/install.sh`. See "AI stack" below.

## Container deployment (tyr/gliese)

`deployment/containers/install` is the whole mechanism: for each directory
under `deployment/containers/` listed for the current host in
`inventory.yml`, it substitutes `{{ var }}` placeholders (from a **local,
gitignored** `secrets.yml`) into every file, symlinks `*.container` quadlet
files into `~/.config/containers/systemd/`, and reloads systemd.

- `secrets.yml` lives at `~/infra/deployment/containers/secrets.yml` on each
  host (i.e. inside the git checkout, next to `install`) - that's the path
  `install` reads by default when run from that directory. It is **not**
  shared between hosts and has no fixed schema beyond "whatever `{{ vars }}`
  the containers that host installs actually reference."
- `secrets.example.yml` is the documented list of all placeholders used
  anywhere in the repo - `deployment/automation/validate-container-configs.py`
  (wired into `ci.yml`) fails the build if a `{{ var }}` is used without a
  matching key there, or if a `Secret=` directive doesn't match a
  container's `config.yml` `podman_secrets`, or if `inventory.yml`
  references a container directory that doesn't exist.
- CD is `.github/workflows/cd-containers.yml`: a self-hosted runner (on the
  Tailscale tailnet) SSHes into each host, `git pull --ff-only`, runs
  `./install --inventory inventory.yml --restart`. `--restart` is
  **change-scoped**: `install` renders every file but only `systemctl restart`s
  a container whose rendered output (or one of its podman secrets) actually
  changed vs what's already on disk - so a push that only touches, say, a
  Grafana dashboard no longer recycles traefik and every other container, which
  used to cause a fleet-wide uptime dip on *every* push. Secret changes are
  detected via a sidecar sha256 in `~/.config/containers/systemd/.secret-digests/`
  (podman never exposes a secret's value to diff against). Use `--restart-all`
  to force-recycle everything (recovery, or to pick up an image update). Auth is via **Tailscale
  SSH** (tailnet ACLs, not a keypair) - the ACL's `ssh` rule for the runner
  must use `"action": "accept"`, not the default `"check"`, or CI hangs
  waiting for an interactive browser re-auth that can never happen
  headlessly.
- **CI (`ci.yml`) and CD (`cd-containers.yml`) are independent workflows** -
  a CI failure does not block CD. This has already caused one bad deploy.

## Hard-won gotchas

- **Podman Quadlet `Label=` values containing spaces get silently
  word-split/truncated** unless the entire `key=value` is wrapped in
  quotes: `Label="traefik.http.routers.x.rule=Host(\`a\`) || Host(\`b\`)"`.
  Nothing validates this - the source file and the rendered file both look
  correct; only `podman inspect <name> --format '{{.Config.Labels}}'` on the
  actual running container reveals the truncation. Any label value with a
  space (dual-host `||` rules, anything with quotes) needs this.
- **Traefik's docker/podman label provider does not support
  `serversTransports` at all.** Confirmed via `curl
  localhost:8080/api/rawdata` - the top level only has `routers`,
  `middlewares`, `services`, no `serversTransports` key, no matter how the
  labels are written. Any serversTransport (e.g. `insecureSkipVerify` for a
  self-signed backend) has to stay in a file-provider YAML
  (`traefik/transports.yml`, static/host-agnostic, no secrets, safe to ship
  everywhere) referenced as `sometransport@file`, not `@docker`.
- **`install` only creates directories that exist in the git source tree.**
  A `Volume=%h/containers/X/somedir:...:Z` bind mount needs a real
  `X/somedir/` in git (with an `empty-file-so-git-tracks-this-dir.txt`,
  since git doesn't track empty dirs) or the container crash-loops on the
  target host with `statfs: no such file or directory`. This took down
  tyr's traefik in production once.
- **A missing `{{ var }}` in `secrets.yml` used to fail silently** - `install`
  would log a warning and write the raw `{{ var }}` text into the rendered
  config, which then failed much later with a misleading error (e.g.
  systemd `Unit not found` when quadlet couldn't parse a resulting
  `PublishPort={{ x }}:80`). `install` now has a pre-flight scan
  (`find_missing_placeholders`) that fails loudly, listing exactly which
  secrets are missing per container, before touching any file. Trust this -
  but it does *not* catch the missing-bind-mount-directory issue above,
  that's a different failure class.
- **`.lan` / `.local` domains can never get a publicly-trusted cert** - CAs
  are contractually barred from issuing for non-ICANN TLDs, and `.local` is
  separately blocklisted (reserved for mDNS). If a host needs dual local +
  public routing with a real cert on both, use a real subdomain with a
  private-network DNS record (e.g. `gliese.home.<domain>` -> LAN IP) instead
  of `gliese.lan` - DNS-01 challenges only need DNS control, not public
  reachability, so the existing Cloudflare DNS-01 setup here handles it with
  zero new infrastructure.
- **`main` has branch protection requiring PRs, but admin pushes silently
  bypass it** (`remote: Bypassed rule violations for refs/heads/main`).
  Direct pushes to `main` have been the norm in practice so far.

## external-routes

`deployment/containers/external-routes/` is a placeholder podman container
(alpine, `sleep infinity`) that exists purely to carry Traefik labels for
backends that aren't podman containers on the host at all: phoenix (Proxmox
on thor, via tailscale), media (Jellyfin, via tailscale), photos/speedtest/
drive (apps on the tenzing k8s cluster). It's listed only in tyr's
`inventory.yml` entry, which is *why* it's host-scoped correctly - Traefik's
docker provider only ever sees labels from containers on its own host's
podman socket, so gliese's traefik never discovers these routes. This
replaced a shared `dynamic.yml` (file provider) that used to be mounted on
every host running traefik, which caused gliese to try (and fail) to issue
ACME certs for routes it had no business serving.

## Hardware/sensor monitoring

Replaces an earlier netdata-based attempt (its Windows agent turned out to
be paid-only, and the cloud-upsell posture was unwelcome). **VictoriaMetrics
+ vmagent + Grafana run on tyr** (`deployment/containers/victoria-metrics`,
`vmagent`, `grafana`), deliberately outside every system being monitored -
not on the k8s cluster, so it survives tenzing being down and doesn't mix
observability with the workloads it's watching.

- **Sources**: `node_exporter` (free, unrestricted) on arete/thor/saras/tyr,
  installed via `playbooks/configure-node-exporter.yml` /
  `make configure-node-exporter` (ansible, `node_exporter_hosts` group in
  `hosts.example`). For full sensor coverage beyond node_exporter's
  defaults, run `apt install lm-sensors` and `sensors-detect --auto` once
  per host by hand first - interactive/hardware-specific, not something to
  blindly automate.
- **gliese** isn't ansible-managed (Windows/WSL2, and WSL2 has no hardware
  access anyway) - set up by hand instead, two independent sources, two
  scrape jobs:
  - `windows_exporter` (port 9182) for OS-level metrics.
  - **LibreHardwareMonitor's own built-in web server** (port 8085 by
    default, enabled via Options -> Remote Web Server) for real sensor
    data - it has a native Prometheus `/metrics` endpoint (merged upstream
    Oct 2025), so no bridge/exporter tool is needed at all. (An earlier
    attempt used a community tool, `lhm_exporter`, that bridged LHM's WMI
    namespace into windows_exporter's textfile collector - unnecessary
    complexity once LHM's native endpoint was found; don't reintroduce it.)
  - Either way, LHM must be **running elevated (Administrator)** for
    temperature/voltage sensors specifically to read at all - load/clock
    work unelevated, temps don't. If temps are still blank while elevated,
    check Windows Security -> Core Isolation -> Memory Integrity, which is
    known to block the sensor driver LHM depends on.
- **vmagent** (`deployment/containers/vmagent/scrape.yml`) scrapes all
  hosts over **Tailscale IPs** (`{{ arete_tailscale_ip }}`, etc.) - not raw
  LAN IPs, since not every host is confirmed to share a LAN with tyr - the
  same pattern `external-routes` already uses for `thor_tailscale_ip`.
  tyr's own node_exporter is scraped over its tailscale IP too, same as
  everyone else - a container can't reach the host it runs on via
  `localhost` (its `tyr_tailscale_ip` secret must be the real tailnet IP,
  **not** `127.0.0.1` - that resolves to the vmagent container itself and
  the scrape silently fails). Every job also sets a static `host` label -
  see the normalization notes below. **Plain Tailscale MagicDNS hostnames were tried first and
  don't work here** - confirmed by direct testing on tyr: podman's
  netavark backend overrides any `DNS=`/`--dns` setting with the `web`
  network's own built-in DNS (aardvark-dns) regardless, and even bypassing
  that, Tailscale's quad-100 resolver (`100.100.100.100`) returns SERVFAIL
  from inside a container's network namespace - it's designed for
  same-netns access on the host, not routed/NAT'd container traffic.
  Don't reintroduce that path without a genuinely different mechanism
  (e.g. `Network=host`) backing it.
- **victoria-metrics** has no traefik route - internal only, reached by
  vmagent/Grafana via the container name over the shared podman network
  (same as litellm/litellm-db on gliese). Retention (`-retentionPeriod`) is set
  conservatively for tyr's disk; VictoriaMetrics is far more
  storage-efficient than netdata's dbengine was, so this should be a small
  fraction of what netdata needed for the same fleet.
- **Grafana is exposed publicly** through tyr's traefik
  (`grafana.{{ oci_parent_host }}`), unlike netdata's dashboard - Grafana
  has its own login, so there's no bare/unauthenticated surface and no new
  auth mechanism needed. Both the datasource and the dashboards are
  provisioned as code (see below).
- **Dashboards are provisioned from git**, not clicked together in the UI.
  `grafana/provisioning/dashboards/` has a file provider + two dashboards
  (`json/fleet-overview.json`, `json/node-overview.json`). The committed
  artifacts are the JSON themselves (initially machine-generated for
  consistency, but hand-editable). Iterate in the UI, then export
  (`Share -> Export -> Save to file`) back into `json/` -
  `allowUiUpdates:false` keeps the UI read-only so git stays the source of
  truth. The datasource is referenced by a stable
  `uid: victoriametrics` (set in the datasource YAML) so the JSON isn't tied
  to a random per-instance uid.
- **Grafana legend syntax `{{label}}` collides with `install`'s
  `{{ secret }}` templating.** A provisioned dashboard's `legendFormat:
  "{{host}}"` would otherwise trip the missing-secret pre-flight (or get
  blanked). Fix: `grafana/config.yml` has a `render_exclude:` glob
  (`provisioning/dashboards/json/*.json`) that tells `install` to copy those
  files verbatim - no substitution. `install` and
  `validate-container-configs.py` both honor it. Any future config carrying
  foreign `{{ }}` templating (Alertmanager/Prometheus templates) should use
  the same escape hatch.
- **vmalert** (`deployment/containers/vmalert/`) is the normalization layer.
  node_exporter, windows_exporter and LHM expose completely different metric
  names; vmalert's recording rules (`rules.yml`) collapse them into ONE
  `node:*` namespace keyed by a `host` label (e.g.
  `node:cpu_utilization:ratio`, `node:fs_utilization:ratio`,
  `node:temperature_max:celsius`) - two rules per metric writing the same
  `record:` name, one from each exporter family, never colliding because
  they emit different `host` values. The dashboards query only these
  normalized metrics, so a single panel plots the whole mixed-OS fleet.
  vmalert reads raw metrics from victoria-metrics and remote-writes the
  results back into it (internal, over the `web` network, no traefik route).
  Saturation is best-effort cross-platform (Linux PSI vs Windows
  processor-queue-length); utilization/errors are cleanly normalized.
- **The `host` label is load-bearing** and is set in
  `vmagent/scrape.yml` as a static per-target label (not via relabeling), so
  gliese's two jobs (`gliese` windows_exporter + `gliese-lhm`) both collapse
  to `host=gliese`. `honor_labels` is false, so this static label wins over
  any `host` an exporter sets itself (LHM reports `host=GLIESE` - our label
  normalizes the casing; theirs survives as `exported_host`). The `$node`
  picker on the node dashboard is `label_values(up, host)`.
- **MetricsQL `{__name__=~"..."}` regexes work fine** (used for LHM temps,
  `lhm_.+_temperature_celsius`) - if one ever appears to return nothing when
  the exact name has data, suspect your test transport, not VM: form-encoded
  POST (`wget --post-data`) mangles `+` to a space. URL-encode GET queries.
- Watch tyr's memory headroom now that four monitoring containers
  (victoria-metrics, vmagent, vmalert, grafana) join traefik/crafty/
  uptime-kuma on that small OCI instance.

## Proxmox clusters + QDevice (AMS `lab`, DEL `homelab`)

Two two-node Proxmox clusters - AMS `lab` (homi + saras) and DEL `homelab`
(arete + thor) - share **one corosync-qnetd on tyr** as their third vote, via
`make configure-qdevice` (`LIMIT=pve_cluster_del,qnetd_hosts` for one
cluster). See `docs/proxmox-qdevice.md`.

- qnetd tells clusters apart by `cluster_name`, so names must stay unique.
  Each cluster is an inventory group `pve_cluster_<site>` (children of
  `pve_qdevice_clusters`) that must list exactly the nodes in its
  corosync.conf - the playbook asserts this. `homelab` carried a dead third
  node (perseus) in its nodelist until 2026-11-22 (`pvecm delnode`d; its
  `/etc/pve/nodes/perseus` is archived in `/root/` on arete), which made
  losing either live node lose quorum.
- The playbook copies the qdevice certs itself instead of running
  `pvecm qdevice setup`: pvecm needs root SSH from a node to the qnetd host,
  and tyr doesn't allow that. The corosync.conf it writes matches pvecm's, so
  `pvecm qdevice remove` still works.
- Nodes reach qnetd on **tyr's tailscale IP** (port 5403, not opened
  publicly), so every member must be on the tailnet. The Mumbai latency is
  fine; only corosync's own node-to-node link is latency-sensitive.
- The qdevice only provides quorum. HA failover of home-assistant (VM 101 on
  homi) also needs its disk on saras, and both nodes are `local-lvm` only.
  Replication is ZFS-only.

## saras built-in KVM (RTL8117)

The board's RTL8117 gives picture, keyboard, mouse and power control of saras
over the network, and none of it needs the OS of saras. The way in is the
`saras-kvm` console on kepler (`spike/saras-kvm`, see its README). ASUS
Control Center Express does nothing that the console cannot, and `winacce`
(VM 121 on homi) is kept only as a spare for a firmware update or the Trust
Zone.

- The controller is at 10.42.205.243 (DHCP reservation), on the port that
  Linux calls `nic0`. It needs firmware 0114, BIOS Advanced -> RTL8117
  setting -> KVM Display Mode = Remote Multi-Display, and
  `make configure-saras-power configure-saras-kvm`.
- Without that second playbook the keyboard stays dead under Linux. The MSI
  interrupts of the controller's USB port never arrive, so Linux never sees
  the keyboard that every new session plugs in again.
- The controller serves one KVM session. The console holds it open, which is
  also why the BIOS has a keyboard: the BIOS finds only one that is already
  there before the restart.
- The mouse is off by default. Nothing reads a mouse on a Linux text console,
  and one unread mouse report blocks every key behind it.
- Power goes over the vendor API on port 443, never over WS-Management on
  623, which answers the power classes but does not act on them. `power_on_pc`
  is a short press of the power button, so it also shuts a running machine
  down, cleanly.
- The controller leaves the network whenever saras is off, so nothing starts
  the machine remotely except a Wake-on-LAN packet to `nic1`.
- The controller password must have 8-15 letters and digits. A 24-character
  one, set through the API, was accepted and then locked us out, probably
  because of its length. Only the LAN_PWD jumper on the board cleared it.
- Ctrl and Alt can stay pressed in the controller: press each once.

## ISP / ER605 monitoring

Alerts when either home WAN (dual-WAN ER605) goes down. blackbox_exporter on
arete pings IPs that **ER605 policy routing pins to one WAN each, with backup
off**. Without those routes, a single-WAN outage goes unnoticed. vmagent job
`isp-wan` -> `isp:wan_up{wan}` / `isp:internet_up` (keep its `or on() vector(0)`:
when both WANs are down the probes go absent, not 0). See
`docs/isp-er605-monitoring.md`.

## AI stack (Obsidian + LiteLLM + MCP)

Personal RAG/assistant stack over an Obsidian vault. Load-bearing pieces:

- **`litellm`** (`deployment/containers/litellm/`) runs on **gliese** as a podman quadlet, at
  `litellm.gliese.<parent_host>` - the single OpenAI-compatible endpoint everything else talks to.
  Its Postgres is the `litellm-db` quadlet next to it (no backup job in this repo). Model list lives in
  `litellm-config.yaml` (mounted as `/app/config.yaml` - not to be confused with the container's
  own `config.yml` metadata for `podman_secrets`): `local-saras` + `local-saras-embed` + `local-saras-image(-qwen)` (the `llm`
  VM, below), `local-mac` (LM Studio on the mac, reached over Tailscale; the fallback for
  `local-saras`) and `openrouter-frontier` (cloud, non-sensitive only, never in a fallback). Image
  is pinned; bumping it runs prisma migrations against the DB on start.
- **`llm`** (VM 220 on saras, `deployment/llm/saras/`, `make configure-llm-host`) serves the
  vault chat (Qwen3.5-9B) and embeddings (Qwen3-Embedding-0.6B) through llama-swap +
  llama.cpp on the RTX 3060, tailnet only (ufw). Both models stay loaded, for a fast first
  token, except that an image request (FLUX.3 Klein or Qwen-Image-2.1, stable-diffusion.cpp) swaps the chat
  model out until the next chat. The VM owns the GPU by passthrough and must run whenever saras does: a GPU with no
  driver (unbound, or on vfio-pci with its VM stopped) idles ~18 W higher. After any CUDA
  app the GPU idles at ~13 W in P8 instead of ~8.6 W until the driver reloads. Benchmarks
  and the model choice are in its README; scale-to-zero (host S3 + a WoL gate on homi) was
  designed and measured, then parked.
- **mac is model-serving only, for now.** `deployment/mac/` holds just a launch agent to keep
  LM Studio's server up, plus documented (not templated - plugin `data.json` is generated
  state) Obsidian plugin settings. No MCP servers run there.
- **`obsidian-sync-mcp`** (`deployment/containers/obsidian-sync-mcp/`) also runs on **gliese**
  as a podman quadlet - the agent that actually reads/writes the vault. It talks to
  `obsidian-couchdb` (the existing LiveSync backend on **tenzing**, see
  `deployment/kubernetes/kustomize/obsidian-couchdb`) over HTTPS via `{{ tenzing_host }}`,
  *not* the vault filesystem. The vault syncs across multiple devices via Self-hosted
  LiveSync, so a raw filesystem MCP on any one device would race LiveSync's own change
  tracking and only see that device's copy; going through CouchDB directly is the only way
  that's both device-independent and LiveSync-safe. Obsidian Copilot (wherever it's running)
  points at its `/mcp` endpoint as a remote HTTP MCP server, not a local `npx` spawn - see
  `deployment/mac/obsidian/plugin-settings.md`. Apple Reminders/Calendar MCP is deferred
  alongside this (EventKit-based, can only run on the mac, and mac is model-only for now).
- **No mirrored-networking/portproxy setup was needed.** The original design for this kind of
  stack assumes Tailscale on the Windows host + WSL2 mirrored networking so the host's LAN can
  reach a WSL2-bound port. gliese's WSL2 is already a tailnet member (see above), so anything
  on the tailnet - the mac, and eventually `luna` - reaches services bound there directly via
  its tailnet IP. Don't reintroduce that plumbing without a reason.
- **Privacy rule is enforced client-side, not in LiteLLM.** LiteLLM's router only sees the
  final prompt, not which vault notes were injected into it as RAG context, so it can't route
  on sensitivity itself. Obsidian Copilot's vault-chat mode and its embeddings are pinned to
  `local-saras` (chat may fall back to `local-mac`); only a
  separate, explicitly-non-vault chat mode may use `openrouter-frontier`. See
  `deployment/mac/obsidian/plugin-settings.md`.
- **`luna` (the gaming PC, RTX 5070 Ti) is deferred** - not a tracked host yet. It's the
  intended home for a real local inference server (vLLM), still undecided whether that runs as
  a bare WSL2 systemd service or a podman quadlet (GPU passthrough into podman-in-WSL2 is a
  less-proven path than a native WSL2 CUDA process). When it lands, add a model entry to
  `litellm`'s `litellm-config.yaml` and extend the local fallback chain (`luna` -> saras -> mac,
  never cloud) - the spot is already marked with a `TODO(luna)` comment there.

## Kubernetes storage and backups (tenzing)

- **TrueNAS 26 removes the REST API.** tenzing's democratic-csi
  (`freenas-api-*` drivers) uses REST - don't upgrade tenzing's TrueNAS to
  26 until democratic-csi ships WebSocket support (upstream issue #509) or
  tenzing moves to TrueNAS's own truenas-csi (WebSocket).
- **CNPG backs up via the Barman Cloud Plugin** (Helm release
  `plugin-barman-cloud`, installed by hand next to the operator), never the
  in-tree `barmanObjectStore`, which goes away in 1.32. A `Backup` needs
  `method: plugin`; the default is still the old method. If archiving fails,
  WAL fills the database volume, so don't go below 5Gi.
- A working example of truenas-csi is in git history, from the decommissioned
  edmund (Talos) host: `git show ec0ce15:deployment/talos/edmund/csi/values.yaml`.

## Known outstanding issues

- gliese's `cf_dns_api_token` is malformed or lacks Cloudflare zone access
  (`Invalid format for Authorization header`, `failed to find zone
  <domain>`). Traefik falls back to a self-signed cert there - routing
  works, but browsers show a cert warning. Needs a regenerated token from
  the Cloudflare dashboard, updated in gliese's local `secrets.yml`.

## Useful verification commands

```bash
# Dry-run install without restarting anything live
cd deployment/containers && ./install --inventory inventory.yml

# What Traefik actually resolved (not what the label file says)
curl -s http://127.0.0.1:8080/api/http/routers/<name>@docker
curl -s http://127.0.0.1:8080/api/rawdata | python3 -m json.tool

# What labels actually landed on the running container
podman inspect <name> --format '{{range $k, $v := .Config.Labels}}{{$k}}={{$v}}
{{end}}'
```
