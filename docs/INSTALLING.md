# Installing

The published image is on Docker Hub as
[`hyprlab/tspro-relay`](https://hub.docker.com/r/hyprlab/tspro-relay).
You don't need to clone this repo to run it, just a `docker-compose.yml`
and a `.env`. All it needs is Docker with Docker Compose.

**Contents**

- [1. Create a working directory](#1-create-a-working-directory)
- [2. Create `docker-compose.yml`](#2-create-docker-composeyml)
- [3. Create `.env`](#3-create-env)
- [4. Start it](#4-start-it)
- [Before it faces the internet](#before-it-faces-the-internet)

## 1. Create a working directory

```bash
mkdir tspro-relay && cd tspro-relay
```

## 2. Create `docker-compose.yml`

```yaml
services:
  relay:
    image: hyprlab/tspro-relay:latest
    # The relay serves BOTH the admin UI and the JSON send API on one port.
    # In production put a TLS-terminating reverse proxy in front (see below)
    # and have the TSP app POST to the https:// URL.
    ports:
      - "0.0.0.0:8026:8000"
    environment:
      # Signs sessions AND derives the at-rest encryption key for the
      # stored SMTP password + API key. REQUIRED: set a long random value.
      #   python -c "import secrets; print(secrets.token_urlsafe(48))"
      - RELAY_SECRET_KEY=${RELAY_SECRET_KEY:?set RELAY_SECRET_KEY in .env}
      # First-boot owner login (ignored once accounts exist).
      # REQUIRED: there is no admin/admin fallback.
      - RELAY_ADMIN_USER=${RELAY_ADMIN_USER:-admin}
      - RELAY_ADMIN_PASSWORD=${RELAY_ADMIN_PASSWORD:?set RELAY_ADMIN_PASSWORD in .env}
      - RELAY_LOG_LEVEL=${RELAY_LOG_LEVEL:-INFO}
      # Set to 1 ONLY for local HTTP testing without TLS.
      - RELAY_INSECURE_COOKIES=${RELAY_INSECURE_COOKIES:-}
      # Reverse proxies (IPs/CIDRs) whose X-Forwarded-For may be trusted
      # for logged client IPs. Leave blank to log the direct peer.
      - RELAY_TRUSTED_PROXIES=${RELAY_TRUSTED_PROXIES:-}
      # Per-IP ceiling on /api/send requests per hour (0 disables).
      - RELAY_SEND_PER_HOUR=${RELAY_SEND_PER_HOUR:-60}
    volumes:
      - ./data:/data        # relay.db (settings, admin, transaction log)
    restart: unless-stopped
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=5).status==200 else 1)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
```

## 3. Create `.env`

```bash
# Signs login sessions AND encrypts the stored SMTP password + API key.
# REQUIRED. Generate a strong value:
#   python -c "import secrets; print(secrets.token_urlsafe(48))"
RELAY_SECRET_KEY=replace-with-a-long-random-value

# First-boot owner login (change the password from the UI afterwards).
# REQUIRED: the container refuses to start without a password.
RELAY_ADMIN_USER=admin
RELAY_ADMIN_PASSWORD=change-me-on-first-login
```

## 4. Start it

```bash
docker compose up -d
```

The relay (UI + API) is now on **port 8026**. Open `http://<host>:8026`,
sign in, fill in your SMTP server on the **SMTP delivery** page and copy
the key from the **API key** page, both in the sidebar.

> **Building from source instead?** Clone this repo and use
> `image:` → `build: .` in the compose file, then
> `docker compose up -d --build`.

## Before it faces the internet

The login cookie and the Bearer API key must never cross plain HTTP. Put a
TLS-terminating reverse proxy in front of port 8026, then point the TSP app at
the `https://` URL in **Settings → Domain / Email**. The proxy examples are in
[TLS in production](DOCUMENTATION.md#tls-in-production), the TSP app settings
in [Configure the TSP app](DOCUMENTATION.md#configure-the-tsp-app), and the
operator checklist in [SECURITY.md](SECURITY.md#operator-checklist).
Upgrading is covered in [DOCUMENTATION.md](DOCUMENTATION.md#upgrading).
