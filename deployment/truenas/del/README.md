# DEL TrueNAS (truenas-01, VM 100 on thor)

## Configuration backup

`truenas-config-backup.py` runs on the NAS each day at 03:30 IST. It encrypts
the TrueNAS configuration with the secret seed, and uploads it to
`truenas-del-config/` on rsync.net: 31 daily files, and one for each month.

The configuration holds the iSCSI targets, NFS shares, backup jobs, users and
saved credentials. Without it, tenzing cannot find its volumes until someone
makes each target again by hand.

### Install

There is no CD for this host. Copy a changed script by hand.

1. Put the script in `/mnt/main-pool/backups/scripts/` (owner root, mode 600).
   A TrueNAS update does not touch the data pool.
2. Put the encryption password in `config-backup.pass` next to it (mode 600).
   The password is in Vaultwarden. Do not commit it.
3. Make sure that an SSH connection named `rsync.net` exists in **Credentials >
   Backup Credentials**. The script takes the account, key and host key from it.
4. Add a cron job in **System > Advanced Settings > Cron Jobs**: user `root`,
   schedule `30 3 * * *`, **Hide Standard Output** on, **Hide Standard Error**
   off, and this command:

   ```
   python3 /mnt/main-pool/backups/scripts/truenas-config-backup.py
   ```

   TrueNAS then sends an email only if the script fails. The email itself is
   not tested.

### Restore

The decryption and the database were tested on 2026-12-26. Loading the file
into a new TrueNAS was not.

1. Get the password. If Vaultwarden is down, use the local copy in a Bitwarden
   app that is still logged in.
2. Download and decrypt a file. Use `monthly-YYYY-MM` for an older one:

   ```bash
   umask 077
   scp USER@HOST:truenas-del-config/daily-DD.tar.enc .
   read -rs -p 'Password: ' P && printf %s "$P" > pass && unset P
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass file:pass \
     -in daily-DD.tar.enc -out config.tar
   tar -tf config.tar   # freenas-v1.db and pwenc_secret
   ```

3. Install the same TrueNAS version, with the disk controller passed through
   to the VM.
4. Load `config.tar` in **System > General Settings > Manage Configuration >
   Upload File**. The NAS restarts.
5. If `main-pool` stays locked, unlock it with its exported key.
6. Check the pools, the iSCSI and NFS services, and then start tenzing.
7. Delete `config.tar` and `pass`. They open every credential on the NAS.
