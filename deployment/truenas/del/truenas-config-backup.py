#!/usr/bin/env python3
"""Encrypted backup of the TrueNAS configuration to rsync.net.

Makes the same tar that System > General > Manage Configuration downloads (with
the secret seed), encrypts it and uploads it. Keeps 31 daily files (by day of
the month) and one file for each month.

Restore: openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass file:PASSFILE \
             -in FILE.tar.enc -out config.tar
         then upload config.tar in System > General > Manage Configuration.
"""
import datetime, json, os, sqlite3, subprocess, sys, tempfile

PASSFILE = "/mnt/main-pool/backups/scripts/config-backup.pass"
REMOTE_DIR = "truenas-del-config"

def run(cmd, **kw):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, **kw)
    if p.returncode:
        sys.exit(f"TrueNAS config backup FAILED: {cmd[0]}: {(p.stderr or p.stdout).strip()[-400:]}")
    return p.stdout

creds = {c["id"]: c for c in json.loads(run(["midclt", "call", "keychaincredential.query"]))}
ssh = next(c for c in creds.values() if c["name"] == "rsync.net" and c["type"] == "SSH_CREDENTIALS")["attributes"]

os.umask(0o077)
with tempfile.TemporaryDirectory(dir="/run") as t:
    src, dst = sqlite3.connect("file:/data/freenas-v1.db?mode=ro", uri=True), sqlite3.connect(f"{t}/freenas-v1.db")
    src.backup(dst)
    if dst.execute("pragma integrity_check").fetchone()[0] != "ok":
        sys.exit("TrueNAS config backup FAILED: database integrity check")
    dst.close(); src.close()
    run(["cp", "/data/pwenc_secret", f"{t}/pwenc_secret"])
    run(["tar", "-cf", f"{t}/config.tar", "-C", t, "freenas-v1.db", "pwenc_secret"])
    run(["openssl", "enc", "-aes-256-cbc", "-salt", "-pbkdf2", "-iter", "600000", "-pass", f"file:{PASSFILE}",
         "-in", f"{t}/config.tar", "-out", f"{t}/config.tar.enc"])
    with open(f"{t}/key", "w") as f:
        f.write(creds[ssh["private_key"]]["attributes"]["private_key"].rstrip("\n") + "\n")
    with open(f"{t}/hosts", "w") as f:
        for line in ssh["remote_host_key"].splitlines():
            f.write(f"{ssh['host']} {line}\n")
    opts = ["-i", f"{t}/key", "-o", f"UserKnownHostsFile={t}/hosts", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=20"]
    target = f"{ssh['username']}@{ssh['host']}"
    today = datetime.date.today()
    run(["ssh", *opts, target, f"mkdir -p {REMOTE_DIR}"])
    for name in (f"daily-{today:%d}", f"monthly-{today:%Y-%m}"):
        run(["scp", "-q", *opts, f"{t}/config.tar.enc", f"{target}:{REMOTE_DIR}/{name}.tmp"])
        run(["ssh", *opts, target, f"mv {REMOTE_DIR}/{name}.tmp {REMOTE_DIR}/{name}.tar.enc"])
    print(f"OK {today} {os.path.getsize(f'{t}/config.tar.enc')} bytes")
