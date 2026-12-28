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

Power control is not here. It uses the HTTPS API of the controller, and the
"soft" power cycle of that API is a hard reset. Shut down over SSH instead.
"Wake saras" sends a Wake-on-LAN packet, because the controller leaves the
network while saras is off.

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
