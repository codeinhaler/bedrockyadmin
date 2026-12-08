# Setup guide: Bedrock server + web admin on Docker

Three containers, one `docker-compose.yml` in the repository root:

| Service    | Image / build                     | Job |
|------------|-----------------------------------|-----|
| `bedrock`  | `itzg/minecraft-bedrock-server`   | The game server. Remote console over SSH on port 2222 (internal only). |
| `webadmin` | built from `./webadmin`           | Bedrock Admin: players, gamemode, teleport, accounts, activity log. |
| `backup`   | `kaiede/minecraft-bedrock-backup` | Safe live backups to `.mcworld` files, nightly and when the last player leaves. |

## 1. Prepare the Linux host

1. Install Docker Engine and the Compose plugin: https://docs.docker.com/engine/install/
2. Open **UDP 19132** in the host firewall (e.g. `sudo ufw allow 19132/udp`) and forward it on your router if players join from outside your network.

## 2. Configure

```bash
git clone https://github.com/codeinhaler/bedrockyadmin.git
cd bedrockyadmin
cp .env.example .env
openssl rand -hex 24   # paste into CONSOLE_PASSWORD
openssl rand -hex 32   # paste into SECRET_KEY
nano .env              # also ADMIN_PASSWORD, server name, game mode, timezone
```

If you change `LEVEL_NAME`, change the world path in `backup/config.yml` to match.

## 3. Start

```bash
docker compose up -d --build
docker compose logs -f bedrock     # wait for "Server started."
```

Players connect to `<host IP>` port `19132`.

## 4. Open the web admin

By default it listens on `127.0.0.1:8080`, so only the host itself can reach it.

- **From the host:** `http://127.0.0.1:8080`
- **From another machine, via SSH tunnel:** `ssh -L 8080:127.0.0.1:8080 you@server`, then open `http://localhost:8080`
- **From your LAN:** set `WEBADMIN_BIND=0.0.0.0` in `.env` and run `docker compose up -d`
- **From the internet:** put a reverse proxy with HTTPS in front (Caddy, nginx), and set `COOKIE_SECURE=1`. Don't publish port 8080 directly.

Log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD` and add accounts for the others under **Accounts**. Details on roles, backends and settings: [webadmin/README.md](../webadmin/README.md).

### Console backend

`MC_BACKEND=ssh` (default) logs in to the server's SSH console. `MC_BACKEND=docker` uses `docker exec bedrock send-command` instead; for that, also uncomment the `/var/run/docker.sock` line in `docker-compose.yml`. The Docker socket gives the web admin root-level control of the host, so prefer ssh.

### Fallback consoles (no web admin needed)

```bash
docker exec bedrock send-command gamemode survival Steve   # output shows in `docker compose logs bedrock`
docker attach bedrock                                       # interactive console; detach with Ctrl-p Ctrl-q
```

## 5. Backups

- Backups land in `./backups` as `.mcworld` files, which you can also open directly in the Minecraft client.
- Schedule: nightly at 04:00 and when the last player logs out (at most every 3 hours).
- Retention: everything for 2 days, then one per day for 14 days.
- Copy `./backups` off the machine too (rsync, cloud storage). A backup on the same disk does not survive a dead disk.
- Also back up `./webadmin-data` (web accounts and activity log).

**Restore:** `docker compose stop bedrock`, move `data/worlds/world` aside, unzip the `.mcworld` file into `data/worlds/world`, then `docker compose start bedrock`.

## 6. Updating

```bash
git pull
docker compose pull && docker compose up -d --build
```

With `BEDROCK_VERSION=LATEST`, the server downloads the newest Bedrock release on restart. Players on older clients cannot join until they update.

## Security notes

- The SSH console (2222) is **not** published to the host. Only containers in this compose project reach it.
- The web admin listens on **127.0.0.1 only** unless you change `WEBADMIN_BIND`.
- There is no limit on login attempts yet. Only let people you trust log in, and use strong passwords.
- `.env` holds your passwords and is git-ignored. Never commit it.

## Guesses to verify on first run

1. **SSH console password.** With `RCON_PASSWORD` set, the image uses it for the SSH console and writes it to `data/.remote-console.yaml`, which the backup container reads. If the web admin or backups can't log in, check `cat data/.remote-console.yaml`.
2. **Bedrock SSH support.** If `data/.remote-console.yaml` never appears, the image version may not support `ENABLE_SSH`; switch the web admin to `MC_BACKEND=docker` as a fallback.
3. **Backup config path.** `backup/` is mounted at `/config` in the backup container based on its wiki. If its logs say no config was found, move `config.yml` into `./backups/` instead.
4. **`ALLOW_CHEATS`.** Set to `true` so ops can use gamemode/tp in-game. Console commands from the web admin work either way.
