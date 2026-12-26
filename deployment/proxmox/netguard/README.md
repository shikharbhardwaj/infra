# netguard: keep arete and thor reachable after an upgrade

Nobody is near these hosts, so a kernel or network change that breaks the LAN
needs a trip to the machine. `netguard` runs once, 4 minutes after each boot:

1. The LAN answers: it does nothing.
2. The bridge has no working network card: it attaches the first card that has
   a link.
3. The LAN still fails on a kernel other than `SAFE`: it reboots one time into
   the default kernel.

It cannot help if the host stops before Linux runs. Only the normal case and
`netguard --dry-run` were tested, not a real network failure.

The two scripts differ because thor uses a bond, and because arete needs the
offloads of its Intel card off (it hangs otherwise).

## Install

These files are copies of what runs on the hosts, but `PEERS` is a placeholder:
LAN addresses are not in this public repository. Fill in the router and the
other node. With the placeholder left in, every LAN check fails, and the script
changes the network for no reason. There is no CD for these files.

```bash
H=arete; PEERS="<router address> <other node address>"   # or H=thor
sed "s/GATEWAY_IP OTHER_NODE_IP/$PEERS/" deployment/proxmox/netguard/$H/netguard |
  ssh root@$H 'cat > /usr/local/sbin/netguard && chmod 755 /usr/local/sbin/netguard'
scp deployment/proxmox/netguard/netguard.{service,timer} root@$H:/etc/systemd/system/
ssh root@$H 'grep PEERS= /usr/local/sbin/netguard; systemctl daemon-reload &&
  systemctl enable netguard.timer && netguard --dry-run'
```

## The two settings that it depends on

**The pinned kernel.** Step 3 works only if the default kernel is `SAFE`:

```bash
proxmox-boot-tool kernel pin 6.8.12-43-pve
proxmox-boot-tool kernel pin NEW_VERSION --next-boot   # try a new one once
```

When a new kernel becomes the default, change `SAFE` too.

**Fixed network names.** A new kernel can rename a card, and
`/etc/network/interfaces` then points at nothing. Each physical card has a
file `/etc/systemd/network/10-NAME.link`. The hardware addresses are not in
this public repository. Read them with `ethtool -P NAME`:

```ini
[Match]
PermanentMACAddress=<address>

[Link]
Name=<present name>
```

Run `update-initramfs -u -k all` after a change to these files.
