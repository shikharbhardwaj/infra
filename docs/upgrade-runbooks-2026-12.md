# Upgrade runbooks, December 2026

cert-manager 1.21.4 and snapshot-controller 8.7.1 were installed on 2026-12-25.
The other steps are plans. The live state was read on 2026-12-25.
Read the upstream page again before each step, because patch versions move.
**[unverified]** marks a claim that was not confirmed against this setup.

## Order of work

| # | Work | Interruption | Needs |
|---|---|---|---|
| 0 | Make the tenzing control plane stable | - | Blocks 1-6 |
| 1 | Back up (each section lists its items) | None | 0 |
| 2 | cert-manager 1.18.0 -> 1.21.4 (done) | None for served certs | 0 |
| 3 | snapshot-controller (done), remove sealed-secrets | None for running apps | 0 |
| 4 | CloudNativePG 1.22.2 -> 1.30.2 | Each database restarts once | 0, 1 |
| 5 | Barman Cloud Plugin, then CNPG 1.31.0 | Two more restarts | 2, 4 |
| 6 | Immich: VectorChord, then 4.0.1 | About 30 min **[unverified]** | 5 |
| 7 | Omada | Management only, if on a new VM | - |
| 8 | Proxmox 9 on arete | arete guests + all of tenzing | 0, backups |
| 9 | Proxmox 9 on thor | All of tenzing, all DEL storage | 8 is stable |

cert-manager stops at 1.21.4 for the first pass: it is the last release before
the stricter 1.22 webhook, and it is the rollback floor that upstream names for
1.22. Go to 1.22.0 when it has had a patch release, or after step 5.

## 0. Blocker: the tenzing control plane

On 2026-12-25 the API server stopped answering during these checks.
`tenzing-noble-01` (6 GB) did not respond, and `tenzing-noble-03` reported
`etcdserver: no leader`.

- The cluster has **two** etcd members. Two members need both for quorum, so
  the loss of either node stops the whole API. This makes every node restart
  below a full control-plane outage.
- noble-01 had out-of-memory kills on the same day.

Before any cluster upgrade:

1. Bring noble-01 back, and remove load from it or give it more memory. arete
   has 24 GB and had about 10 GB available.
2. Take an etcd snapshot on a server node: `sudo k3s etcd-snapshot save`.
   Copy it and `/var/lib/rancher/k3s/server/token` off the node.
3. Make sure that `kubectl get --raw /readyz` is stable for a day.
4. Decide on a third etcd member. It is the real fix.

Work on one item at a time. Send large `kubectl` queries one by one.

## 1. CloudNativePG 1.22.2 -> 1.31.0

Helm release `cloudnative-pg` in namespace `cloudnative-pg` (chart 0.20.2).

**Path: 1.22.2 -> 1.30.2 (chart 0.29.2) -> 1.31.0 (chart 0.30.0).** Do not go
directly to 1.31. Release 1.31 removes the HTTP fallback for the instance status
port, and Pods made by an operator older than 1.24 still use HTTP. Upstream
allows version jumps, but tells you to read the notes for every minor between.
1.30 supports Kubernetes 1.34-1.36 and 1.31 supports 1.35-1.37. tenzing runs
1.36; the current 1.22 supports only up to 1.28.

What applies here:

- **In-tree `barmanObjectStore` still works in 1.31. It is removed in 1.32**
  (planned for about March 2027). The comments in `postgres-clusters/` and
  edmund's `database.yaml` that say 1.31 are out of date. After 1.32 the operator
  stops managing a cluster that still uses it. Do not go to 1.32 before the
  plugin migration. Affected: `immich`, `nextcloud-prod`, `liftbook-staging`.
- The plugin needs CNPG **1.30 or newer** and cert-manager. This is why it sits
  between the two operator steps.
- Every cluster has one instance, so each operator step restarts every database.
  All of them restart together by default. Set `CLUSTERS_ROLLOUT_DELAY`.
- 1.27+ can stop a primary that cannot reach the API server. It skips clusters
  with `instances: 1` (checked in the 1.30.2 source and the 1.31 docs), so an API
  outage does not stop these databases.
- `smartShutdownTimeout` stays at its stored value (180 s) on existing clusters.
  A restart can therefore wait up to three minutes for open connections.
- 1.31 revokes `CONNECT` from `PUBLIC` on **new** databases only.
- CRDs are templates in the chart and carry `helm.sh/resource-policy: keep`.
  Both target charts render correctly with our `values.yml`.
- PostgreSQL 16, 17 and 18 are all supported by 1.31 (15-19).

Backup. `coder`, `langfuse`, `linkwarden` and `paperless` have no scheduled
backup. Dump all clusters:

```bash
mkdir -p ~/cnpg-dumps && cd ~/cnpg-dumps
kubectl get clusters.postgresql.cnpg.io,scheduledbackups.postgresql.cnpg.io -n cloudnative-pg -o yaml > cnpg.yaml
for c in $(kubectl get clusters.postgresql.cnpg.io -n cloudnative-pg -o jsonpath='{.items[*].metadata.name}'); do
  p=$(kubectl get clusters.postgresql.cnpg.io "$c" -n cloudnative-pg -o jsonpath='{.status.currentPrimary}')
  kubectl exec -n cloudnative-pg "$p" -c postgres -- pg_dumpall -U postgres | gzip > "$c.sql.gz" || echo "FAILED: $c"
done
gzip -t ./*.sql.gz && ls -l
```

Step A, operator to 1.30.2:

```bash
helm repo add cloudnative-pg https://cloudnative-pg.github.io/charts && helm repo update
V=deployment/kubernetes/helm-values/cloudnative-pg/values.yml
helm upgrade cloudnative-pg cloudnative-pg/cloudnative-pg -n cloudnative-pg \
  --version 0.29.2 -f $V --set-string config.data.CLUSTERS_ROLLOUT_DELAY=120
kubectl get clusters.postgresql.cnpg.io -n cloudnative-pg -w
```

Before you continue, all clusters must be healthy, and an on-demand `Backup` of
`immich` and `nextcloud-prod` must complete.

Step B, plugin (cert-manager first, section 2):

```bash
helm install plugin-barman-cloud cloudnative-pg/plugin-barman-cloud \
  -n cloudnative-pg --version 0.9.0
```

It must be in the operator's namespace. For each of the three clusters, make one
commit that does all of this (edmund's `database.yaml` is the pattern):

- Add an `ObjectStore`. Copy `barmanObjectStore` into `spec.configuration`, with
  the same `destinationPath` and `encryption: AES256`. Move `retentionPolicy` to
  `spec.retentionPolicy`.
- Remove `spec.backup` and add `spec.plugins` in the **same** apply. The webhook
  rejects the plugin while the old stanza is there.
- Set `method: plugin` and `pluginConfiguration.name` on the `ScheduledBackup`.

CD deploys on each push to `main`, so merge one cluster at a time. Start with
`liftbook-staging`. Then run a `Backup`, and restore it into a scratch cluster.
`system` images are only necessary for the in-tree method; change them later.

Step C, 1.31.0: repeat step A with `--version 0.30.0`.

Rollback: `helm rollback cloudnative-pg` returns the operator, and restarts the
databases again. Upstream does not document a downgrade across these versions
**[unverified]**. Treat the dumps as the real rollback. The CRDs stay.

## 2. cert-manager 1.18.0 -> 1.22.0

Installed from the **static manifest**, not Helm. Upstream recommends one minor
at a time, with the latest patch: **1.19.6 -> 1.20.5 -> 1.21.4 -> 1.22.0**. Never
install 1.19.0; it can re-issue certificates.

1.18 does not list Kubernetes 1.36. 1.21 supports 1.33-1.36 and 1.22 supports
1.34-1.38.

What applies here: very little. All issuers are namespaced ACME `Issuer`s with a
Cloudflare DNS-01 solver, and no `Certificate` sets `privateKey`, so the ECDSA
default change has no effect. Check before 1.22: no duplicate `dnsNames`, and no
wildcard CNAME delegation for `_acme-challenge` **[DNS side unverified]**.
Do not run this near the first expiry: `nextcloud-prod` ends 2027-01-28 and
renews about 30 days before that.

```bash
kubectl get -A -o yaml issuer,clusterissuer,certificate > cert-manager-backup.yaml
kubectl get secret -A --field-selector type=kubernetes.io/tls -o yaml > tls-secrets.yaml  # private keys: keep out of git
kubectl get secret -n cert-manager -o yaml > cert-manager-secrets.yaml                    # same

for v in v1.19.6 v1.20.5 v1.21.4; do   # later: v1.22.0
  kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/$v/cert-manager.yaml || break
  for d in cert-manager cert-manager-cainjector cert-manager-webhook; do
    kubectl rollout status deploy/$d -n cert-manager --timeout=5m || break 2
  done
  kubectl get certificate -A
done
```

All certificates must stay `True`, with no new `Order`. Test one issue at the
end: `cmctl renew tenzing-dev-cert -n tdarr`.

Interruption: none for traffic; Traefik serves the existing secrets.
Rollback: apply the previous manifest. From 1.22, go back to 1.21.4 or later only.

## 3. sealed-secrets 0.27.1 -> 0.41.2

Helm release `sealed-secrets` in `kube-system`, chart 2.16.1 -> **2.22.0**. No
intermediate version is documented. The project moved: the chart repository is
now `https://bitnami.github.io/sealed-secrets`. Only two SealedSecrets exist and
both belong to tailscale-operator. **If the operator is removed, uninstall
sealed-secrets instead of upgrading it.**

- 0.41.0 heals Secrets that were changed by hand: it puts the sealed value back.
- 0.39 and 0.40 close decryption-oracle problems. This is the reason to upgrade.
- Back up all 27 sealing keys. Without them no SealedSecret can be decrypted.

```bash
kubectl get secret -n kube-system -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml > sealing-keys.yaml  # private: keep out of git
helm repo add sealed-secrets https://bitnami.github.io/sealed-secrets && helm repo update
helm show crds sealed-secrets/sealed-secrets --version 2.22.0 | kubectl apply --server-side --force-conflicts -f -
helm upgrade sealed-secrets sealed-secrets/sealed-secrets -n kube-system \
  --version 2.22.0 --set-string fullnameOverride=sealed-secrets-controller
kubectl get sealedsecret -A
```

Interruption: none; existing Secrets stay. Rollback: `helm rollback sealed-secrets`.
Upgrade the local `kubeseal` too.

## 4. snapshot-controller 6.2.2 -> 8.7.1

Helm release `snapshot-controller` in `kube-system`, Piraeus chart 0.2.4 ->
**5.4.1**. The snapshot CRDs already store `v1`.

- Chart v5 makes the CRDs normal chart resources, with `keepCRDs: false`. **If
  Helm owns the CRDs, `helm uninstall` deletes them, and all snapshots with
  them.** Set `keepCRDs=true`.
- The two VolumeSnapshots (`coder-postgres-snapshot-2024-07-14` and
  `config-vaultwarden-0-snapshot`) use `deletionPolicy: Delete`. Never delete the
  CRDs to repair a failed upgrade.
- The chart enables the group snapshot feature gate and its CRDs. No local
  driver uses it.
- The csi-snapshotter sidecars are v6.3.0 (one release) and v8.2.1 (the other).
  They belong to democratic-csi, and are not changed here.
- The chart default is one replica. Three run now, all on noble-01. One is enough.

```bash
kubectl get crd volumesnapshots.snapshot.storage.k8s.io volumesnapshotcontents.snapshot.storage.k8s.io \
  volumesnapshotclasses.snapshot.storage.k8s.io -o custom-columns=N:.metadata.name,S:.status.storedVersions
kubectl get volumesnapshot,volumesnapshotcontent,volumesnapshotclass -A -o yaml > snapshots.yaml

for c in volumesnapshots volumesnapshotcontents volumesnapshotclasses; do
  kubectl annotate crd $c.snapshot.storage.k8s.io --overwrite \
    meta.helm.sh/release-name=snapshot-controller meta.helm.sh/release-namespace=kube-system
  kubectl label crd $c.snapshot.storage.k8s.io --overwrite app.kubernetes.io/managed-by=Helm
done
helm repo add piraeus-charts https://piraeus.io/helm-charts/ && helm repo update
# The Deployment selector changed in chart 5 and is immutable. Only the controller goes.
kubectl delete deploy snapshot-controller -n kube-system
helm upgrade snapshot-controller piraeus-charts/snapshot-controller -n kube-system \
  --version 5.4.1 --set keepCRDs=true
```

Run `helm upgrade` with `--dry-run=server` first. Test with a new VolumeSnapshot
of a small iSCSI volume, then delete it.

Interruption: only snapshot operations. Rollback: `helm rollback` returns the
controller. Check first that revision 1 does not remove the CRDs
(`helm rollback --dry-run`) **[unverified]**.

## 5. Immich 3.2.0 -> 4.0.1

Argo CD Application `immich`, chart 0.13.2 -> **0.14.0**. The chart ships 4.0.0,
so the image tag must be set for 4.0.1.

**Blocker: VectorChord.** The database uses
`cloudnative-vectorchord:16-0.3.0`. Immich 4 accepts `>=0.4 <2` and does not
start on 0.3. Immich 3.2.0 accepts `>=0.3 <2`, so change the database first,
while Immich 3.2.0 runs. (4.0.1 names this change; the 4.0.0 notes missed it.)

Other changes that apply here:

- Mobile apps on v2 stop working. Update all phones to v3 or v4 **first**.
- The chart sets `IMMICH_CONFIG_MACHINE_LEARNING_URLS`, which overrides the URLs
  in the admin UI.
- The ML service downloads new `v2` models at first start.
- Helmet headers are on by default. Test `photos` through tyr's Traefik; an
  embedded frame on another origin stops working.
- Shared links no longer allow uploads by default. New API passwords and birth
  dates are validated. Check any API client.
- The homepage widget uses the Immich API **[v4 support unverified]**.
- PostgreSQL 19 is optional. Skip it. The upstream `-upgrade` image is for
  Docker Compose, and does not apply to a CNPG cluster.
- `valkey.master.persistence.enabled` in the Application is no longer a chart key.

Step A, VectorChord (after the Barman plugin migration, so that the new image
does not need the barman tools; before it, check that the image has
`barman-cloud-backup`):

1. Dump: use the section 1 loop, and run an on-demand `Backup`.
2. In `postgres-clusters/base/immich/cluster.yml` set
   `imageName: ghcr.io/tensorchord/cloudnative-vectorchord:16.15-1.1.1`. The tag
   exists. `16-0.4.3` is the smaller step. Merge it, and the database restarts.
3. Upstream needs a manual extension update and a reindex:

   ```bash
   kubectl exec -it -n cloudnative-pg immich-1 -c postgres -- psql -d immich \
     -c 'ALTER EXTENSION vector UPDATE' -c 'ALTER EXTENSION vchord UPDATE' \
     -c 'REINDEX INDEX face_index' -c 'REINDEX INDEX clip_index' -c '\dx'
   ```

4. Restart `immich-server`, and test smart search. pgvector must be `>=0.7`.
   Stay here for some days.

Step B, Immich 4: take a new dump. Set `targetRevision` to the 0.14.0 tag and add
`controllers.main.containers.main.image.tag: v4.0.1` under `values`. The live
Application uses `immich-0.13.2` and the file in git has `0.13.2`; keep the
`immich-` form. Then:

```bash
kubectl diff -f deployment/kubernetes/argocd/immich.yml
kubectl apply -f deployment/kubernetes/argocd/immich.yml && argocd app sync immich
kubectl logs -n immich deploy/immich-server -f
```

Rollback: Immich does not support a downgrade after its migrations ran. Set the
old `targetRevision`, and restore the dump from step B into a new database. The
photo files are on the NAS. Take a ZFS snapshot of the library before step B.

## 6. Omada 5.13.30.8 with MongoDB 3.4

VM 106 on arete: Ubuntu 22.04, OpenJDK 8, MongoDB 3.4.24, 2 GB of memory, 538 MB
of data. The newest Linux release is 6.4.0.53.

| Controller | MongoDB | Minimum Java |
|---|---|---|
| older than 5.14.20 | 3.4 - 4.4 | 8 |
| 5.14.20 to before 5.15.20 | 4.4 - 7 | 8 |
| 5.15.20 to before 6.4.0 | 4.4 - 8 | 17 |
| 6.4.0 and later | 4.4 - 8 | 21 |

**In place** needs 3.4 -> 3.6 -> 4.0 -> 4.2 -> 4.4 first. Upstream documents 3.6
and later only, on Ubuntu 20.04, and each stage removes and reinstalls the
controller. Not recommended.

**Recommended: a new VM.** Ubuntu 24.04 (needs 5.15.20 or later), 4 GB of memory,
OpenJDK 21, `jsvc`, MongoDB 8.0 (packages exist for 24.04; CPU type `host`), and
Omada 6.4.

1. Back up in the UI (settings, and the site data), and download the file. The
   `autobackup` directory is empty, so there are **no** automatic backups now.
   Take a `vzdump` of VM 106 too.
2. **Check that 6.4 accepts a 5.13 backup [unverified].** If it does not, use
   5.15.20 or later as a middle step on the new VM.
3. Install:

   ```bash
   sudo apt update && sudo apt install -y openjdk-21-jre-headless jsvc gnupg curl
   curl -fsSL https://pgp.mongodb.com/server-8.0.asc | sudo gpg -o /usr/share/keyrings/mongodb-server-8.0.gpg --dearmor
   echo "deb [ arch=amd64 signed-by=/usr/share/keyrings/mongodb-server-8.0.gpg ] https://repo.mongodb.org/apt/ubuntu noble/mongodb-org/8.0 multiverse" | sudo tee /etc/apt/sources.list.d/mongodb-org-8.0.list
   sudo apt update && sudo apt install -y mongodb-org
   sudo dpkg -i Omada_Network_Application_v6.4.0.*_linux_x64_*.deb
   ```

4. Stop the old VM, give its address to the new VM, and restore the backup.
   Two controllers must not run with the same devices.
5. Move the other service on VM 106 (Nginx Proxy Manager), or keep it there.
   Test `omada-exporter` against the new API.

Interruption: APs, switches and the ER605 keep their configuration while the
controller is off. Portal login and statistics stop. The ER605 WAN policy routes
in `isp-er605-monitoring.md` must still be there after the restore.
Rollback: stop the new VM and start VM 106. Keep it for some weeks. A device
firmware update from the new controller can prevent this, so do none at first.

## 7. Proxmox 8.4 -> 9 on arete and thor

8.4.21 is new enough to start. Proxmox 8 support ended in August 2026. The AMS
cluster already runs 9.2. A mixed cluster is supported during the upgrade.

### `pve8to9 --full`, 2026-12-25

| Node | Result | Finding | Action |
|---|---|---|---|
| arete | **FAIL** | `tailscale.list` uses `bullseye`, the rest `bookworm` | Change it to the same suite |
| thor | **FAIL** | `systemd-boot` meta-package is installed | `apt remove systemd-boot`. The node boots with GRUB (no `proxmox-boot-tool`) |
| thor | WARN | DKMS module `ryzen_smu/0.1.5` | Remove it before the upgrade; it can fail to build on the new kernel |
| both | WARN | Removable GRUB bootloader is not updated | Run the two GRUB commands below |
| both | WARN | No CPU microcode package | Add `non-free-firmware`; install `intel-microcode` (arete), `amd64-microcode` (thor) |
| both | WARN | `pbs-test-server` is not active | Move the backup jobs to a new target, then `pvesm remove pbs-test-server` |
| arete | WARN | Template VM 901 uses the missing storage `vmstore` | Remove VM 901 if it is not wanted |
| both | WARN | Running guests; `tailscale` update waiting | Stop guests; install the update |
| both | NOTICE | LVM autoactivation | Optional for local LVM |

arete also has unused Ceph 17.2 packages and a `ceph-quincy` repository. Remove
them. `pve8to9` found no Ceph configuration.

### Risks

- **thor supplies all DEL storage.** VM 100 (TrueNAS) backs almost every tenzing
  volume, and VM 103 is an etcd member. A thor restart is a full tenzing outage.
- **HBA passthrough.** VM 100 owns an LSI SAS2008 at `0000:26:00`. Upstream
  reports that some passthrough VMs do not start on kernel 6.14 and later. The
  fix is to boot and pin an older kernel. If the PCI address changes, the VM does
  not start; compare `lspci -nn` before and after.
- **TrueNAS apps.** On 2026-12-17 the Apps service on this NAS failed at boot
  because there was no default route. Check it after each start.
- **arete's NIC (I219, `e1000e`).** Kernel 6.8.12-43 caused hardware hangs that
  only a power cycle repaired. The workaround (TSO/GSO/GRO off, EEE off) is now
  in `/etc/network/interfaces` as `post-up` lines, and this boot has 0 hangs in
  7 days. The lines name `eno1`: **if the kernel renames the NIC, both the bridge
  and the workaround fail.** homi has the same NIC family on kernel 7.0 with no
  hangs. If it returns, pin the previous kernel or try `pcie_aspm=off`.
- **thor's bond** uses `enp34s0` (r8169) and `enp37s0d1` (mlx4). A rename breaks
  it too. The `pve-network-interface-pinning` tool ships with PVE 9.
- **No remote console was found for either node.** Somebody must be at the
  machine in Delhi, with a screen and keyboard. The upgrade must not run through
  the GUI console.
- **Backups fail every night now.** All `vzdump` jobs write to `pbs-test-server`,
  which has no reachable server. The only local dump found is VM 100 on thor, from
  2026-08-18. Arrange a target first. thor's root has 34 GB free, which is not
  enough for its guests.
- jellyfin's thin volume is 98 % full. Free space before a backup snapshot.

### Steps for each node, arete first

Leave at least a week between the nodes. The QDevice keeps quorum while one node
is off: check `pvecm status` (3 votes) first, and never stop both.

```bash
# Preparation. Safe on Proxmox 8, does not restart guests.
tar czf /root/pre-pve9-$(hostname).tgz /etc /var/lib/pve-cluster   # then copy it off the node
ip -br link > /root/nics-before; lspci -nn > /root/pci-before; pveversion -v > /root/pkgs-before
sed -i 's/bullseye/bookworm/' /etc/apt/sources.list.d/tailscale.list      # arete
apt remove systemd-boot && dkms remove ryzen_smu/0.1.5 --all              # thor
echo 'grub-efi-amd64 grub2/force_efi_extra_removable boolean true' | debconf-set-selections -v -u
apt update && apt dist-upgrade && apt install --reinstall grub-efi-amd64
pve8to9 --full        # must show 0 failures
```

Back up every guest and test one restore. For thor, stop the consumers before the
storage:

1. `sudo systemctl stop k3s` on noble-03, then on noble-01, and shut down VMs 103
   (thor) and 108 (arete). Stop jellyfin (CT 104); it mounts the NAS.
2. Shut down VM 100 last. Set `onboot 0` on it, to test passthrough by hand.

For arete, shut down CT 104 and VMs 101, 106 and 108. The API server stops,
because noble-01 is an etcd member. VM 101 (orion) is the GitHub runner, so CD
does not run. The Omada controller stops too.

```bash
# In tmux, on the node.
systemctl disable --now systemd-journald-audit.socket
sed -i 's/bookworm/trixie/g' /etc/apt/sources.list /etc/apt/sources.list.d/tailscale.list
rm /etc/apt/sources.list.d/ceph.list /etc/apt/sources.list.d/pve-enterprise.list   # no subscription, no Ceph
sed -i '/download.proxmox.com/d' /etc/apt/sources.list
cat > /etc/apt/sources.list.d/proxmox.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
EOF
apt update && apt policy    # only trixie, no errors
apt dist-upgrade            # stop if it wants to remove proxmox-ve
pve8to9 --full
```

Check that the keyring file in `Signed-By` exists before `apt update`. Keep your
own `/etc/default/grub` (arete has `intel_iommu=on`). Restart at the machine.

After the restart, before you start guests:

```bash
ip -br link | diff /root/nics-before - ; lspci -nn | diff /root/pci-before -
pvecm status; systemctl is-active corosync-qdevice tailscaled prometheus-node-exporter
ethtool -k eno1 | grep -E 'segmentation|generic-receive'; journalctl -k -b | grep -c 'Hardware Unit Hang'   # arete
```

On thor, start VM 100, and check that both pools are `ONLINE` and that Apps is
`RUNNING`. Then start VM 103, VM 108 and CT 104, and set `onboot 1` again. If the
node reports `Manual repair required` for the thin pool, the upstream fix is
`lvconvert --repair pve/data`.

Interruption: 1-2 hours for each node **[estimate]**.
Rollback: there is no in-place downgrade. A bad kernel: boot the old one from the
GRUB menu, then `proxmox-boot-tool kernel pin <version>`. A failed upgrade:
reinstall Proxmox 8, and restore `/etc` and the guests. The TrueNAS data disks are
on the HBA, and are not touched.

## Sources

- CloudNativePG: [upgrades](https://cloudnative-pg.io/docs/current/installation_upgrade/),
  [supported releases](https://cloudnative-pg.io/docs/current/supported_releases/),
  [plugin migration](https://cloudnative-pg.io/plugin-barman-cloud/docs/migration/)
- cert-manager: [upgrading](https://cert-manager.io/docs/installation/upgrade/),
  [supported releases](https://cert-manager.io/docs/releases/)
- Proxmox: [8 to 9](https://pve.proxmox.com/wiki/Upgrade_from_8_to_9)
- Immich: [v4 migration](https://immich.app/blog/v4-migration),
  [own Postgres](https://docs.immich.app/administration/postgres-standalone),
  [chart 0.14.0](https://github.com/immich-app/immich-charts/releases/tag/immich-0.14.0)
- [sealed-secrets notes](https://github.com/bitnami/sealed-secrets/blob/main/RELEASE-NOTES.md),
  [snapshot-controller chart](https://github.com/piraeusdatastore/helm-charts/tree/main/charts/snapshot-controller)
- Omada: [6.4.0 dependencies](https://support.omadanetworks.com/us/document/137223/),
  [MongoDB 3.6 to 4.4](https://support.omadanetworks.com/us/document/24468/),
  [7 to 8 and the version table](https://support.omadanetworks.com/us/document/131164/)
