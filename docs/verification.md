# Verification

On the Windows development host (Python 3.11), the local gateway and HTTP integration tests passed.
They use isolated loopback listeners and a simulated ADB byte stream, not an enrolled phone:

- Two visitors can communicate independently. Revocation closes A immediately, refuses old/new
  connections to A's old grant port and leaves B working.
- The global switch closes all data connections and retains approvals.
- Approval persists through service restart; a failed policy publication closes the gateway.
- Invitations are one-time; pausing intake invalidates unconsumed links.
- Occupied port fails closed; invalid key options/extra lines are rejected.
- HTTP login, cookies, origin checks, CSRF, output escaping, approval and visitor instructions passed.

The headless Chrome smoke test also passed login → invite → request → approve → visitor connection
instructions and checked horizontal layout at mobile width. The demo uses synthetic keys and names.

Deploy, rollback and Android shell files passed individual bash syntax checks. This is not a test
of Android services, KernelSU/Magisk or firewall behavior on the target ROM.

The Verify workflow also runs a two-user test against real OpenSSH on a disposable Linux runner.
Check GitHub Actions for the result tied to a particular commit. An end-to-end run that includes your
VPS, phone ROM, certificates, restart and overnight standby remains a deployment acceptance test.

## TLS relay and phone supervision

- The TLS regression uses genuine certificates over a real TCP socket: it rejects clients without an
  approved certificate, wrong grant IDs and raw ADB. It verifies immediate single-client revocation,
  the global stop, and a reconnect by the unrevoked visitor. It does not need an SSH server.
- The health tests distinguish an ADB authentication challenge from an open/echoing TCP listener,
  invalid packet, and anonymously accepting ADB. The last successful observation survives a service
  restart; the current state is checked again.
- The Linux controller test uses real processes and `/proc`, with mocked Android properties and
  firewall commands. It kills FRP and the inner worker independently, checks that the old relay is
  gone, checks firewall failure closes ADB, and verifies pause/start/rollback around the boot hook.
- On the Android 13 test phone the root script was copied with mode `0700`; SHA-256 matched the
  development copy. Magisk root access, BusyBox `flock`, `iptables` and `ip6tables` were confirmed.
  The phone was deliberately left paused, without FRP, a fixed ADB port or boot auto-start enabled.
  The live supervisor/FRP and overnight standby require the remaining setup and a real tunnel.

## Optional phone web control, native TLS ADB and non-root bridge APK

- Integration tests check admin authentication, host and CSRF validation, the remote switch,
  screenshots only while enabled, the input allowlist, and rejection of public HTTP for control.
- The separate native listener rejects a legacy ADB AUTH packet before forwarding; its configured
  source is private only, it passes the Android STLS stream through, and global stop closes active
  streams. This is not per-key public dashboard revocation.
- With the development APK on the Android 13 test handset, a disposable loopback FRP harness
  verified that the bridge executed under a normal Android application UID, discovered the native
  wireless debugging port, and returned a real STLS handshake through FRP. Official ADB then
  connected over the private native ingress using the computer's previously paired key and read
  the correct model. The web panel captured an in-memory 1440×3200 screenshot from a non-secure
  system screen and sent one allowlisted Back action. Global stop closed that native connection
  and blocked new screens. Disposable settings/processes/ADB reverse mapping were cleaned up.
- The handset itself is rooted, but the test APK did not use root. A fresh pairing over the optional
  temporary STCP pairing visitor, physical non-root stock-ROM and roaming/reboot tests remain
  separate acceptance items. Nothing in this test exposed a new production listener.
