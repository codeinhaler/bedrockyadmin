"""Talking to the Bedrock server console.

Three backends (MC_BACKEND):
  * DockerConsole: the real one. Sends commands with
    `docker exec <container> send-command <cmd>` (a helper script that ships in
    the itzg/minecraft-bedrock-server image) and reads replies from the
    container's log output.
  * SSHConsole (MC_BACKEND=ssh): connects to the image's built-in SSH remote
    console (ENABLE_SSH=true, port 2222) and reads replies from the session.
    No Docker socket needed.
  * FakeConsole (MC_BACKEND=fake): an in-memory pretend server so the web UI can be tried
    without Minecraft or Docker (MC_BACKEND=fake).
"""
import re
import time
from datetime import datetime, timezone

# Bedrock gamertags: letters, digits, spaces, underscores, hyphens (max ~16 chars,
# but we allow a bit more). Anything else is rejected before it reaches the console.
NAME_RE = re.compile(r"^[A-Za-z0-9 _\-]{1,32}$")
GAMEMODES = ("survival", "creative", "adventure", "spectator")

LIST_RE = re.compile(r"There are (\d+)/(\d+) players online:")


class ConsoleError(Exception):
    pass


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or ""))


def q(name: str) -> str:
    """Quote a player name for a Bedrock command (needed when it has spaces)."""
    if not valid_name(name):
        raise ConsoleError(f"Invalid player name: {name!r}")
    return f'"{name}"'


class BaseConsole:
    def send(self, command: str) -> None:
        raise NotImplementedError

    def list_players(self):
        """Return dict(online=int, max=int, players=[names])."""
        raise NotImplementedError

    # High-level helpers shared by both backends
    def set_gamemode(self, player: str, mode: str) -> str:
        if mode not in GAMEMODES:
            raise ConsoleError(f"Unknown gamemode: {mode}")
        cmd = f"gamemode {mode} {q(player)}"
        self.send(cmd)
        return cmd

    def teleport(self, player: str, target: str) -> str:
        cmd = f"tp {q(player)} {q(target)}"
        self.send(cmd)
        return cmd


class DockerConsole(BaseConsole):
    def __init__(self, container_name: str, reply_timeout: float = 4.0):
        import docker  # imported lazily so fake mode works without the SDK

        self.client = docker.from_env()
        self.container_name = container_name
        self.reply_timeout = reply_timeout

    def _container(self):
        import docker

        try:
            c = self.client.containers.get(self.container_name)
        except docker.errors.NotFound:
            raise ConsoleError(f"Container '{self.container_name}' not found")
        if c.status != "running":
            raise ConsoleError(f"Container '{self.container_name}' is {c.status}")
        return c

    def send(self, command: str) -> None:
        if "\n" in command or "\r" in command:
            raise ConsoleError("Commands must be a single line")
        c = self._container()
        # No shell involved: argv is passed straight through. The image's
        # send-command script writes "$@" to the bedrock_server process's stdin,
        # which only works when the container runs with stdin_open + tty.
        res = c.exec_run(["send-command", command])
        if res.exit_code != 0:
            out = (res.output or b"").decode(errors="replace").strip()
            raise ConsoleError(f"send-command failed ({res.exit_code}): {out}")

    def _log_lines_since(self, c, since_ts: float):
        raw = c.logs(stdout=True, stderr=True, timestamps=True, tail=300)
        lines = []
        for line in raw.decode(errors="replace").splitlines():
            line = line.rstrip("\r")
            ts_str, _, text = line.partition(" ")
            try:
                # Docker gives RFC3339 with nanoseconds: 2026-12-08T16:22:57.123456789Z
                base, _, frac = ts_str.rstrip("Z").partition(".")
                ts = datetime.fromisoformat(base).replace(tzinfo=timezone.utc).timestamp()
                ts += float("0." + (frac or "0"))
            except ValueError:
                continue
            if ts >= since_ts:
                lines.append(text.rstrip("\r"))
        return lines

    def list_players(self):
        c = self._container()
        sent_at = time.time() - 0.5  # small slack for clock rounding
        self.send("list")
        deadline = time.time() + self.reply_timeout
        while time.time() < deadline:
            time.sleep(0.4)
            lines = self._log_lines_since(c, sent_at)
            parsed = parse_list_output(lines)
            if parsed is not None:
                return parsed
        raise ConsoleError("No reply to 'list' from the server (is it still starting?)")


def parse_list_output(lines):
    """Find the newest 'There are X/Y players online:' and the names after it."""
    for i in range(len(lines) - 1, -1, -1):
        m = LIST_RE.search(lines[i])
        if not m:
            continue
        online, maximum = int(m.group(1)), int(m.group(2))
        players = []
        if online > 0:
            if i + 1 >= len(lines):
                return None  # names line not written yet; poll again
            names_line = lines[i + 1]
            # Strip a possible "[2026-12-08 16:22:57:123 INFO] " prefix
            names_line = re.sub(r"^\[[^\]]*\]\s*", "", names_line)
            players = [n.strip() for n in names_line.split(",") if n.strip()]
        return {"online": online, "max": maximum, "players": players}
    return None


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class SSHConsole(BaseConsole):
    """itzg's mc-server-runner remote console. Facts checked in its source:
    any username works, the password is RCON_PASSWORD, input is read line by
    line from a terminal, and live console output is streamed to the session
    (no backlog)."""

    def __init__(self, host, port, password, reply_timeout: float = 4.0):
        import paramiko  # lazy import, like docker above
        import threading

        self.paramiko = paramiko
        self.host, self.port, self.password = host, port, password
        self.reply_timeout = reply_timeout
        self.lock = threading.Lock()

    def _session(self):
        client = self.paramiko.SSHClient()
        # The console is only reachable inside the compose network.
        client.set_missing_host_key_policy(self.paramiko.AutoAddPolicy())
        try:
            client.connect(self.host, port=self.port, username="webadmin",
                           password=self.password, look_for_keys=False,
                           allow_agent=False, timeout=5)
        except Exception as e:
            raise ConsoleError(f"SSH console {self.host}:{self.port}: {e}")
        chan = client.invoke_shell(width=500)
        return client, chan

    def _run(self, command: str, wait_for_list: bool):
        if "\n" in command or "\r" in command:
            raise ConsoleError("Commands must be a single line")
        with self.lock:
            client, chan = self._session()
            try:
                time.sleep(0.3)
                while chan.recv_ready():
                    chan.recv(65535)  # discard anything printed before our command
                chan.send(command + "\r")
                if not wait_for_list:
                    time.sleep(0.3)  # let the line reach the server before we hang up
                    return None
                buf = ""
                deadline = time.time() + self.reply_timeout
                while time.time() < deadline:
                    time.sleep(0.2)
                    while chan.recv_ready():
                        buf += chan.recv(65535).decode(errors="replace")
                    lines = [ANSI_RE.sub("", l).strip("\r ") for l in buf.split("\n")]
                    parsed = parse_list_output(lines)
                    if parsed is not None:
                        return parsed
                raise ConsoleError("No reply to 'list' from the server (is it still starting?)")
            finally:
                client.close()

    def send(self, command: str) -> None:
        self._run(command, wait_for_list=False)

    def list_players(self):
        return self._run("list", wait_for_list=True)


def read_console_password(path):
    """Read the password the itzg image writes to /data/.remote-console.yaml
    (format: password: "abc123")."""
    with open(path) as f:
        for line in f:
            m = re.match(r'\s*password\s*:\s*"?([^"\n]*)"?', line)
            if m:
                return m.group(1).strip()
    raise ConsoleError(f"No password found in {path}")


class FakeConsole(BaseConsole):
    """Pretend server for trying the UI. Keeps gamemodes and positions in memory."""

    def __init__(self):
        self.players = {
            "Steve": {"mode": "survival", "near": None},
            "Alex": {"mode": "survival", "near": None},
            "Kid Builder": {"mode": "creative", "near": None},
        }
        self.history = []

    def send(self, command: str) -> None:
        self.history.append(command)
        names = re.findall(r'"([^"]+)"', command)
        if command.startswith("gamemode ") and names:
            mode = command.split(" ")[1]
            if names[0] in self.players:
                self.players[names[0]]["mode"] = mode
        elif command.startswith("tp ") and len(names) == 2:
            if names[0] in self.players:
                self.players[names[0]]["near"] = names[1]

    def list_players(self):
        return {"online": len(self.players), "max": 10, "players": list(self.players)}
