# Trust boundaries

- Public HTTPS is the administrative/invitation plane. The backend and every raw ADB listener on
  the VPS bind IPv4 loopback. The default global switch and request switch are both closed.
- The private Android tunnel is FRP STCP with a per-device secret, authenticated TLS and CA/server
  name checks. The phone's IPv4/IPv6 input rules prevent a route that could skip this gate.
- The VPS OS is trusted. Someone with local shell access to the VPS could reach its loopback ports.
  The visitor SSH account has no shell, SFTP, password or general forwarding path. Each key is scoped
  to the grant's destination via OpenSSH permitopen. Separate people must not share SSH keys.
- One-time invitation and receipt capabilities use independent random values. Only digests are stored.
  The portal does not send them in URL queries or log form values. Admin cookies are secure in
  production, HttpOnly and SameSite=Strict; mutations require a CSRF token and exact origin.
- Grant revocation closes the listener and both sockets in every tracked stream. It then publishes
  the new SSH allow-list atomically. An established SSH transport retaining old permitopen options
  has nowhere to connect for the revoked grant. New grants never reuse historical ports.
- Pausing remote access closes all grant streams but does not delete approvals. Pausing intake
  destroys outstanding invitations but preserves pending and granted records.
- No anonymous initialization, default password, adb-root, auto-approval or remote shell in the web app.
  Phone-side ADB RSA confirmation is independent of SSH approval. An already authorized Android key
  is not automatically removed from the phone on revoke; the unopened network path is the primary
  control. Use the phone's revoke debugging authorizations if a device key is compromised.
- Native ADB gives substantial access to the shared test phone. This is for trusted people, not a
  multi-tenant phone isolation system. Revocation cannot undo commands already executed or jobs a
  user legitimately started on the test device.
- Database and generated key map are separate files/directories. Only the dedicated key-helper
  account reads the generated policy. Put secrets out of version control and rotating them is a
  deployment responsibility. Do not back up or restore an authorization DB while live SSH tunnels
  from a newer allocation epoch still exist.
