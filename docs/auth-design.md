# Logins and roles for the Minecraft web admin

Dec 8, 2026 · @enus

## Summary

The web admin uses its own username-and-password accounts with four fixed roles: Owner, Admin, Moderator and Viewer. Each role includes everything the role below it can do. Passwords are hashed with Argon2id, sessions live in secure cookies, and every action against the server is written to an audit log.

Assumptions, marked as guesses until confirmed:

- **Guess:** 2 to 10 people will log in, so fixed roles are enough and custom roles are not needed.
- **Guess:** web accounts are separate from Xbox/Minecraft gamertags; an account can optionally be linked to a gamertag for display.
- **Guess:** the admin is reachable over the internet (not only the home network), so login hardening matters.
- **Guess:** one Bedrock server for now; the model leaves room for per-server roles later.
- Commands reach the server through its console (for example `docker exec` with `send-command` in the itzg image), so the web app is the only thing that needs console access.

## Roles

Four roles, from most to least power. There is always at least one Owner; the last Owner cannot be demoted or deleted.

| Role | Who it is for | In one line |
| --- | --- | --- |
| Owner | You (the server owner) | Everything, including managing web accounts and server settings |
| Admin | Trusted co-runners | Runs the game and the server, but cannot manage Owners or delete the server |
| Moderator | Helpers who keep order | Manages players in-game: gamemode, teleport, kick, mute |
| Viewer | Family, curious friends | Sees who is online and the server status; changes nothing |

Moderators may set any gamemode, including Creative and Spectator, for any player and for themselves (decided 2026-12-08). Every gamemode change is in the audit log, so misuse is visible.

## Permissions

Permissions are checked on the server for every request, never only hidden in the UI. Each action maps to one named permission (for example `player.gamemode.creative`), and each role is a fixed set of them, so roles can be adjusted later without code changes.

| Action | Viewer | Moderator | Admin | Owner |
| --- | --- | --- | --- | --- |
| See online players and server status | Yes | Yes | Yes | Yes |
| Set any gamemode for other players | No | Yes | Yes | Yes |
| Set any gamemode for themselves | No | Yes | Yes | Yes |
| Teleport one or more players to a player | No | Yes | Yes | Yes |
| Teleport to coordinates | No | Yes | Yes | Yes |
| Kick a player | No | Yes | Yes | Yes |
| Ban / unban, edit allowlist | No | No | Yes | Yes |
| Give items, change time and weather | No | No | Yes | Yes |
| Send chat / broadcast message | No | Yes | Yes | Yes |
| Run any raw console command | No | No | No | Yes |
| Start, stop, restart server; backups | No | No | Yes | Yes |
| Edit server.properties, update server version | No | No | No | Yes |
| Read audit log | No | Own actions | Yes | Yes |
| Create / edit web accounts | No | No | Moderators and Viewers | Everyone |

Raw console is Owner-only because a single command can bypass every other rule in this table.

## Account storage

Accounts live in a small SQLite database in a Docker volume next to the Bedrock server. No plain-text or reversibly encrypted passwords are stored anywhere.

| Table | Key fields |
| --- | --- |
| users | id, username (unique, case-insensitive), password\_hash, role, gamertag (optional), totp\_secret (encrypted, optional), disabled, created\_at, last\_login\_at |
| sessions | id (random 256-bit, stored hashed), user\_id, created\_at, expires\_at, ip, user\_agent |
| audit\_log | id, at, user\_id, action, target\_players, details, result |

- **Password hashing:** Argon2id with the OWASP baseline (19 MiB memory, 2 iterations, 1 thread) or stronger, using a maintained library rather than hand-rolled code.
- **Password rules:** at least 12 characters, no forced complexity or rotation, and a check against common breached passwords.
- **First Owner:** created on first start from a one-time setup token printed to the container log, so no default admin/admin account ever exists.
- **New accounts:** an Owner or Admin creates an invite link that expires in 48 hours; the invitee picks their own password. Admins never see or set another person's password.
- **Secrets:** the session signing key and the TOTP encryption key come from environment variables or Docker secrets, not from the database file.
- **Backups:** the SQLite file is included in the regular server backup.

## Login and sessions

Login is username plus password, with optional TOTP two-factor (any authenticator app). **Guess:** 2FA is required for Owner and Admin, optional for others.

- **HTTPS only:** the app sits behind a reverse proxy (Caddy or Traefik) with an automatic Let's Encrypt certificate; plain HTTP redirects.
- **Session cookie:** HttpOnly, Secure, SameSite=Lax, 12-hour idle timeout and 7-day maximum. A new session id is issued at login.
- **CSRF:** every state-changing request carries a CSRF token, and commands are POST only.
- **Brute force:** 5 failed logins lock that username for 15 minutes, and per-IP rate limiting sits in front. Error messages never reveal whether the username exists.
- **Revocation:** disabling a user, changing their role, or changing their password ends all their sessions at once. Users can see and end their own sessions.
- **Input safety:** player names and coordinates are validated against strict patterns before building a console command, so a crafted name cannot inject a second command.

## Audit log

Every command the web admin sends to the server is logged with who, when, which players, the exact command and the result. Logins, failed logins, and account or role changes are logged too.

- Entries are append-only from the app; no role can edit or delete them.
- **Guess:** keep 180 days, then prune automatically.
- Example entry: `2026-12-08 17:40 · moderator "anna" · teleport · Steve, Alex → Notch · ok`.

## Open questions

- [ ] Decided: Moderators can set every gamemode, including Creative.
- [ ] Roughly how many people will log in, and do you want custom roles or are four fixed roles enough?
- [ ] Will the admin be reachable from the internet, or only on your home network or a VPN?
- [ ] Require 2FA for Owners and Admins?
- [ ] Should each web account be linked to a gamertag (so you can see who is who in-game)?
- [ ] Any chance of running more than one Bedrock server, needing roles per server?
