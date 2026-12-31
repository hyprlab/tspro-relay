# Changelog

All notable changes to TS Pro Relay are documented here. The format is
based on [Keep a Changelog](https://keepachangelog.com/), and this
project adheres to [Semantic Versioning](https://semver.org/).

## Unreleased

## [2.3.0] - 2026-12-31

### Added
- **Two-factor sign-in.** Signing in can ask for a code from an authenticator app after the password, as in TS Pro. Set it up in Settings › Two-factor, which also gives ten recovery codes that each work once.
- New users, and the owner of a new install, must have two-factor and set it up at their first sign-in. Existing accounts stay as they are until someone turns it on. Whoever has it can't turn it off.
- In Settings › Users you can require two-factor of another user, or reset it for someone who lost their phone. `flask mfa-reset` does the same from the server when nobody can sign in.
- **Account photo.** Settings › Your account sets a photo for your account, shown in the sidebar and in the list of users in place of the initial. The browser crops and shrinks it before sending it.

### Changed
- Sign out asks first, in a small box above the account card, as it sits next to the Settings button.

## [2.2.0] - 2026-12-26

### Added
- `inline_images` on `POST /api/send`: pictures the HTML body names are sent inside the email, so the logos in TS Pro's emails show without being loaded from the web. A later version of TS Pro sends the field; emails from earlier ones are unchanged.

## [2.1.1] - 2026-12-23

### Fixed
- The relay and another app at the same address on a different port no longer sign each other out. Everyone signs in once more after this update.

## [2.1.0] - 2026-12-13

### Changed
- SMTP delivery, API key and Send a test are pages of their own in the sidebar, at /smtp, /api-key and /test, and are no longer sections of the Settings dialog.
- Login protection is no longer listed in the sidebar: it stays in Settings, opened from the gear button or the status card.

## [2.0.1] - 2026-12-13

### Changed
- Settings and the log page say "TS Pro" where they said "the portal".

## [2.0.0] - 2026-12-13

The major version marks the new interface and users. Nothing breaks: the
API TS Pro calls, the environment variables, the data volume and the port
are unchanged, and an existing install updates in place.

### Added
- **More than one user.** Settings › Users lists everyone who can sign in
  and adds new users with a starting password, which they are asked to
  change at their first sign-in unless you untick that. Every user is an
  admin. One of them is the owner, whose account can't be deleted; the
  owner can hand ownership to another user. The account from earlier
  versions becomes the owner. Deleting a user, or changing a password,
  signs that account out everywhere.
- **Light and dark appearance.** The interface follows the device by
  default; the sun and moon button in the account card, or Settings ›
  Appearance, picks one for this browser.
- **Filter the Transaction Log by status.** The Overview counts (Total,
  Sent, Failed, Unauthorized, Rate limited) show only that status when
  selected. Rate-limited sign-in attempts now have a count of their own.

### Changed
- **The interface is redesigned to match TS Pro**: the same typeface,
  colors, sidebar, account card, buttons and status pills. Settings is
  now a dialog over the log, with SMTP delivery, API key, Send a test,
  Your account, Users, Login protection, Appearance and About sections; a save
  returns to the section it came from. The sidebar shows whether SMTP is
  set up and whether Turnstile is on.
- Confirmations (clearing the log, generating a new API key) use the
  relay's own dialog, and messages appear as notices in the corner.
- The sign-in page is split in two: the relay's mark floating over the
  isometric grid from the gettspro.com hero on one side, the form on the
  other. The relay has its own logo, favicon and home-screen icon: the TS
  Pro mark in gold.
- The test email's subject is now "TS Pro Relay test email".
- Upgrading signs everyone out once, because sessions now belong to an
  account. Going back to 1.0.0 still works and signs in as the owner.

### Fixed
- Signing out from a page left open while you signed in again elsewhere
  showed "CSRF token invalid". It now just signs you out, and any other
  form on an out-of-date page says so and changes nothing instead of
  showing an error page.
- Opening the sign-in page while already signed in showed an empty page;
  it now goes to the Transaction Log.

## [1.0.0] - 2026-12-12

### Security
- **Stored secrets are AES-256-GCM.** The SMTP password, the API key and the
  Turnstile secret were Fernet tokens, which use a 128-bit AES key. They are
  re-encrypted at the first start of this version, under a key derived from
  the same `RELAY_SECRET_KEY`, so there is nothing to re-enter. The database
  is copied to `relay-before-1.0.db` in the data volume first: an earlier
  release cannot read the new values, so going back means putting that copy
  back as `relay.db`. Delete the copy once you are settled.
- **The session cookie is signed with HMAC-SHA512** in place of HMAC-SHA1.
  The admin is signed out once by the upgrade.

### Changed
- The next release is 1.0.0, and version numbers follow Semantic Versioning
  strictly from there: a change that the API, the environment variables, the
  data volume or the port can't take without help raises the major version.
  Releases up to 0.2.2 keep their numbers.

## [0.2.2] - 2026-09-14

Dependency maintenance release. No functional or configuration changes.

### Security
- **cryptography ≥ 50.0.1** (was pinned to 48.0.1), clearing
  **GHSA-g6cj-pr64-35w5** (high): PKCS#7 `EnvelopedData` decryption
  exposed a Bleichenbacher oracle through distinguishable errors and
  timing. The advisory covers `>= 44.0.0, < 50.0.0`, so the previous
  `<49` ceiling was itself blocking the fix. The relay only uses Fernet,
  HKDF and SHA-256 and never calls the PKCS#7 APIs, so no deployment
  was exploitable through this path, but the vulnerable code shipped in
  the image.

### Changed
- **gunicorn ≥ 26.2.0** (was pinned to 23.0.0). No advisory applied to
  23.0.0; this clears three majors of accumulated upstream fixes and
  keeps the ceiling from going stale again.
- Flask stays at ≥ 3.1.3: already current, no advisories outstanding.
- `--no-control-socket` added to the container's gunicorn command.
  gunicorn 24 introduced a control socket that defaults to
  `$XDG_RUNTIME_DIR/gunicorn.ctl` and falls back to `$HOME/.gunicorn/`.
  The image's `relay` user is created with `useradd -M` and has no home
  directory, so 26.x logged `Control server error: [Errno 13] Permission
  denied: '/home/relay'` on every start. Serving was unaffected, but the
  interface is unused here and an unexposed one is one less thing to
  reason about.

`pip-audit` is clean against the updated pins.

## [0.2.1] - 2026-07-31

### Changed
- **`X-Forwarded-For` is trusted as-is again by default** (0.1.x
  behavior), so Transaction Log client IPs work out of the box behind a
  reverse proxy. 0.2.0 ignored the header unless `RELAY_TRUSTED_PROXIES`
  was configured, which logged the docker gateway (172.x) instead of the
  real client on typical single-proxy deployments whose compose files
  don't yet pass that variable through. `RELAY_TRUSTED_PROXIES` remains
  available as an opt-in: when set, the header is honoured only from
  those proxy addresses, making logged IPs spoof-proof.

## [0.2.0] - 2026-07-31

Security-focused release following an internal security review. Existing
installs upgrade in place: stored secrets are transparently re-encrypted
on first boot, and accounts still using the seeded default password are
forced to change it at next login.

### Security
- **No more `admin/admin` fallback.** `docker-compose.yml` now refuses to
  start without `RELAY_ADMIN_PASSWORD` (same pattern as
  `RELAY_SECRET_KEY`). If an account is ever seeded with (or still
  carries) the default password, the UI forces a password change at
  login before anything else can be done.
- **Dependency upgrades** clearing all known advisories (`pip-audit`
  clean): Flask ≥ 3.1.3 (PYSEC-2026-2151) and cryptography ≥ 48.0.1
  (PYSEC-2026-1284, PYSEC-2026-2141, PYSEC-2026-35, GHSA-537c-gmf6-5ccf).
  A GitHub Actions workflow now runs `pip-audit` on every push/PR and
  weekly.
- **Open-redirect fix** on the login `next` parameter
  (scheme-relative `//host` URLs were previously accepted).
- **Rate limiting**: login lockout after 5 failed attempts/minute per IP,
  and a per-IP ceiling on `/api/send` (`RELAY_SEND_PER_HOUR`, default 60,
  `0` disables) that also bounds API-key guessing. Throttling events
  appear in the Transaction Log as `rate_limited`.
- **Hardened key handling**: the relay refuses to boot without
  `RELAY_SECRET_KEY` (no more silent insecure fallback), warns when it is
  shorter than 32 chars, and derives the session + Fernet keys via HKDF
  instead of raw SHA-256. Secrets stored by earlier releases are
  re-encrypted automatically at startup.
- **Security response headers** on every response: a strict
  `Content-Security-Policy` (inline UI scripts moved to `static/app.js`;
  the Turnstile allowance is added only on the login page when enabled),
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and
  `Referrer-Policy: no-referrer`. HSTS is documented for the
  TLS-terminating proxy.
- **`X-Forwarded-For` is no longer trusted unconditionally**: logged
  client IPs use the direct peer unless the request came from
  `RELAY_TRUSTED_PROXIES` (comma-separated IPs/CIDRs).
- **SMTP error hygiene**: API callers now get a generic
  `"SMTP delivery failed"`; upstream error detail (hostnames, banners) is
  kept to the internal log and a length-capped copy in the admin-only
  Transaction Log.
- **Container hardening**: the image runs as an unprivileged `relay`
  user (uid 1000); the test stack binds the relay UI to localhost only,
  requires an env-provided admin password, and pins Mailpit by digest.
- **Endpoint minimization**: `/healthz` now returns `{"ok": true}` only
  (configuration state moved behind the authenticated `/api/health`);
  oversized `/api/send` bodies are rejected from `Content-Length` before
  the payload is read, and attachments are size-checked before base64
  decoding.
- **Misc hardening**: 100-recipient cap per message, constant-time admin
  username comparison, Turnstile `hostname` verification, and a
  `settings_audit` table recording settings/credential changes and log
  clears (who / when / from where).

## [0.1.2] - 2026-07-04

### Changed
- **Project moved to the `hyprlab` organization.** The source repo is now
  [`hyprlab/tspro-relay`](https://github.com/hyprlab/tspro-relay) on GitHub
  and the published image is [`hyprlab/tspro-relay`](https://hub.docker.com/r/hyprlab/tspro-relay)
  on Docker Hub. All references to the former `viibeware` account have been
  updated. No code or behavior changes; pull `hyprlab/tspro-relay:latest`
  (or `:0.1.2`) and recreate the container.

## [0.1.1] - 2026-05-31

### Added
- **Authenticated health probe** (`GET /api/health`): Bearer-authenticated,
  returns `{ok, configured, smtp_host_set, version}`. Trusted Servants
  Pro calls it to validate the relay URL **and** the shared API key
  behind its "Test connection" status pill (Settings → Domain / Email),
  without sending a message. Unlike `/healthz`, which stays unauthenticated
  for liveness checks, this rejects a missing or incorrect key with `401`,
  and reports whether the relay's own upstream SMTP delivery is configured.

## [0.1.0] - 2026-05-30

Initial public release.

### Added
- **JSON send API** (`POST /api/send`) consumed by Trusted Servants
  Pro: Bearer-authenticated, accepts plain-text + HTML bodies,
  Reply-To, and base64 attachments; delivers via the configured upstream
  SMTP server.
- **Admin web interface** with a session login:
  - **Transaction Log**: every send and unauthorized attempt, with
    status badges and total / sent / failed / unauthorized counters.
  - **Settings**: upstream SMTP server, one-click API key
    (reveal / copy / regenerate), allowed-sender allowlist, attachment
    size limit, send-test-email button, and admin credentials.
- **Cloudflare Turnstile** bot protection (optional) on the login page,
  configurable from Settings.
- **Encryption at rest** (Fernet) for the SMTP password and API key,
  keyed from `RELAY_SECRET_KEY`.
- `GET /healthz` unauthenticated liveness probe.
- SQLite storage on a `/data` volume with additive, race-safe startup
  migrations.
- Static-asset cache busting (`?v=<mtime>`) so UI changes appear on a
  normal refresh.
- Dockerfile (gunicorn) + `docker-compose.yml` for production and
  `docker-compose.test.yml` (with a Mailpit sink) for local end-to-end
  testing.
- Branded UI matched to Trusted Servants Pro (TS Pro logo, gold accent).

[0.2.2]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.2.2
[0.2.1]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.2.1
[0.2.0]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.2.0
[0.1.2]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.1.2
[0.1.1]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.1.1
[0.1.0]: https://github.com/hyprlab/tspro-relay/releases/tag/v0.1.0
