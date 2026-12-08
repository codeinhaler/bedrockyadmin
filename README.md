# bedrockyadmin

A self-hosted Minecraft **Bedrock** server with a web admin, running on Linux with Docker Compose.

- **Game server:** [`itzg/minecraft-bedrock-server`](https://github.com/itzg/docker-minecraft-bedrock-server)
- **Web admin (Bedrock Admin):** Flask app in [`webadmin/`](webadmin/). See online players, set gamemode, teleport one or more players to another player, multiple accounts with roles, activity log.
- **Backups:** [`kaiede/minecraft-bedrock-backup`](https://github.com/Kaiede/Bedrockifier) makes live `.mcworld` backups nightly and when the last player leaves.

## Quick start

```bash
git clone https://github.com/codeinhaler/bedrockyadmin.git
cd bedrockyadmin
cp .env.example .env
nano .env                       # set CONSOLE_PASSWORD, SECRET_KEY, ADMIN_PASSWORD, server name, etc.
docker compose up -d --build
docker compose logs -f bedrock  # wait for "Server started."
```

- Players connect to `<host IP>` port **19132/udp** (open it in your firewall/router).
- The web admin is at `http://127.0.0.1:8080` on the host. Log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD`, then add accounts for the others.

Full guide (firewall, LAN access, backups and restore, updating, security): [docs/SETUP.md](docs/SETUP.md).

## Repository layout

```
docker-compose.yml   bedrock + webadmin + backup
.env.example         settings template, copy to .env (never commit .env)
backup/config.yml    backup schedule and retention
webadmin/            the web admin app (Flask, SQLite) with its own README and tests
docs/SETUP.md        step-by-step setup on a Linux host
docs/auth-design.md  target design for logins, roles and permissions
```

Created on first start (git-ignored): `data/` (worlds, server.properties), `backups/`, `webadmin-data/` (web accounts and activity log).

## Status

- The web admin v1 has two roles (`admin`, `operator`). [docs/auth-design.md](docs/auth-design.md) describes the planned four-role model (Owner, Admin, Moderator, Viewer); the two are not reconciled yet.
- Not yet tested end to end against a real Bedrock server. A few setup details are marked as guesses in [docs/SETUP.md](docs/SETUP.md#guesses-to-verify-on-first-run).
