# Proxmox cluster QDevice

Two two-node Proxmox clusters share **one corosync-qnetd on tyr** (OCI Mumbai)
as their third vote:

| Cluster | Site | Nodes | Inventory group |
|---|---|---|---|
| `lab` | AMS | homi, saras | `pve_cluster_ams` |
| `homelab` | DEL | arete, thor | `pve_cluster_del` |

Two votes can't survive losing one. With tyr's vote, if one node dies, the
other node plus tyr still have 2 of 3 votes, so the cluster stays quorate and
HA can restart guests on the surviving node.

qnetd serves any number of clusters and tells them apart by `cluster_name`
(each gets its own certificate, `cluster-<name>.crt`, signed by tyr's CA), so
cluster names must be unique. The clusters don't affect each other: tyr votes
in each independently.

## Why tyr

- **It's always on.** gliese is meant to go on-demand (WoL), and WSL2 can stop
  or reboot under it.
- **It's off-site.** It shares no power or network with either site.
- **Distance doesn't matter.** Corosync itself needs a low-latency link, and
  that runs only between the two nodes on each site's LAN. The qdevice is a
  TCP connection (port 5403) that only casts a vote, so the ~130 ms round trip
  from AMS to Mumbai is fine (DEL is closer still).

## Failure modes

| Event | Result |
|---|---|
(Per cluster; homi/saras shown, arete/thor are the same.)

| Event | Result |
|---|---|
| homi or saras dies | Survivor + tyr = 2/3, quorate; HA fences and restarts guests |
| tyr down / site internet down / Tailscale down | homi + saras = 2/3, nothing happens. A node failure *at the same time* loses quorum. tyr down affects both clusters this way at once |
| homi and saras can't reach each other but both reach tyr | `ffsplit` gives tyr's vote to exactly one side, so no split-brain |

## Setup

Every cluster member must be **on the tailnet**, because each node's
`corosync-qdevice` connects to tyr's tailscale IP itself. Then:

```bash
make configure-qdevice                                  # every cluster
make configure-qdevice LIMIT=pve_cluster_del,qnetd_hosts  # one cluster
```

Each cluster is an inventory group `pve_cluster_<site>`, a child of
`pve_qdevice_clusters`. The group must list **exactly** the nodes in that
cluster's corosync.conf nodelist; the playbook checks this and stops if not.
A dead node left in the nodelist turns a "two-node" cluster into three, and
the qdevice vote maths no longer works. That was the case for `homelab`
until 2026-11-22: perseus had been gone for about a year but was still a
member, so arete + thor had exactly the 2 of 3 votes needed, and losing
either one lost quorum. It was removed with `pvecm delnode perseus`. Its
`/etc/pve/nodes/perseus` directory, which held the config of its VM 107
`tenzing-noble-02`, is archived at `/root/perseus-node-dir-2026-11-22.tar.gz`
on arete.

`playbooks/configure-qdevice.yml` does what `pvecm qdevice setup` does, with
ansible copying the certificates between hosts. pvecm needs root SSH from a
node to the qnetd host, and tyr doesn't allow that. The playbook:

1. Installs `corosync-qnetd` on tyr (`qnetd_hosts`).
2. Installs `corosync-qdevice` on the nodes (`pve_qdevice_clusters`), then,
   per cluster, sets up the TLS certificates: tyr's CA, a cluster certificate
   signed by tyr, and the p12 shared by that cluster's nodes. The first node
   of each group does the per-cluster steps.
3. Adds a `quorum.device` section to `/etc/pve/corosync.conf` and bumps
   `config_version`. It writes `.new` and then `mv`s it into place, as the
   Proxmox docs say. pmxcfs pushes the file to every node.
4. Starts `corosync-qdevice` and waits until `pvecm status` shows 3 total
   votes.

Re-running it is safe: certificates and corosync.conf are only touched if
they're missing.

Check it:

```bash
pvecm status          # Total votes: 3, and a "Qdevice" line in Membership information
corosync-qnetd-tool -l   # on tyr: each cluster's nodes are connected
```

## Changing it

- **Adding another cluster.** Give it a unique `cluster_name`, add a
  `pve_cluster_<site>` group under `pve_qdevice_clusters`, put its nodes on
  the tailnet, and run with `LIMIT=pve_cluster_<site>,qnetd_hosts`.
- **Removing a node for good.** `pvecm delnode <node>` (from a surviving
  node, with the dead one powered off), then drop it from its group.
- **Adding a third node.** With an odd node count a qdevice is of little use
  (it would need `algorithm: lms`). Remove the qdevice before joining the node
  (`pvecm qdevice remove`), then decide whether you still want one.
- **tyr's tailscale IP changes.** The playbook doesn't update an existing
  qdevice. Run `pvecm qdevice remove`, then re-run the playbook.
- **Removing it.** Run `pvecm qdevice remove` on a node. The corosync.conf
  layout matches what pvecm writes, so this works normally.
- **Don't open 5403 on tyr's OCI security list.** The nodes reach qnetd over
  Tailscale only.

## HA for home-assistant

The qdevice only keeps quorum. For HA to actually move **VM 101
(home-assistant)** from homi to saras, saras needs a copy of its disk. Both
nodes currently use only `local-lvm`, which can't be replicated: Proxmox
storage replication is ZFS-only. One of these needs to be in place before
`ha-manager add vm:101`:

- **ZFS on both nodes** (same pool name) plus a replication job
  (`pvesr`, e.g. every 5-15 min). On failover the VM starts from the last
  replica, so changes since then are lost.
- **Shared storage** from truenas-saras. Simpler, but then home-assistant
  depends on saras even while running on homi, so it would also go down if
  saras dies.

Nothing is passed through to the VM (no USB radios), and it uses the default
CPU type, so it can boot on either node's CPU (homi: Intel i3-10100,
saras: AMD Ryzen 7 3700X).
