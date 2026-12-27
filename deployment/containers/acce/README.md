# ASUS Control Center Express (ACCE)

Manages the RTL8117 (RealManage/DASH) controller of saras: power control, BIOS
access and the KVM, without the host OS. Runs rootless on kepler as two
quadlets, `acce` (the daemon, `AproDaemon`) and `acce-db` (MySQL 8.0,
`AproDB`).

- Console: `https://kepler:10632/AproUI` (LAN and tailnet; the bare port only
  answers with its name). First login
  `administrator` / `admin`; change it at once.
- saras's RTL8117: `10.42.205.243` (DHCP reservation on the ER605). It needs
  `nic0` up on saras (`make configure-saras-power`), or Linux powers its PHY
  down at boot.
- Images: ASUS ships them only inside its setup zip. `make configure-acce`
  loads them into the container user's podman. A new ACCE release needs the
  version, the image tags in both quadlets, and the zip digest bumped together.

## How this differs from the ASUS installer

The installer (`ACCE --start`) runs both containers rootful, through Docker,
with state under `/etc`. These quadlets keep its container settings (taken
from an strace of the installer), with three changes:

- State lives under `~/containers/acce*/` and not `/etc/APRODATA` and
  `/etc/mysql-*`.
- The daemon reaches MySQL at `127.0.0.1:10641`. The installer passed the
  container's bridge IP, which a rootless host cannot reach.
- `/var/run/docker.sock` in the daemon is the user's podman socket. The
  daemon uses it for `docker exec`/`inspect` on `AproDB`.

ACCE's own database rescue/restore functions start new containers with
`/etc/...` bind mounts, so they do not work here. Back up
`~/containers/acce-db/data` instead (stop `acce` and `acce-db` first).

## First-time database setup

The installer seeds MySQL with a prebuilt `DataStorage` schema (from
`dbsource.bkp`) and sets the `AcceData` password to `aCcE:<machine-id>`. That
seed is not reproducible from the quadlets, so run the installer once and
keep only its database:

```bash
sudo apt-get install -y podman-docker
# Podman does not create missing bind-mount sources, Docker does.
sudo mkdir -p /etc/mysql-files /etc/mysql-tempstore
cd <unpacked Linux package>/1.7.29.0
printf '\n\n\n\n\n\n\n\n\n' | sudo ./ACCE --start   # default ports
# The DB starts and initializes; the daemon step fails (no docker.sock). Then:
sudo podman rm -f AproDB
cd ~/infra/deployment/containers && ./install --inventory inventory.yml  # renders the quadlets
sudo cp -a /etc/mysql-docker-data/. ~/containers/acce-db/data/
sudo cp -a /etc/mysql-files/. ~/containers/acce-db/files/
sudo cp -a /etc/mysql-tempstore/. ~/containers/acce-db/tempstore/
sudo chown -R "$USER": ~/containers/acce-db
systemctl --user start acce-db acce
# Clean up the rootful leftovers.
sudo podman rmi localhost/acce:1.7.29.0 localhost/accedb:8.0.44
sudo rm -rf /etc/mysql-docker-data /etc/mysql-files /etc/mysql-tempstore /etc/APRODATA /etc/ACCESetup.ini
sudo apt-get purge -y podman-docker
```

The `AcceData` password depends on `/etc/machine-id`, so a restored data dir
works only on the same VM (or after the password is reset to the new id).
