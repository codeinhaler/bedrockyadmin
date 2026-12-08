# Bedrock Admin: a web admin for a Minecraft Bedrock server

A small web app for a Bedrock Dedicated Server running in Docker
(`itzg/minecraft-bedrock-server`). Features:

- **Online players** with a refresh button (it runs `list` on the server)
- **Gamemode**: one click per player to set Creative or Survival, or set Survival / Creative / Adventure / Spectator for all selected players at once
- **Teleport** one or more selected players to another player (`tp "A" "B"`)
- **Accounts** for several people, with two roles:
  - `operator`: players page only
  - `admin`: also manages accounts and can send any console command
- **Activity log** showing who sent which command and when

Stack: Python 3.12, Flask, SQLite, Paramiko (SSH) or the Docker SDK, plain HTML, no build step.

## How it talks to the server

There are two ways to connect, and you pick one with `MC_BACKEND` in `.env`:

| | `ssh` (default) | `docker` |
|---|---|---|
| How | Logs in to the image's built-in SSH console (`ENABLE_SSH=true`, port 2222) and sends the command | Runs `docker exec bedrock send-command "<command>"` and reads replies from the container log |
| Needs | `ENABLE_SSH` and `RCON_PASSWORD` on the Bedrock container (already in the compose file) | Bedrock container with `stdin_open` + `tty`, and the Docker socket mounted into the web admin |
| Security | Web admin can only reach the Minecraft console | Web admin gets root-level control of the host through Docker |
| Good for | New setups using this compose file | An existing Bedrock container you don't want to recreate |

To see who's online, the app sends `list` and picks out `There are X/Y players online:`
plus the line of names after it.

## Run it (Docker Compose, recommended)

The web admin runs as the `webadmin` service in the repository's root
[`docker-compose.yml`](../docker-compose.yml), next to the Bedrock server and the backup container.
Follow [docs/SETUP.md](../docs/SETUP.md). In short:

```bash
cd bedrockyadmin            # repository root
cp .env.example .env
nano .env                   # set SECRET_KEY, ADMIN_PASSWORD and CONSOLE_PASSWORD
docker compose up -d --build
```

Open `http://127.0.0.1:8080` on the host (set `WEBADMIN_BIND=0.0.0.0` in `.env` to reach it from your LAN)
and log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD`. Then add accounts for the others under **Accounts**.

A quick way to make a `SECRET_KEY`: `python3 -c "import secrets; print(secrets.token_hex(32))"`

### Switching to the docker backend

1. Set `MC_BACKEND=docker` in `.env`.
2. Uncomment the `/var/run/docker.sock` line in `docker-compose.yml`.
3. Run `docker compose up -d`.

### Already have a Bedrock container running?

Remove the `bedrock:` service from the root `docker-compose.yml` (and the `depends_on` entries).

- **ssh:** add `ENABLE_SSH=true` and `RCON_PASSWORD=<password>` to your container and recreate it. Put both containers on the same Docker network, and set `CONSOLE_HOST` to your container's name.
- **docker:** set `MC_CONTAINER` to your container's name (`docker ps` shows it), and make sure the container runs with stdin and tty. To check it works:

  ```bash
  docker exec <your-container> send-command list
  docker logs --tail 5 <your-container>
  ```

  If `send-command` says `unable to find bedrock server process`, or nothing shows up in the log, recreate the container with `stdin_open: true` and `tty: true`.

## Try it without a Minecraft server

```bash
python3 -m venv venv && ./venv/bin/pip install -r requirements.txt
MC_BACKEND=fake ADMIN_PASSWORD=testtest SECRET_KEY=dev ./venv/bin/python app.py
# open http://localhost:8080, log in as admin / testtest
```

Fake mode shows three pretend players (Steve, Alex, Kid Builder).

Tests (run from this folder): `./venv/bin/python tests/test_app.py` and `./venv/bin/python tests/test_ssh.py`

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `SECRET_KEY` | random at each start | Signs login cookies. Set it, or everyone gets logged out on restart |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / random (printed in the log) | First admin account, only used when there are no accounts yet |
| `MC_BACKEND` | `docker` (compose sets `ssh`) | `ssh`, `docker`, or `fake` for the pretend server |
| `CONSOLE_HOST` / `CONSOLE_PORT` | `bedrock` / `2222` | ssh backend: where the SSH console is |
| `CONSOLE_PASSWORD` | – | ssh backend: same value as `RCON_PASSWORD` on the Bedrock container |
| `CONSOLE_PASSWORD_FILE` | `/mcdata/.remote-console.yaml` | ssh backend: read the password from the server's data folder if `CONSOLE_PASSWORD` is empty |
| `MC_CONTAINER` | `bedrock` | docker backend: name of the Bedrock container |
| `DB_PATH` | `data/webadmin.db` | SQLite file with accounts and the activity log |
| `COOKIE_SECURE` | `0` | Set to `1` when served over HTTPS |

## Security notes (please read)

- With the docker backend, **mounting the Docker socket gives this app root-level control of the host.** The ssh backend avoids that. Either way, only let people you trust log in, and use strong passwords.
- Don't expose port 8080 straight to the internet. Keep it on your LAN or VPN, or put it behind a reverse proxy with HTTPS (Caddy, nginx) and set `COOKIE_SECURE=1`.
- There's no limit on login attempts yet.

## Known limits of this first version

- Gamemode isn't shown per player: Bedrock's console has no simple command that reports it.
- Command replies (like "No targets matched") show up in the server log, not on the page.
- The player list is fetched each time the page loads, which takes about a second.
