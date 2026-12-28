# saras KVM console

A browser console for the RTL8117 management controller of saras (ASUS Pro WS
X570-ACE). It replaces the remote desktop of ASUS Control Center Express
(ACCE): screen, keyboard and mouse in the BIOS, in GRUB and in Proxmox.

The controller serves only one KVM session, and its USB keyboard is dead until
a session starts. So this server keeps one session open all the time and shares
it between browsers. A session that is open before saras restarts gives a
working keyboard in the BIOS.

## Protocol

Taken from a capture of an ACCE session (firmware 0114):

- Port 623: WS-Management with a Digest login. `CIM_KVMRedirectionSAP`
  `RequestStateChange` to 3 (off) and then 2 (on) arms the VNC server.
- Port 5900: VNC with the banner `RFB 003.00R`, no login, RGB565 and raw tiles
  that arrive without update requests. It is silent if it is not armed first.
- The controller passes on snapshots of the pressed keys. A key that goes up
  and down again within about 60 ms can get lost, and so can
  events in a burst of three or more. So the server spaces the events, and
  typing is limited to about 10 characters per second.

Power uses the vendor API that LuCI serves over HTTPS on port 443, because
the standard power interface on port 623 answers but does not act. Measured
on firmware 0114: `RequestPowerStateChange` 8 and 2 return success and change
nothing, 5 returns an error, and `CIM_ComputerSystem.RequestStateChange` is
refused as not supported.

The vendor API needs three steps. `POST /cgi-bin/luci` with
`luci_username=root` and the controller password gives a token and a cookie.
`reg_stok?appuid=<uuid>` registers the caller, and without it every call
answers "Inconsistent IP address". Then
`/cgi-bin/luci/;stok=<token>/apiasus/<endpoint>` works. The `descriptor`
endpoint needs no login and lists all 59 endpoints of the controller.

## Set up on kepler

1. Merge this to `main`, so that GitHub builds the image. Make the
   `saras-kvm` package on ghcr.io public.
2. Add the five `saras-kvm` values from `secrets.example.yml` to
   `~/infra/deployment/containers/secrets.yml`.
3. Set `kepler: [saras-kvm]` in `inventory.yml`, and merge that.
4. Publish the page on the tailnet, one time:
   `sudo tailscale serve --bg 8017`

## Use

- Select **Release KVM** before you open a remote desktop in ACCE. Otherwise
  the two take the session from each other.
- If the status shows "Login rejected", correct `rtl8117_password` first. The
  server does not try again by itself, because more failures could lock the
  controller. A restart of the container is also one new try.
- **Power** holds the four ways to switch saras, and each one asks first.
  **Power button** (`power_on_pc`) is a short press: a running machine shuts
  down cleanly in about 15 seconds, and a machine that is off starts.
  **Reset** (`reboot_pc`) and **Hard off** (`power_off_pc`) act at once with
  no clean shutdown, so a running VM can lose data. The controller leaves the
  network whenever saras is off, so no button can start the machine then;
  only **Wake saras** can, and after a hard off it needs about 4 minutes.
  Power works when the KVM session is dead, which is the case that matters.
- **Paste** types the text of the clipboard, at about 7 characters per
  second and up to 2000 characters. Only characters of a US keyboard work, and
  saras must use the US layout. **Release all keys** also stops a paste.
- The mouse is off by default. Turn it on only in the BIOS. Linux does not
  read the mouse on a text console, and one unread mouse report blocks the
  keyboard. To repair that, turn the mouse off, select **Release KVM**, and
  then select **Connect**.
- If keys seem stuck, select **Release all keys**.

## Update

A new image does not restart the service. Run `podman auto-update` on kepler
as `debian` after GitHub has built the image.

## Test

    uv run --no-project --python 3.13 --with-requirements requirements.txt \
        python -m unittest tests/test_kvm.py

`tests/fake_controller.py` imitates the controller. It also runs alone, on the
ports 16623 and 15900.
