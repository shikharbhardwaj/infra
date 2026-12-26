# Upgrade runbooks, December 2026

Done on 2026-12-25 and 26: the single control plane, cert-manager 1.21.4,
snapshot-controller 8.7.1, the removal of sealed-secrets, CloudNativePG 1.30.2 with
the Barman plugin, Omada 6.3, and Proxmox 9.3 on arete and thor. Still open: CNPG
1.31, Immich 4, cert-manager 1.22, Omada 6.4, and the Proxmox 7.0 kernel.
Read the upstream page again before each step, because patch versions move.
**[unverified]** marks a claim that was not confirmed against this setup.

## Order of work

| # | Work | Interruption | Needs |
|---|---|---|---|
| 0 | Make the tenzing control plane stable (done) | - | - |
| 1 | Back up (each section lists its items) | None | 0 |
| 2 | cert-manager 1.18.0 -> 1.21.4 (done) | None for served certs | 0 |
| 3 | snapshot-controller, remove sealed-secrets (done) | None for running apps | 0 |
| 4 | CloudNativePG 1.22.2 -> 1.30.2 (done) | Each database restarts once | 0, 1 |
| 5 | Barman Cloud Plugin (done), then CNPG 1.31.0 | One more restart | 2, 4 |
| 6 | Immich: VectorChord, then 4.0.1 | About 30 min **[unverified]** | 5 |
| 7 | Omada 6.4 (6.3 done) | Management only | - |
| 8 | Proxmox 9 on arete, then thor (done) | - | - |
| 9 | Kernel 7.0 on arete | arete guests + noble-01's pods | 8 is stable |
| 10 | Kernel 7.0 on thor | All of tenzing, all DEL storage | 9, a person at thor |

cert-manager stops at 1.21.4 for the first pass: it is the last release before
the stricter 1.22 webhook, and it is the rollback floor that upstream names for
1.22. Go to 1.22.0 when it has had a patch release, or after step 5.

## 0. The tenzing control plane (done 2026-12-25)

The API server stopped on 2026-12-25 when `tenzing-noble-01` (then 6 GB) ran out
of memory: two etcd members need both for quorum. noble-01 now has 12 GB and is a
k3s agent. `tenzing-noble-03` on thor is the only server.

- A restart of noble-01 or arete no longer stops the API.
- A restart of noble-03 or thor does, and it is almost a full outage: CoreDNS,
  Traefik and all databases run on noble-03, and thor has the storage.

Before each upgrade, take a snapshot on noble-03 with `sudo k3s etcd-snapshot
save`. Copy it and `/var/lib/rancher/k3s/server/token` off the node, and compare
the checksums. Work on one item at a time.

## 1. CloudNativePG 1.22.2 -> 1.31.0

Helm release `cloudnative-pg` in namespace `cloudnative-pg`. It runs 1.30.2 (chart
0.29.2); only step C is open.

**Path: 1.22.2 -> 1.30.2 (chart 0.29.2) -> 1.31.0 (chart 0.30.0).** Do not go
directly to 1.31. Release 1.31 removes the HTTP fallback for the instance status
port, and Pods made by an operator older than 1.24 still use HTTP. Upstream
says that most versions are directly upgradable, but recommends each version in
order. The jump to 1.30 is a choice: one database restart, not eight. Read the
notes for every minor between.
1.30 supports Kubernetes 1.34-1.36 and 1.31 supports 1.35-1.37. tenzing runs
1.36.

What applies here:

- **The in-tree `barmanObjectStore` is removed in 1.32** (planned for about March
  2027). No cluster here uses it any more: all five use the plugin.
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

Backup. All five clusters have a daily plugin backup to B2. Dump them too:

```bash
set -o pipefail; umask 077
mkdir -p ~/cnpg-dumps
kubectl get clusters.postgresql.cnpg.io,scheduledbackups.postgresql.cnpg.io -n cloudnative-pg -o yaml > ~/cnpg-dumps/cnpg.yaml
for c in $(kubectl get clusters.postgresql.cnpg.io -n cloudnative-pg -o jsonpath='{.items[*].metadata.name}'); do
  p=$(kubectl get clusters.postgresql.cnpg.io "$c" -n cloudnative-pg -o jsonpath='{.status.currentPrimary}')
  f=~/cnpg-dumps/$c.sql.gz
  kubectl exec -n cloudnative-pg "$p" -c postgres -- pg_dumpall -U postgres | gzip > "$f" \
    && zcat "$f" | tail -n 5 | grep -q 'cluster dump complete' && echo "OK: $c" || echo "FAILED: $c"
done
```

Step A, operator to 1.30.2 (done 2026-12-25). Run it from the repository root:

```bash
helm repo add cloudnative-pg https://cloudnative-pg.github.io/charts && helm repo update
V=deployment/kubernetes/helm-values/cloudnative-pg/values.yml
helm upgrade cloudnative-pg cloudnative-pg/cloudnative-pg -n cloudnative-pg \
  --version 0.29.2 -f $V --set-string config.data.CLUSTERS_ROLLOUT_DELAY=120
kubectl get clusters.postgresql.cnpg.io -n cloudnative-pg -w
```

Before you continue, all clusters must be healthy, and an on-demand `Backup` of
`immich` and `nextcloud-prod` must complete.

Step B, plugin (done 2026-12-25): Helm release `plugin-barman-cloud`, chart 0.9.0,
in the operator's namespace. A plugin backup of `liftbook-staging` was restored
into a scratch cluster with the same row counts. To test a restore again, make a
scratch `Cluster` with `bootstrap.recovery` and an `externalClusters` entry that
names the `ObjectStore`. Give it no `plugins`, so that it cannot write to the
archive of the source.

The old in-tree `Backup` objects are not removed by the plugin's retention.
Delete them by hand after their data has expired.

Step C, 1.31.0: repeat step A with `--version 0.30.0`.

Rollback: `helm rollback cloudnative-pg` returns the operator, and restarts the
databases again. Upstream does not document a downgrade across these versions
**[unverified]**. Treat the dumps as the real rollback. The CRDs stay.

## 2. cert-manager 1.21.4 -> 1.22.0 (1.18.0 -> 1.21.4 done 2026-12-25)

Installed from the **static manifest**, not Helm. Upstream recommends one minor
at a time, with the latest patch: **1.19.6 -> 1.20.5 -> 1.21.4 -> 1.22.0**. Never
install 1.19.0; it can re-issue certificates.

1.18 does not list Kubernetes 1.36. 1.21 supports 1.33-1.36 and 1.22 supports
1.34-1.38.

What applies here: very little. All issuers are namespaced ACME `Issuer`s with a
Cloudflare DNS-01 solver, and no `Certificate` sets `privateKey`, so the ECDSA
default change has no effect. Check before 1.22: no duplicate `dnsNames`, and no
wildcard CNAME delegation for `_acme-challenge` **[DNS side unverified]**.
Do not start before `nextcloud-prod` renews, on about 2026-12-29.

```bash
umask 077; B=~/upgrade-backups; mkdir -p "$B"   # private keys: never in the repository
kubectl get -A -o yaml issuer,clusterissuer,certificate > "$B/cert-manager-backup.yaml"
kubectl get secret -A --field-selector type=kubernetes.io/tls -o yaml > "$B/tls-secrets.yaml"
kubectl get secret -n cert-manager -o yaml > "$B/cert-manager-secrets.yaml"

for v in v1.22.0; do   # v1.19.6, v1.20.5 and v1.21.4 are done; applying them again is a downgrade
  kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/$v/cert-manager.yaml || break
  for d in cert-manager cert-manager-cainjector cert-manager-webhook; do
    kubectl rollout status deploy/$d -n cert-manager --timeout=5m || break 2
  done
  kubectl get certificate -A
done
```

All certificates must stay `True`, with no new `Order`. Test one issue at the
end: `cmctl renew tenzing-dev-cert -n dev`.

Interruption: none for traffic; Traefik serves the existing secrets.
Rollback: apply the previous manifest. From 1.22, go back to 1.21.4 or later only.

## 3. Remove sealed-secrets 0.27.1 (done 2026-12-25)

No SealedSecret exists: tailscale-operator was the only user. Back up the sealing
keys, because the old sealed values in the git history need them. This was run:

```bash
umask 077; B=~/upgrade-backups; mkdir -p "$B"
kubectl get sealedsecret -A    # must be empty
kubectl get secret -n kube-system -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml > "$B/sealing-keys.yaml"
helm uninstall sealed-secrets -n kube-system
```

## 4. snapshot-controller 6.2.2 -> 8.7.1 (done 2026-12-25)

Helm release `snapshot-controller` in `kube-system`, Piraeus chart 5.4.1 with
`keepCRDs=true`. For the next upgrade:

- Keep `keepCRDs=true`. Helm now owns the CRDs, and without it `helm uninstall`
  deletes them, and all snapshots with them.
- Do not roll back to revision 1. It is chart 0.2.4, which has no CRDs and a
  different, immutable Deployment selector.
- `config-vaultwarden-0-snapshot` has `deletionPolicy: Delete`. Never delete the
  CRDs to repair a failed upgrade.
- Still open: test with a new VolumeSnapshot of a small volume, then delete it.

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
- The `immich` database volume is 20Gi, but `cluster.yml` says 8Gi. Correct the file.
- `valkey.master.persistence.enabled` in the Application is no longer a chart key.

Step A, VectorChord (the image includes Barman 3.19.1, so the order with the
plugin migration is a preference):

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

## 6. Omada 6.3.0.112 -> 6.4 (5.13 -> 6.3 done 2026-12-25)

VM 106 on arete: Ubuntu 24.04, OpenJDK 21, MongoDB 8.0, 4 GB of memory. The
restore of a 5.13 backup into 6.3 worked. For that, finish the setup wizard with a
temporary account, then use Global View -> Settings -> Maintenance -> Go to
Restore. The router reconnects at that moment, so the site is offline for some
minutes.

Before 6.4:

- Find devices with a "!" in the device list. They have legacy firmware (ECSPv1),
  and 6.4 does not manage them. Update their firmware first.
- 6.4 uses port 8044 for device firmware updates.
- Remove the VM snapshot `pre_omada63` when 6.3 has worked for some days.

## 7. Proxmox 8.4 -> 9.3 on arete and thor (done 2026-12-26)

Both nodes run 9.3.1, **but still on the pinned 6.8.12-43 kernel**, which gets no
more updates. The package upgrade took 7 minutes on arete and 4 on thor. The DEL
apps were off for 12 minutes. The full plan with the `pve8to9` findings is in the
git history of this file.

Both nodes have a safety net for a restart without a person there: the pinned
kernel, fixed network names and `netguard`. See
[deployment/proxmox/netguard](/deployment/proxmox/netguard/README.md).

### What to remember

- **A corosync update stops `corosync-qdevice`, and nothing starts it again.** The
  cluster then has 2 votes. After each update, on each node:
  `systemctl start corosync-qdevice; pvecm status` (3 votes).
- **Stop the storage last.** If VM 100 stops while tenzing runs, the iSCSI volumes
  get ext4 errors. For work on thor: shut down CT 104 (arete, it mounts the NAS)
  and VM 103, wait for `stopped`, and then shut down VM 100. Pods on noble-01 use
  the NAS too, so drain it, or shut down VM 108 first.
- VM 100 starts first and VM 103 follows after 150 seconds (`startup` order).
- To drain noble-01, move its CNPG databases first: their PDB blocks the drain.
- VM 101 (orion) is the GitHub runner. While arete is off, CD does not run.

### Next: the 7.0 kernel

`7.0.14-36-pve` is installed on both. Start it once, so that the next restart
returns to 6.8 by itself:

```bash
proxmox-boot-tool kernel pin 7.0.14-36-pve --next-boot
```

- **arete** first. The risk is its I219 card (`e1000e`), which hung on 6.8 without
  the workaround in `/etc/network/interfaces`. homi has the same card family on
  7.0 without hangs. Check `journalctl -k -b | grep -c 'Hardware Unit Hang'`.
- **thor** only with a person at the machine. VM 100 owns an LSI SAS2008 at
  `0000:26:00`, and upstream reports passthrough VMs that do not start on kernel
  6.14 and later. netguard does not help there, because the LAN still works.
  Compare `lspci -nn` before and after, and check that both pools are `ONLINE`.

When the new kernel is good, pin it permanently and change `SAFE` in `netguard`.

### Still open

- thor's onboard port `enp34s0` has no link, so its bond has no backup.
- After some quiet days, delete the VM images in
  `/var/lib/vz/dump/thor-rescue/` on arete (52 GB).
- `pbs-test-server` is disabled, not removed. VM 901 on arete uses the missing
  storage `vmstore`.
- arete's NVMe has 9 media errors. Replace it if the number rises.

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
  [7 to 8 and the version table](https://support.omadanetworks.com/us/document/131164/)
