# Security

## Reporting a problem

Report security problems privately, through GitHub's
[private vulnerability reporting](https://github.com/hyprlab/tspro-relay/security/advisories/new)
(Security, then "Report a vulnerability"), or by email to
hyprlab@proton.me. Please don't open a public issue.

Expect a reply within a week. A fix ships as an urgent patch release
([RELEASING.md](RELEASING.md#urgent-patches)), the reporter is credited in the
changelog unless they ask not to be, and an embargo the reporter proposes is
respected, ending when the fixed release ships. Serious issues get a GitHub
Security Advisory, and a CVE where one is warranted.

Only the latest release receives security fixes.

## What the relay defends against

- Sessions and at-rest encryption keys are HKDF-derived from
  `RELAY_SECRET_KEY`; the relay refuses to boot without one.
- Stored secrets (the SMTP password, the API key, the Turnstile secret) are
  encrypted with AES-256-GCM, and the session cookie is signed with
  HMAC-SHA512: 256-bit symmetric strength throughout, which a quantum
  computer does not reduce below a safe level.
- Connections out (to the SMTP server) and in (from TS Pro, through
  your reverse proxy) use TLS 1.3 with the hybrid post-quantum key exchange
  `X25519MLKEM768` whenever the other end offers it, so a recorded session
  can't be decrypted later by a quantum computer. Current Caddy and nginx
  with OpenSSL 3.5 offer it; whether your SMTP provider does is up to them.
- Forced password change whenever the admin account carries the seeded
  default password.
- Two-factor sign-in with an authenticator app (TOTP, RFC 6238). The owner of
  a new install and every user added later must have it; accounts from before
  2.3 have it once they turn it on or another user requires it. The secret is
  encrypted like the other stored secrets, recovery codes are kept as SHA-256
  hashes, and ten wrong codes in 15 minutes lock that account's second step
  whatever the IP.
- Login lockout (5 failures/minute per IP) and a per-IP `/api/send`
  ceiling (`RELAY_SEND_PER_HOUR`).
- Security response headers on every page (CSP, `X-Frame-Options`,
  `X-Content-Type-Options`, `Referrer-Policy`).
- 100-recipient cap per message; SMTP error details are kept out of API
  responses (they appear in the Transaction Log only).
- Settings/credential changes and log clears are recorded in a
  `settings_audit` table inside `relay.db` (who / when / from where).
- The container runs as an unprivileged user (uid 1000).

## Operator checklist

- Always run the UI + API behind TLS in production, and set **HSTS** at
  the reverse proxy ([TLS in production](DOCUMENTATION.md#tls-in-production)).
- **Populate the Allowed From list.** Blank accepts any sender, so set it
  so a leaked key can't spoof arbitrary addresses.
- Keep `RELAY_SECRET_KEY` long (32+ chars), random, and stable.
- Set `RELAY_TRUSTED_PROXIES` if you want Transaction Log IPs to be
  spoof-proof (by default the `X-Forwarded-For` header is trusted
  as-is).
- The API key is a plain bearer token with no replay protection: TLS
  end-to-end between the TSP app and the relay is what protects it.
- **Turn on two-factor** (Settings → Two-factor) for accounts from before 2.3,
  or require it of them in Settings → Users.
- Optionally enable **Cloudflare Turnstile** (Settings → Login
  protection) to challenge the sign-in page. The relay needs outbound
  HTTPS to `challenges.cloudflare.com` for verification, and verifies the
  token's `hostname` matches this relay.
