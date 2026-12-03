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
