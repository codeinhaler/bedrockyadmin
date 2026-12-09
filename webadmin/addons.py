"""Add-on (behavior pack / resource pack) management for a Bedrock Dedicated Server.

Vanilla Bedrock Dedicated Server has no plugins. The closest thing is add-ons:
behavior packs (game logic, scripts) and resource packs (textures, sounds).
On disk, in the server's data folder:

    behavior_packs/<folder>/manifest.json
    resource_packs/<folder>/manifest.json
    worlds/<level-name>/world_behavior_packs.json   [{"pack_id": uuid, "version": [1,0,0]}, ...]
    worlds/<level-name>/world_resource_packs.json

A pack is "installed" when its folder exists, and "enabled" for the world when
its uuid is listed in the world's JSON file. The server reads all of this only
at start-up, so every change needs a server restart to take effect.

Uploads are .mcpack (a zip of one pack) or .mcaddon (a zip holding several
packs, either as folders or as nested .mcpack files).
"""
import io
import json
import os
import posixpath
import re
import shutil
import tempfile
import uuid as uuidlib
import zipfile

KINDS = ("behavior", "resource")
PACK_DIRS = {"behavior": "behavior_packs", "resource": "resource_packs"}
WORLD_FILES = {"behavior": "world_behavior_packs.json", "resource": "world_resource_packs.json"}
# Folders the server ships itself (and the itzg image replaces on update): hidden from the UI.
BUILTIN_RE = re.compile(r"^(vanilla|chemistry|experimental|editor)", re.I)

MAX_TOTAL_BYTES = int(os.environ.get("ADDON_MAX_UNPACKED_MB", "1024")) * 1024 * 1024
MAX_FILES = 50000
MAX_NESTED_BYTES = 512 * 1024 * 1024


class AddonError(Exception):
    pass


# ---------------------------------------------------------------- manifest parsing

def _strip_json_comments(text):
    """Pack manifests are often 'JSON with comments' and trailing commas,
    which Bedrock accepts and Python's json module does not."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1]); i += 2; continue
            if ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True; out.append(ch)
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def parse_manifest(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    try:
        data = json.loads(_strip_json_comments(raw))
        header = data["header"]
        pack_uuid = str(uuidlib.UUID(str(header["uuid"])))
    except (ValueError, KeyError, TypeError) as e:
        raise AddonError(f"manifest.json is not valid: {e}")
    types = {str(m.get("type", "")).lower() for m in data.get("modules", []) if isinstance(m, dict)}
    if types & {"data", "script", "javascript", "client_data"}:
        kind = "behavior"
    elif "resources" in types:
        kind = "resource"
    elif types & {"skin_pack", "world_template"}:
        raise AddonError(f"'{header.get('name', '?')}' is a {'/'.join(sorted(types))}, "
                         "which a server can't use (only behavior and resource packs)")
    else:
        raise AddonError(f"'{header.get('name', '?')}' has no behavior or resource module")
    deps = []
    for d in data.get("dependencies", []) or []:
        if isinstance(d, dict) and d.get("uuid"):
            try:
                deps.append(str(uuidlib.UUID(str(d["uuid"]))))
            except ValueError:
                pass
    return {
        "uuid": pack_uuid,
        "kind": kind,
        "name": str(header.get("name", "")) or pack_uuid,
        "description": str(header.get("description", "")),
        "version": header.get("version", [0, 0, 0]),
        "dependencies": deps,
    }


def version_str(v):
    return ".".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v)


def _lang_lookup(folder, key):
    """Many packs use 'pack.name' / 'pack.description' keys from texts/en_US.lang."""
    path = os.path.join(folder, "texts", "en_US.lang")
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                k, sep, v = line.partition("=")
                if sep and k.strip() == key:
                    return v.split("#")[0].strip()
    except OSError:
        pass
    return key


# ---------------------------------------------------------------- zip handling

def _safe_member(name):
    """Return a normalised relative path, or None for anything unsafe."""
    name = name.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None
    norm = posixpath.normpath(name)
    if norm in (".", "") or norm.startswith("../") or norm == "..":
        return None
    return norm


def _is_symlink(info):
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def find_packs(zf, budget=None, depth=0):
    """Yield (manifest, zipfile, prefix) for every pack in the archive.
    A pack is a folder (or the archive root) holding manifest.json. Nested
    .mcpack/.zip files (as in .mcaddon) are opened one level deep."""
    budget = budget if budget is not None else {"bytes": 0, "files": 0}
    infos = zf.infolist()
    budget["files"] += len(infos)
    budget["bytes"] += sum(i.file_size for i in infos)
    if budget["files"] > MAX_FILES or budget["bytes"] > MAX_TOTAL_BYTES:
        raise AddonError("Archive is too large once unpacked")
    manifests = []
    for info in infos:
        path = _safe_member(info.filename)
        if path and posixpath.basename(path).lower() == "manifest.json" and not info.is_dir():
            manifests.append((path, info))
    # Keep only the shallowest manifests: subpacks inside a pack aren't separate packs.
    manifests.sort(key=lambda m: m[0].count("/"))
    prefixes = []
    for path, info in manifests:
        prefix = posixpath.dirname(path)
        if any(prefix == p or prefix.startswith(p + "/") or p == "" for p in prefixes):
            continue
        prefixes.append(prefix)
        yield parse_manifest(zf.read(info)), zf, prefix
    if depth == 0:
        for info in infos:
            path = _safe_member(info.filename)
            if not path or not path.lower().endswith((".mcpack", ".zip")):
                continue
            if any(p == "" or path.startswith(p + "/") for p in prefixes):
                continue  # a zip inside a pack is just pack content
            if info.file_size > MAX_NESTED_BYTES:
                raise AddonError(f"{path} is too large")
            try:
                inner = zipfile.ZipFile(io.BytesIO(zf.read(info)))
            except zipfile.BadZipFile:
                raise AddonError(f"{path} is not a valid pack")
            yield from find_packs(inner, budget, depth + 1)


def _extract(zf, prefix, dest):
    os.makedirs(dest)
    for info in zf.infolist():
        path = _safe_member(info.filename)
        if path is None or _is_symlink(info):
            continue
        if prefix:
            if not path.startswith(prefix + "/"):
                continue
            path = path[len(prefix) + 1:]
        target = os.path.join(dest, *path.split("/"))
        if not os.path.realpath(target).startswith(os.path.realpath(dest) + os.sep):
            continue
        if info.is_dir():
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)


# ---------------------------------------------------------------- the manager

class Addons:
    def __init__(self, data_dir, level_name=None):
        self.data_dir = data_dir
        self._level_name = level_name

    # -- paths
    @property
    def level_name(self):
        if self._level_name:
            return self._level_name
        props = os.path.join(self.data_dir, "server.properties")
        try:
            with open(props, encoding="utf-8", errors="replace") as f:
                for line in f:
                    k, sep, v = line.partition("=")
                    if sep and k.strip() == "level-name":
                        return v.strip()
        except OSError:
            pass
        return "Bedrock level"  # BDS default

    @property
    def world_dir(self):
        return os.path.join(self.data_dir, "worlds", self.level_name)

    def pack_dir(self, kind):
        return os.path.join(self.data_dir, PACK_DIRS[kind])

    def world_file(self, kind):
        return os.path.join(self.world_dir, WORLD_FILES[kind])

    # -- ownership: the server runs as UID 1000 by default, this app as root
    def _chown_like_parent(self, path):
        try:
            st = os.stat(self.data_dir)
            if os.geteuid() != 0 or st.st_uid == 0:
                return
            paths = [path]
            if os.path.isdir(path):
                for root, dirs, files in os.walk(path):
                    paths += [os.path.join(root, n) for n in dirs + files]
            for p in paths:
                os.lchown(p, st.st_uid, st.st_gid)
        except OSError:
            pass

    # -- world JSON files
    def _read_world(self, kind):
        try:
            with open(self.world_file(kind), encoding="utf-8-sig") as f:
                data = json.loads(_strip_json_comments(f.read()))
            return data if isinstance(data, list) else []
        except FileNotFoundError:
            return []
        except ValueError as e:
            raise AddonError(f"{WORLD_FILES[kind]} is not valid JSON: {e}")

    def _write_world(self, kind, entries):
        if not os.path.isdir(self.world_dir):
            raise AddonError(f"World folder worlds/{self.level_name} doesn't exist yet. "
                             "Start the server once so it creates the world.")
        path = self.world_file(kind)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(entries, f, indent=2)
        os.replace(tmp, path)
        self._chown_like_parent(path)

    # -- listing
    def _scan(self):
        packs = []
        for kind in KINDS:
            base = self.pack_dir(kind)
            if not os.path.isdir(base):
                continue
            for folder in sorted(os.listdir(base)):
                full = os.path.join(base, folder)
                mpath = os.path.join(full, "manifest.json")
                if folder.startswith(".") or BUILTIN_RE.match(folder) or not os.path.isfile(mpath):
                    continue
                try:
                    with open(mpath, "rb") as f:
                        m = parse_manifest(f.read())
                except AddonError as e:
                    packs.append({"kind": kind, "uuid": None, "name": folder, "folder": folder,
                                  "description": "", "version": "", "error": str(e),
                                  "enabled": False, "dependencies": []})
                    continue
                m["kind"] = kind  # trust the folder it is in
                m["folder"] = folder
                m["error"] = None
                if m["name"].startswith("pack."):
                    m["name"] = _lang_lookup(full, m["name"])
                if m["description"].startswith("pack."):
                    m["description"] = _lang_lookup(full, m["description"])
                packs.append(m)
        return packs

    def list(self):
        """All installed packs plus world entries whose pack folder is missing."""
        packs = self._scan()
        enabled = {k: {str(e.get("pack_id", "")).lower() for e in self._read_world(k) if isinstance(e, dict)}
                   for k in KINDS}
        for p in packs:
            p["enabled"] = bool(p["uuid"]) and p["uuid"] in enabled[p["kind"]]
            p["missing"] = False
            p["version"] = version_str(p["version"])
        known = {(p["kind"], p["uuid"]) for p in packs}
        for kind in KINDS:
            for pid in sorted(enabled[kind]):
                if (kind, pid) not in known:
                    packs.append({"kind": kind, "uuid": pid, "name": "(not installed)", "folder": None,
                                  "description": "Listed in the world but the pack folder is missing",
                                  "version": "", "enabled": True, "missing": True, "error": None,
                                  "dependencies": []})
        return packs

    def find(self, pack_uuid):
        pack_uuid = str(pack_uuid).lower()
        for p in self._scan():
            if p["uuid"] == pack_uuid:
                return p
        return None

    # -- actions
    def install(self, fileobj, filename, enable=True):
        """Install every pack in an uploaded .mcpack/.mcaddon/.zip.
        Returns a list of installed manifests. Replaces an installed pack with
        the same uuid (that is how you update one)."""
        if not filename.lower().endswith((".mcpack", ".mcaddon", ".zip")):
            raise AddonError("Upload a .mcpack, .mcaddon or .zip file")
        with tempfile.TemporaryFile() as tmp:
            shutil.copyfileobj(fileobj, tmp)
            tmp.seek(0)
            try:
                zf = zipfile.ZipFile(tmp)
            except zipfile.BadZipFile:
                raise AddonError("That file isn't a valid pack (not a zip archive)")
            found = list(find_packs(zf))
            if not found:
                raise AddonError("No manifest.json found: this doesn't look like a Bedrock pack")
            installed = []
            for manifest, src_zip, prefix in found:
                base = self.pack_dir(manifest["kind"])
                os.makedirs(base, exist_ok=True)
                staging = os.path.join(base, f".installing-{manifest['uuid']}")
                shutil.rmtree(staging, ignore_errors=True)
                try:
                    _extract(src_zip, prefix, staging)
                    old = self.find(manifest["uuid"])
                    if old:
                        shutil.rmtree(os.path.join(self.pack_dir(old["kind"]), old["folder"]))
                    final = os.path.join(base, manifest["uuid"])
                    shutil.rmtree(final, ignore_errors=True)
                    os.rename(staging, final)
                    self._chown_like_parent(final)
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
                installed.append(manifest)
        # Keep version numbers in the world files current, and enable if asked.
        for m in installed:
            if enable or self._is_enabled(m["kind"], m["uuid"]):
                self.enable(m["uuid"], with_dependencies=False)
        return installed

    def _is_enabled(self, kind, pack_uuid):
        return any(str(e.get("pack_id", "")).lower() == pack_uuid
                   for e in self._read_world(kind) if isinstance(e, dict))

    def enable(self, pack_uuid, with_dependencies=True):
        """Add the pack to the world (or refresh its version). Returns names of
        packs that were enabled, including installed dependencies."""
        p = self.find(pack_uuid)
        if not p:
            raise AddonError("That pack isn't installed")
        todo, done, names = [p], set(), []
        while todo:
            cur = todo.pop(0)
            if cur["uuid"] in done:
                continue
            done.add(cur["uuid"])
            entries = [e for e in self._read_world(cur["kind"])
                       if not (isinstance(e, dict) and str(e.get("pack_id", "")).lower() == cur["uuid"])]
            entries.append({"pack_id": cur["uuid"], "version": cur["version"]})
            self._write_world(cur["kind"], entries)
            names.append(cur["name"])
            if with_dependencies:
                for dep in cur["dependencies"]:
                    d = self.find(dep)
                    if d:
                        todo.append(d)
        return names

    def disable(self, pack_uuid):
        pack_uuid = str(pack_uuid).lower()
        changed = False
        for kind in KINDS:
            entries = self._read_world(kind)
            kept = [e for e in entries
                    if not (isinstance(e, dict) and str(e.get("pack_id", "")).lower() == pack_uuid)]
            if len(kept) != len(entries):
                self._write_world(kind, kept)
                changed = True
        if not changed:
            raise AddonError("That pack isn't enabled")

    def remove(self, pack_uuid):
        """Disable the pack and delete its folder. Returns its name."""
        pack_uuid = str(pack_uuid).lower()
        try:
            self.disable(pack_uuid)
            was_enabled = True
        except AddonError:
            was_enabled = False
        p = self.find(pack_uuid)
        if not p:
            if was_enabled:
                return f"missing pack {pack_uuid}"  # just cleaned up the world entry
            raise AddonError("That pack isn't installed")
        shutil.rmtree(os.path.join(self.pack_dir(p["kind"]), p["folder"]))
        return p["name"]
