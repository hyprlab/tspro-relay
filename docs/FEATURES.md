# Features

Everything TS Pro Relay does. The [README](../README.md) has the short
version, and [DOCUMENTATION.md](DOCUMENTATION.md) covers setting things up.

**Contents**

- [How it works](#how-it-works)
- [Sending](#sending)
- [Transaction Log](#transaction-log)
- [SMTP delivery, API key and test email](#smtp-delivery-api-key-and-test-email)
- [Users and settings](#users-and-settings)
- [Security](#security)
- [Running it](#running-it)

## How it works

TS Pro Relay lets [Trusted Servants Pro](https://hub.docker.com/r/hyprlab/trusted-servants-pro)
send email from hosts that block outbound SMTP ports (25/465/587), most
notably DigitalOcean droplets, but also many other cloud providers.

Instead of connecting to an SMTP server directly, TS Pro POSTs each message as
JSON to the relay over HTTPS, behind a reverse proxy. The relay runs somewhere
with SMTP egress and does the delivery. SMTP credentials live only on the
relay, never in TS Pro's database.

```
TSP app  ──HTTPS──▶  TS Pro Relay  ──SMTP:587/465──▶  mail server
(no SMTP egress)     (this repo)                      (Gmail, SES, …)
```

## Sending

- One JSON API, `POST /api/send`, authenticated with a Bearer API key
  ([API.md](API.md)).
- Messages carry a plain-text body, an optional HTML body, a Reply-To and
  attachments.
- Pictures an HTML body names, such as a logo, can travel inside the email, so
  they show without being loaded from the web.
- `GET /api/health` lets TS Pro check the relay URL and the API key behind its
  "Test connection" status without sending a message. `GET /healthz` is an
  unauthenticated liveness probe.
- SMTP delivery over STARTTLS, SSL/TLS or a plain connection, to any port.
- A message is capped at 100 recipients, and attachments at a size you set
  (25 MB by default).

## Transaction Log

- Every send, and every unauthorized or rate-limited attempt, with its status,
  sender, recipients, subject, the number of attachments, the client IP and
  any error.
- Overview counts for Total, Sent, Failed, Unauthorized and Rate limited, each
  of which filters the log to that status when selected.
- The sidebar shows a count of failed sends.
- SMTP error detail appears here only, never in API responses.
- The log can be cleared from the page.

## SMTP delivery, API key and test email

Each is a page of its own in the sidebar.

- **SMTP delivery**: the upstream SMTP host, port, security, username and
  password, the default From email and name, an allowed-sender list (Allowed
  From), and the maximum attachment size.
- **API key**: reveal, copy or generate a new key in one click.
- **Send a test**: sends a test email through the configured server. The
  result also appears in the Transaction Log.
- The sidebar shows whether SMTP is set up and whether Turnstile is on.

## Users and settings

Settings is a dialog opened from the gear in the account card.

- **Your account**: change your username and password, and set a photo, shown
  in the sidebar and in the list of users. The browser crops and shrinks it
  before sending it.
- **Two-factor**: a code from any authenticator app (2FAS, Google
  Authenticator, 1Password and the like) after the password. Setting it up
  gives ten recovery codes that each work once, for a lost phone; a new set
  replaces them. Whoever has it can't turn it off.
- **Users**: everyone who can sign in. New users get a starting password,
  which they are asked to change at their first sign-in unless that is
  unticked. Every user is an admin. One of them is the owner, whose account
  can't be deleted; the owner can hand ownership to another user. Deleting a
  user, or changing a password, signs that account out everywhere. New users
  set up two-factor at their first sign-in; you can require it of an earlier
  account, or reset it for someone who is locked out.
- **Login protection**: optional Cloudflare Turnstile bot protection on the
  sign-in page.
- **Appearance**: light or dark, or follow the device. The sun and moon button
  in the account card switches too.
- **Sign out**, in the account card, asks before it signs you out.
- **About**: the version, with links to its release notes, the source code and
  the issue tracker.

The interface matches TS Pro: the same typeface, colors, sidebar, account
card, buttons and status pills.

## Security

- Configuration and the log are stored in a SQLite database on the `./data`
  volume. The SMTP password, the API key and the Turnstile secret are
  encrypted at rest with AES-256-GCM, under a key derived from
  `RELAY_SECRET_KEY`.
- A forced password change whenever an account carries the seeded default
  password.
- Two-factor sign-in, required of the first account and of every user added
  after it.
- Login lockout after 5 failures a minute per IP, and a per-IP ceiling on
  `/api/send` (`RELAY_SEND_PER_HOUR`).
- Security response headers on every page, and a record of settings and
  credential changes in the database.

The full list, and what an operator should do, is in
[SECURITY.md](SECURITY.md).

## Running it

- One Docker image, [`hyprlab/tspro-relay`](https://hub.docker.com/r/hyprlab/tspro-relay),
  serving the interface and the API on one port.
- The container runs as an unprivileged user.
- Configured from the web interface: only the secret key and the first
  account come from the environment ([environment variables](DOCUMENTATION.md#environment-variables)).
