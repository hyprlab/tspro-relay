<p align="center">
  <img src="static/img/logo_relay.svg" width="120" alt="TS Pro Relay logo">
</p>

<h1 align="center">TS Pro Relay</h1>

<p align="center">
  An outbound email relay for Trusted Servants Pro.
</p>

<p align="center">
  <a href="https://hyprlab.co">Website</a> ·
  <a href="docs/FEATURES.md">Features</a> ·
  <a href="docs/DOCUMENTATION.md">Documentation</a> ·
  <a href="https://github.com/hyprlab/tspro-relay/releases">Releases</a> ·
  <a href="https://hub.docker.com/r/hyprlab/tspro-relay">Docker Hub</a>
  <br>
  <img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue">
</p>

---

TS Pro Relay lets [Trusted Servants Pro](https://hub.docker.com/r/hyprlab/trusted-servants-pro)
send email from hosts that block outbound SMTP ports (25/465/587), such as
DigitalOcean droplets. TS Pro POSTs each message as JSON to the relay over
HTTPS, and the relay, running somewhere with SMTP egress, delivers it. SMTP
credentials live only on the relay, never in TS Pro's database.

## Features

- One JSON API that TS Pro calls with a Bearer API key, for plain-text and
  HTML messages with attachments.
- Delivery through any SMTP server over STARTTLS, SSL/TLS or a plain
  connection.
- A Transaction Log of every send and every unauthorized or rate-limited
  attempt, with counts that filter it by status.
- SMTP delivery, API key and Send a test are pages of their own, set up from
  the browser without editing JSON or environment files.
- An optional allowed-sender list, so a leaked key can't spoof arbitrary
  addresses.
- A size limit for attachments and a cap of 100 recipients per message.
- Several users, all admins, one of them the owner.
- Stored secrets are encrypted at rest with a key derived from
  `RELAY_SECRET_KEY`.
- Two-factor sign-in with an authenticator app, and account photos.
- Login lockout, a per-IP send ceiling and optional Cloudflare Turnstile on
  the sign-in page.
- Light and dark appearance that follows the device, in the style of TS Pro.

**[All features →](docs/FEATURES.md)**

## Installing

TS Pro Relay needs Docker with Docker Compose. Make a directory, put in it the
`docker-compose.yml` and `.env` from [docs/INSTALLING.md](docs/INSTALLING.md),
and start it:

```bash
mkdir tspro-relay && cd tspro-relay
# add docker-compose.yml and .env from docs/INSTALLING.md, then:
docker compose up -d
```

The relay (UI + API) is now on **port 8026**. Open `http://<host>:8026`,
sign in, fill in your SMTP server on the **SMTP delivery** page and copy
the key from the **API key** page, both in the sidebar.

The login cookie and the Bearer API key must never cross plain HTTP: before
it faces the internet, put a TLS-terminating reverse proxy in front of port
8026 and point the TSP app at the `https://` URL
([TLS in production](docs/DOCUMENTATION.md#tls-in-production)).

## Documentation

| | |
| --- | --- |
| [Features](docs/FEATURES.md) | The full feature list |
| [Installing](docs/INSTALLING.md) · [Documentation](docs/DOCUMENTATION.md) | Installing, TLS, connecting the TSP app, environment variables, upgrading, the local test stack |
| [API](docs/API.md) | `POST /api/send`, `GET /api/health`, `GET /healthz` |
| [Security](docs/SECURITY.md) | What the relay defends against, the operator checklist, reporting a problem |
| [Contributing](docs/CONTRIBUTING.md) · [Releasing](docs/RELEASING.md) · [Credits](docs/CREDITS.md) | Commits, credit, and how releases are made |
| [Changelog](CHANGELOG.md) | What changed in each release |

## Privacy

The relay's settings, users and Transaction Log stay in `relay.db` in its data
volume. The log keeps each message's sender, recipients, subject and the
client IP, not its body or attachments. The relay sends mail only to the SMTP
server you configure, sends no telemetry, and makes no other requests except
to Cloudflare to confirm a sign-in when Turnstile is turned on.

## AI notice

TS Pro Relay is built by a human maintainer who uses generative AI as a
development tool. The maintainer decides what gets built, reviews the results,
tests every release and signs off on everything that ships. The app itself
contains no AI and makes no requests to AI services.

Bug reports and pull requests are welcome whether or not AI tools were
involved, and everything merged is reviewed by a person.

## Contributing

TS Pro Relay is maintained by Hyprlab with the help of the open source
community. Bug reports, feature requests and code are all welcome, and a clear
bug report is often as useful as a patch.
**[How to contribute →](docs/CONTRIBUTING.md)**

## Contact & support

- Website: [hyprlab.co](https://hyprlab.co)
- Issues: [github.com/hyprlab/tspro-relay/issues](https://github.com/hyprlab/tspro-relay/issues)
- Email: [hyprlab@proton.me](mailto:hyprlab@proton.me)
- Security issues: see [SECURITY.md](docs/SECURITY.md)
- [Buy me a coffee](https://buymeacoffee.com/hyprlab)

## License

TS Pro Relay is free software, licensed under the **GNU Affero General Public
License v3.0 or later** ([AGPL-3.0-or-later](LICENSE)): if you run a modified
version as a network service, the AGPL requires you to offer your users the
corresponding source. The typeface, icons and logo it bundles are listed in
[docs/CREDITS.md](docs/CREDITS.md#third-party-work).

© 2026 Hyprlab
