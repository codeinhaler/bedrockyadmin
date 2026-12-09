"""Server status and restart/update for the Bedrock container.

Two sources of information, used when available:
  * The server's data folder, mounted into the web admin (MC_DATA_DIR, default
    /mcdata). The itzg image keeps the server binary there as
    bedrock_server-<version>, which gives the installed version.
  * The Docker API, only when the Docker socket is mounted. Gives running state,
    uptime, CPU/memory, and allows start/stop/restart and pulling a new image.

Without Docker, a restart is done by sending `stop` on the console: the server
exits, and Docker's `restart: unless-stopped` policy starts it again. On every
start the itzg image checks for a new Bedrock version (when VERSION=LATEST)
and installs it, so a restart is also how the server is updated.
"""
import os
import re
import threading
import time
from datetime import datetime, timezone

VERSION_RE = re.compile(r"^bedrock_server-(\d[\w.\-]*)$")


def installed_version(data_dir):
    """Newest bedrock_server-<version> in the data folder, or None."""
    try:
        names = os.listdir(data_dir)
    except OSError:
        return None
    versions = [m.group(1) for n in names if (m := VERSION_RE.match(n))]
    if not versions:
        return None

    def key(v):
        return [int(x) if x.isdigit() else x for x in re.split(r"[.\-]", v)]
    try:
        return max(versions, key=key)
    except TypeError:
        return sorted(versions)[-1]


def dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def human_bytes(n):
    if n is None:
        return "–"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def human_duration(seconds):
    seconds = int(seconds)
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    return f"{m}m"


def docker_available():
    return bool(os.environ.get("DOCKER_HOST")) or os.path.exists("/var/run/docker.sock")


def parse_docker_time(s):
    """'2026-12-09T08:12:34.123456789Z' -> aware datetime."""
    base, _, frac = s.rstrip("Z").partition(".")
    dt = datetime.fromisoformat(base).replace(tzinfo=timezone.utc)
    return dt.timestamp() + float("0." + (frac or "0"))


def cpu_percent(stats):
    """Same formula as `docker stats`."""
    try:
        cpu = stats["cpu_stats"]
        pre = stats["precpu_stats"]
        cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        sys_delta = cpu["system_cpu_usage"] - pre["system_cpu_usage"]
        ncpu = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
        if sys_delta > 0 and cpu_delta >= 0:
            return cpu_delta / sys_delta * ncpu * 100.0
    except (KeyError, TypeError):
        pass
    return None


def memory_usage(stats):
    """(used, limit) in bytes, page cache excluded like `docker stats`."""
    try:
        mem = stats["memory_stats"]
        used = mem["usage"]
        s = mem.get("stats", {})
        used -= s.get("inactive_file", s.get("total_inactive_file", 0))
        return used, mem.get("limit")
    except (KeyError, TypeError):
        return None, None


class ServerError(Exception):
    pass


class DockerControl:
    def __init__(self, container_name):
        import docker  # lazy: only needed when the socket is mounted

        self.docker = docker
        self.client = docker.from_env()
        self.name = container_name

    def _container(self):
        try:
            return self.client.containers.get(self.name)
        except self.docker.errors.NotFound:
            raise ServerError(f"Container '{self.name}' not found")
        except self.docker.errors.DockerException as e:
            raise ServerError(f"Docker: {e}")

    def status(self, with_stats=True):
        c = self._container()
        state = c.attrs.get("State", {})
        info = {
            "state": c.status,  # running, exited, restarting, ...
            "image": (c.image.tags or [c.attrs.get("Config", {}).get("Image", "?")])[0],
            "image_id": c.image.id,
            "restart_count": c.attrs.get("RestartCount", 0),
            "uptime": None, "cpu": None, "mem_used": None, "mem_limit": None,
        }
        if c.status == "running" and state.get("StartedAt"):
            try:
                info["uptime"] = time.time() - parse_docker_time(state["StartedAt"])
            except ValueError:
                pass
        if with_stats and c.status == "running":
            try:
                stats = c.stats(stream=False)
                info["cpu"] = cpu_percent(stats)
                info["mem_used"], info["mem_limit"] = memory_usage(stats)
            except Exception:
                pass
        return info

    def restart(self):
        # docker stop sends SIGTERM; the image's runner turns that into a clean `stop`.
        self._container().restart(timeout=60)

    def stop(self):
        self._container().stop(timeout=60)

    def start(self):
        self._container().start()

    def pull_image(self):
        """Pull the newest version of the container's image tag.
        Returns (image_name, new_image_available)."""
        c = self._container()
        ref = c.attrs.get("Config", {}).get("Image") or (c.image.tags or [None])[0]
        if not ref:
            raise ServerError("Can't tell which image the container uses")
        try:
            new = self.client.images.pull(ref)
        except self.docker.errors.DockerException as e:
            raise ServerError(f"Pull failed: {e}")
        return ref, new.id != c.image.id


def restart(console, docker_ctl=None, warn_seconds=0):
    """Warn players, wait, then restart: through Docker when available,
    otherwise by sending `stop` and letting Docker's restart policy start the
    server again. With warn_seconds > 0 this runs in the background so the web
    request returns right away."""
    def run():
        try:
            if warn_seconds:
                try:
                    console.send(f"say Server restarting in {warn_seconds} seconds")
                except Exception:
                    if docker_ctl is None:
                        raise
                time.sleep(warn_seconds)
            if docker_ctl is not None:
                docker_ctl.restart()
            else:
                console.send("stop")
        except Exception as e:
            if not warn_seconds:
                raise
            print(f"[webadmin] restart failed: {e}", flush=True)

    if warn_seconds:
        threading.Thread(target=run, daemon=True).start()
    else:
        run()
