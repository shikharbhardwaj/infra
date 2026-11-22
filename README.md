# shikharbhardwaj/infra

Repo containing IaC for my homelab machines.

🚧 WIP 🚧

### Preview

![Preview image](/files/assets/images/preview.png)

### Network overview

![Network overview](/docs/diagrams/homelab-network-v3.excalidraw.png)

### Dependencies

#### Python tooling

The `deployment/containers/install` script (and other tooling in this repo)
needs the packages in `requirements.txt`:

```
pip install -r requirements.txt
```

If this hits an "externally-managed-environment" error (PEP 668, common on
newer Debian/Ubuntu-based distros), either add `--break-system-packages` or
use a venv first (`python3 -m venv .venv && source .venv/bin/activate`).

#### bitwarden CLI with local vault

1. Download bitwarden CLI and place it in `PATH`
2. Setup connection to self-hosted

    ```
    bw config server {{ host }}
    ```
3. Login
    ```
    bw login
    ```
4. Add following rc alias to unlock vault when needed
    ```
    alias "bwu"='export BW_SESSION=$(bw unlock --raw)'
    ```

#### Ansible

1. Install pipx: https://pipx.pypa.io/stable/
2. `pipx install --include-deps ansible`
3. Populate ansible inventory in `hosts` file, using the `hosts.example` file as a
template.
4. Test ansible setup by running the following make commands (maintenance upgrades).
    ```
    make update-ubuntu-hosts
    make update-proxmox-hosts
    ```

#### Kubectl access

`make kubeconfig-tenzing` fetches `/etc/rancher/k3s/k3s.yaml` from a k3s server
node (`tenzing-noble-03` by default, `NODE=...` to override) and merges it into
`~/.kube/config` as the `tenzing` context. Re-run it when kubectl starts saying
"the server has asked for the client to provide credentials": the admin client
cert is only valid for a year.

### Host inventory

Canonical list: [deployment/hosts.yml](/deployment/hosts.yml) - update it
first when adding/removing a host, then bring this table in line with it.

| Host | Type | Location | Role | Services |
| ---- | ---- | -------- | ---- | -------- |
| `tenzing` | Kubernetes cluster | DEL (VMs on arete/thor) | Hosts most apps (kustomize/helm, see App inventory below) | See App inventory |
| `tyr` | Oracle Cloud VM | OCI Mumbai | Public-facing utility host | traefik, crafty, uptime-kuma, victoria-metrics, vmagent, vmalert, grafana, corosync-qnetd |
| `gliese` | Windows machine | AMS | Home services host | traefik, actual-budget, replay-hub, ah-invoices, uptime-kuma (being drained to edmund) |
| `mac` | MacBook Pro (M4 Max) | - | Local model node | LM Studio |
| `arete` | Proxmox VE host | DEL | Hypervisor, DEL cluster (`homelab`) | - |
| `thor` | Proxmox VE host | DEL | Hypervisor, DEL cluster (`homelab`) | - |
| `saras` | Proxmox VE host | AMS | Hypervisor, AMS cluster (`lab`) | edmund, truenas-saras |
| `homi` | Proxmox VE host | AMS | Hypervisor, AMS cluster (`lab`) | home-assistant |

AMS = Amsterdam, DEL = Delhi. saras + homi (`lab`) and arete + thor
(`homelab`) are two-node Proxmox clusters sharing one QDevice on tyr as their
third vote - see
[docs/proxmox-qdevice.md](/docs/proxmox-qdevice.md).

Note: gliese overrides traefik's host-side ports (`traefik_http_port`/`traefik_https_port`/`traefik_dashboard_port` in its local `secrets.yml`) since 80/443 are already used by something else on that host.

Note: `mac` has no automated install/CD path (see [deployment/mac/](/deployment/mac/)) — it's
GUI apps and launch agents, applied by hand via `deployment/mac/install.sh`.

### App inventory

TODO: Move all these to ArgoCD.

<details>
    <summary>Kustomize</summary>

| Name | In use? | ArgoCD |
| ---- | ----- | --- |
| [autotrim-pv](/deployment/kubernetes/kustomize/autotrim-pv) | ✅ | ❌ |
| [deluge](/deployment/kubernetes/kustomize/deluge) | ✅ | ❌ |
| [homepage](/deployment/kubernetes/kustomize/homepage) | ✅ | ❌ |
| [kavita](/deployment/kubernetes/kustomize/kavita) | ✅ | ❌ |
| [letsencrypt](/deployment/kubernetes/kustomize/letsencrypt) | ✅ | ❌ |
| [main-ingress](/deployment/kubernetes/kustomize/main-ingress) | ✅ | ❌ |
| [minio](/deployment/kubernetes/kustomize/minio) | ✅ | ❌ |
| [mlflow](/deployment/kubernetes/kustomize/mlflow) | ✅ | ❌ |
| [postgres-mlflow](/deployment/kubernetes/kustomize/postgres-mlflow) | ✅ | ❌ |
| [prowlarr](/deployment/kubernetes/kustomize/prowlarr) | ✅ | ❌ |
| [radarr](/deployment/kubernetes/kustomize/radarr) | ✅ | ❌ |
| [readarr](/deployment/kubernetes/kustomize/readarr) | ✅ | ❌ |
| [sonarr](/deployment/kubernetes/kustomize/sonarr) | ✅ | ❌ |
| [ttyd](/deployment/kubernetes/kustomize/ttyd) | ✅ | ❌ |
| [vaultwarden](/deployment/kubernetes/kustomize/vaultwarden) | ✅ | ❌ |
| [wazuh](/deployment/kubernetes/kustomize/wazuh) | ✅ | ❌ |
| [docker-registry](/deployment/kubernetes/kustomize/docker-registry) | ❌ | ❌ |
| [heimdall](/deployment/kubernetes/kustomize/heimdall) | ❌ | ❌ |
| [home-assistant](/deployment/kubernetes/kustomize/home-assistant) | ❌ | ❌ |
| [csgo-dedicated-server](/deployment/kubernetes/kustomize/csgo-dedicated-server) | ❌ | ❌ |
| [tuya-monitor](/deployment/kubernetes/kustomize/tuya-monitor) | ❌ | ❌ |

</details>

<details>
    <summary>Helm charts</summary>

| Name | In use? | ArgoCD |
| ---- | ----- | --- |
| [autotrim](/deployment/kubernetes/helm-values/autotrim) | ✅ | ✅ |
| [nocodb](/deployment/kubernetes/helm-values/nocodb) | ✅ | ✅ |
| [zero2prod](/deployment/kubernetes/helm-values/zero2prod) | ✅ | ✅ |
| [argo-cd](/deployment/kubernetes/helm-values/argo-cd) | ✅ | ❌ |
| [coder](/deployment/kubernetes/helm-values/coder) | ✅ | ❌ |
| [democratic-csi](/deployment/kubernetes/helm-values/democratic-csi) | ✅ | ❌ |
| [label-studio](/deployment/kubernetes/helm-values/label-studio) | ✅ | ❌ |
| [nextcloud](/deployment/kubernetes/helm-values/nextcloud) | ✅ | ❌ |
| [triton-inference-server](/deployment/kubernetes/helm-values/triton-inference-server) | ✅ | ❌ |
| [prefect](/deployment/kubernetes/helm-values/prefect) | ❌ | ❌ |

</details>