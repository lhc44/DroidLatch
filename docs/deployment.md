# Self-hosted deployment

## 1. Prepare a VPS and phone (recommended: TLS relay, no sshd changes)

Use a supported Linux server with `/usr/bin/python3` 3.11+, systemd, and upstream FRP release
archives for Linux and Android ARM64. Verify their release digests. Check for port conflicts before
installation. Do not replace the system Python or upgrade a shared production host in place to meet
these requirements. The TLS relay mode does not edit or reload SSH or change host firewall rules.
Choose a separate private CA or a valid server certificate for FRP whose SAN includes the FRP hostname.
The CA private key never goes to the phone. The examples use 8780 internally for HTTP, 7000 for the
authenticated FRP control plane, 7443 for DroidLatch's mTLS visitor relay, a loopback visitor on 15555,
and per-grant loopback ports from 25000. The admin page, FRP visitor and grant ports bind to loopback;
never add FRP TCP proxies, reverse proxies, or routes that expose raw ADB or these loopback ports.

~~~sh
sudo sh deploy/install-server.sh --tls
python3 -m droidlatch hash-password
~~~

Set the generated hash, device labels and `tls_relay.host` (DNS name or IPv4) in `/etc/droidlatch/config.json`.
Set the server certificate and key in `tls_relay.cert` and `tls_relay.key`. Use a certificate with a SAN
matching the exact hostname or IP visitors type, and keep the private key `root:droidlatch` mode 0640.
Give visitors the relevant CA certificate (`server-ca.crt` in the receipt command), never a private key.

The default browser mode is HTTP **only on 127.0.0.1**. Use the host console, a trusted private
management connection, or the already-existing SSH service if it permits loopback forwarding:

~~~sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:8780:127.0.0.1:8780 operator@relay.example.net
~~~

Open `http://127.0.0.1:8780` locally. That address is not an Internet invitation URL. Without browser
HTTPS, the administrator can submit approved visitors' **public client certificates** using the local
join page and share the resulting grant ID and relay endpoint by a trusted channel. If visitors need
to open self-service links over the Internet, configure HTTPS with the Caddy example and update
`public_origin` and `insecure_local`; mTLS relay and browser HTTPS are separate.

### Fixed application link and optional public HTTP

Set `self_service_device` to a configured TLS-mode device ID. `/join` can then submit a certificate
without an invitation only while the administrator has turned on intake. It creates a **pending**
request for that configured device, not a grant. Submitting duplicates and overflowing the pending
queue are rejected; one-time invitations still work. Clear this setting to require an invitation.

If the operator explicitly chooses public HTTP, use `deploy/Caddyfile.http.example` with
`DROIDLATCH_HTTP_HOST` set to the public host (add `:PORT` if appropriate), keep port 8780 on loopback,
and set `public_origin` to the exact public HTTP URL, `insecure_local` to `false`, and
`allow_insecure_public_http` to `true`. HTTP sends web passwords, cookies and receipt links without
encryption; use a dedicated admin password. The visitor relay and FRP continue to use TLS. To switch
to HTTPS later, switch the reverse proxy and `public_origin` and set `allow_insecure_public_http` back
to `false`; the application will require secure cookies again. Approval records do not change.

If your dedicated `droidlatch-web.service` was installed with the isolated Caddy and Python layout,
changing the public HTTP port requires changing **both** the Caddy site address and `public_origin`.
Otherwise the browser can load the page but login and certificate submissions fail the origin check.
From the VPS console, run `sudo sh deploy/change-http-port.sh apply 8781`. It validates the new
port, leaves the Python listener on loopback port 8780, and verifies the new web endpoint. A failed
cutover restores the previous configuration. `sudo sh deploy/change-http-port.sh rollback 8781`
explicitly returns to the prior address; it does not restore or erase any approval records.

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
sudo systemctl is-active droidlatch-frps droidlatch-visitor droidlatch
curl --fail http://127.0.0.1:8780/healthz
sudo ss -lntp
~~~

The Python command above runs from this checkout, or from /opt/droidlatch if run after copying.

### Optional legacy SSH visitor profile — skip for TLS relay

Run `sudo sh deploy/install-server.sh --ssh` and use the SSH config template (without `tls_relay`).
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
as described in android/install-layout.txt, using a rooted local terminal or an already-authorized ADB
shell granted Root by the owner. The same STCP proxy name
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

1. Log in to the dashboard through local/private access or HTTPS. Open intake and create a
   device-specific invitation; do not send a loopback URL as a public link.
2. For TLS relay, each visitor generates a separate key and certificate locally. The visitor submits
   only `client.crt`; check the fingerprint with them before approving. Do not share `client.key`.

   ~~~sh
   umask 077
   cat > client-cert.cnf <<'EOF'
   [req]
   distinguished_name=subject
   prompt=no
   x509_extensions=client_extensions
   [subject]
   CN=DroidLatch Visitor
   [client_extensions]
   basicConstraints=critical,CA:FALSE
   extendedKeyUsage=clientAuth
   keyUsage=critical,digitalSignature
   EOF
   openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 180 \
     -config client-cert.cnf -keyout client.key -out client.crt
   openssl x509 -in client.crt -noout -sha256 -fingerprint
   ~~~

   On Windows use the platform's equivalent private file permissions and a trusted OpenSSL build.
   The UI presents SHA-256 in Base64 (rather than OpenSSL's colon-separated hexadecimal). To compare
   the exact dashboard format, run `python -m droidlatch cert-fingerprint client.crt` from the checkout.
   In legacy SSH mode, visitors instead submit their OpenSSH public key.
3. Open the global switch and have the visitor use the command on their receipt page. For standard
   Android authentication accept their Android ADB key when the phone prompts. This remains separate
   from the relay certificate or optional SSH credentials. For TLS relay, run the Python helper on
   the visitor computer from the project checkout (Python 3.11+):

   ~~~sh
   python -m droidlatch relay-client --host relay.example.net --port 7443 --grant GRANT_ID \
     --ca server-ca.crt --cert client.crt --key client.key
   adb connect 127.0.0.1:15555
   ~~~
4. Connect two people. Revoke one; their current data stream must close and they must fail to
   reconnect, while the other person's connection works.
5. Close the global switch: both connections disappear. Turn it back on: the unrevoked person
   can reconnect. Verify port 5555 is unreachable from the LAN and ADB is not directly reachable on
   the VPS from an outside client.
6. Independently kill frpc and the inner phone worker and verify each restarts. Stop the phone service
   and reboot; confirm it stays off until `start`. Reboot the VPS independently, switch Wi-Fi/mobile
   data and try a prolonged standby while unplugged.
   After each, verify ADB reachability and trial a harmless Settings action. If wireless reachability
   is lost, use local recovery; neither the UI nor the tunnel can guarantee waking a disconnected device.

An AI client can use the same local forwarded address and connect to ADB. Optionally set a local scrcpy-mcp instance
to the address of that forwarded ADB transport, e.g. 127.0.0.1:15555. No video stream is necessary
for ordinary ADB shell operations or to request wake-up when ADB is online.

## Rollback

Use the administration page's global switch for an immediate, reversible shutdown; phone FRP can
remain online for later maintenance. For shutdown on the phone use the script's rollback command,
which disables its own boot marker and stops its frpc/legacy ADB. It intentionally leaves the
DroidLatch firewall guards installed as defense in depth; after confirming the listener is gone,
a local admin may delete only the two DroidLatchADB-tagged rules if desired.

`stop` is persistent: a reboot does not undo it even if boot start is enabled. `start` explicitly
clears that pause. Magisk starts the outer supervisor at boot; the outer process restarts the inner
worker if it dies and retires its old FRP process before reopening it. The script does not modify
Android init or keep the display/CPU awake. If the outer supervisor itself is killed, use local `start`
or reboot with boot start enabled. The dashboard actively checks the FRP path through an ADB auth
challenge approximately every two minutes, independently of visitor access. It sends no ADB key,
does not authorize a client, and does not wake the display. Screen-off network availability is ROM
and network dependent; a sleeping, disconnected handset cannot receive an ADB wake-up command.

On the VPS run `sudo sh deploy/rollback-server.sh --no-ssh`. It disables only DroidLatch units.
Only an installation that explicitly used the legacy SSH snippet should roll back with `--ssh`.
The SQLite DB and TLS files remain. Shut down active DroidLatch SSH transports
before reinstalling with a fresh authorization DB or changing the entire grant port range; a
running authenticated SSH transport can remember an older allowed destination. Preserve the DB
when updating so grant ports are not accidentally recycled.
