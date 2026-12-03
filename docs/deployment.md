# Self-hosted deployment

## 1. Prepare a VPS and phone

Use a supported Linux server with Python 3.11+, systemd, OpenSSH and a domain pointing at it.
The admin/example endpoint uses HTTPS; the Python process refuses non-local HTTP configuration.
Have a console or a second SSH session open before changing SSH settings. Use trusted package sources
for Caddy/OpenSSH and upstream FRP release archives for Linux and Android ARM64. Verify their release digests.
Choose a separate private CA or a valid server certificate for FRP whose SAN includes the FRP hostname.
The CA private key never goes to the phone. The examples use 8780 internally for HTTP, 7000 for the
authenticated FRP control plane, a loopback visitor on 15555 and per-grant loopback ports from 25000.
Only SSH, browser HTTPS and the authenticated FRP transport are reachable externally. Do not open 5555,
15555, 8780, 5037 or the grant range, on IPv4 or IPv6.

~~~sh
sudo sh deploy/install-server.sh
python3 -m droidlatch hash-password
~~~

Set the generated hash, public origin, SSH hostname, and device labels in /etc/droidlatch/config.json.
Use a secret manager or the server console to edit private values, not the repository. Keep config
root:droidlatch and mode 0640. Install Linux frpc/frps into /usr/local/bin and copy
deploy/frps.toml.example and deploy/visitor.toml.example to /etc/frp as frps.toml and visitor.toml.
Replace placeholders; both clients verify the server certificate. Set mode 0640, root:droidfrp, for all
FRP configuration/private key files the service needs. Use a strong FRP auth token plus a separate STCP
secret per phone. For more phones assign unique proxy names and visitor/ADB gateway target ports.
Check the installed FRP config against the exact FRP release:

~~~sh
sudo -u droidfrp frps verify -c /etc/frp/frps.toml
sudo -u droidfrp frpc verify -c /etc/frp/visitor.toml
sudo -u droidlatch /usr/bin/python3 -m droidlatch check-config --config /etc/droidlatch/config.json
sudo systemctl enable --now droidlatch-frps droidlatch-visitor droidlatch
~~~

The Python command above runs from this checkout, or from /opt/droidlatch if run after copying.

Install deploy/sshd.conf.example as /etc/ssh/sshd_config.d/60-droidlatch.conf (root-owned).
Check that your main SSH configuration includes that directory, permits droidlink to authenticate with
a key, and that its PAM/account policy permits public-key login for the dedicated no-shell account.
Never enable its password login or give it sudo. Change the match username if your configured
ssh_user is different. Validate before reloading:

~~~sh
sudo /usr/sbin/sshd -t
sudo /usr/sbin/sshd -T -C user=droidlink,host=localhost,addr=127.0.0.1
sudo systemctl reload ssh
~~~

Some distributions name the service sshd instead of ssh. Verify the effective values include
authorizedkeysfile none, no passwords, maxsessions 0, and allowtcpforwarding local. Reload the
HTTPS reverse proxy after configuring the real origin. The example assumes Caddy is the direct TLS
edge and thus can replace the client-IP header with the connection's peer address. If using another
proxy, do not honor any client-provided value of that header; replace it at your trusted edge.

## 2. Android

Install the upstream wadbd module in the existing root manager. This app does not turn on root adbd,
change SELinux or import keys. Confirm normal ADB key authorization remains enabled. Turn off any
independent legacy-port auto-start in wadbd, and turn off Android's built-in wireless debugging if you
want no separate dynamic ADB entry point during deployment (use local terminal/USB to avoid cutting
off your current session). Legacy ADB key authorization prompts remain on the phone.

Transfer the Android script, Android ARM64 frpc binary, phone FRP config and the FRP CA certificate
as described in android/install-layout.txt, using a rooted local terminal. The same STCP proxy name
and per-device secret must be configured on both ends. Root boot hook supports managers that provide
/data/adb/service.d. Confirm availability on your version; no component is silently installed.

~~~sh
su -c '/data/adb/droidlatch/droidlatch-phone.sh start'
su -c '/data/adb/droidlatch/droidlatch-phone.sh status'
~~~

Only after the path passes validation, install the provided boot hook and run:

~~~sh
su -c '/data/adb/droidlatch/droidlatch-phone.sh enable-boot'
~~~

The script refuses to start FRP if it cannot confirm both IPv4 and IPv6 protections. It uses iptables
and ip6tables; if your ROM cannot apply the rules, stop and use a local-only ADB implementation on
that device rather than opening legacy ADB on its network interfaces. Verify policy on actual
Wi-Fi and mobile data, and keep independent out-of-band access (local console/USB).

## 3. Hand-over and acceptance

1. Log in to the HTTPS dashboard. Open intake, create a device-specific invitation, send it privately.
2. Have each visitor submit only their public key. Check its fingerprint with them before approving.
3. Open the global switch and have the visitor use the command on their receipt page. For standard
   Android authentication accept their Android ADB key when the phone prompts. SSH and ADB keys
   are unrelated and should not be shared.
4. Connect two people. Revoke one; their current data stream must close and they must fail to
   reconnect, while the other person's connection works.
5. Close the global switch: both connections disappear. Turn it back on: the unrevoked person
   can reconnect. Verify port 5555 is unreachable from the LAN and ADB is not directly reachable on
   the VPS from an outside client.
6. Reboot phone and VPS independently, switch Wi-Fi/mobile data and try a prolonged standby.
   After each, verify ADB reachability and trial a harmless Settings action. If wireless reachability
   is lost, use local recovery; neither the UI nor the tunnel can guarantee waking a disconnected device.

An AI client can use the same SSH port and connect to ADB. Optionally set a local scrcpy-mcp instance
to the address of that forwarded ADB transport, e.g. 127.0.0.1:15555. No video stream is necessary
for ordinary ADB shell operations or to request wake-up when ADB is online.

## Rollback

Use the administration page's global switch for an immediate, reversible shutdown; phone FRP can
remain online for later maintenance. For shutdown on the phone use the script's rollback command,
which disables its own boot marker and stops its frpc/legacy ADB. It intentionally leaves the
DroidLatch firewall guards installed as defense in depth; after confirming the listener is gone,
a local admin may delete only the two DroidLatchADB-tagged rules if desired.

On the VPS run sudo sh deploy/rollback-server.sh. It disables only DroidLatch units and its named
sshd snippet. The SQLite DB and TLS files remain. Shut down active DroidLatch SSH transports
before reinstalling with a fresh authorization DB or changing the entire grant port range; a
running authenticated SSH transport can remember an older allowed destination. Preserve the DB
when updating so grant ports are not accidentally recycled.
