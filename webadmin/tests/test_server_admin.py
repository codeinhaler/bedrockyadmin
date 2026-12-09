"""Server page, restart/update and add-on management. Run: python tests/test_server_admin.py"""
import io, json, os, re, shutil, sys, tempfile, zipfile

DATA = tempfile.mkdtemp(prefix="mcdata-")
os.environ.update(MC_BACKEND="fake", DB_PATH="/tmp/webadmin-test-server.db", ADMIN_USERNAME="admin",
                  ADMIN_PASSWORD="secretpass", SECRET_KEY="x", MC_DATA_DIR=DATA,
                  RESTART_WARN_SECONDS="0", BEDROCK_VERSION="LATEST")
if os.path.exists("/tmp/webadmin-test-server.db"): os.remove("/tmp/webadmin-test-server.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import app as A, addons, server

# A data folder laid out like the itzg image's /data
open(os.path.join(DATA, "server.properties"), "w").write("server-name=Test\nlevel-name=My World\n")
os.makedirs(os.path.join(DATA, "worlds", "My World"))
os.makedirs(os.path.join(DATA, "behavior_packs", "vanilla_1.21.0"))
open(os.path.join(DATA, "behavior_packs", "vanilla_1.21.0", "manifest.json"), "w").write("{}")
for v in ("1.21.44.01", "1.21.50.07"):
    open(os.path.join(DATA, f"bedrock_server-{v}"), "w").close()

BP = "11111111-1111-1111-1111-111111111111"
RP = "22222222-2222-2222-2222-222222222222"


def manifest(uid, kind, name, version=(1, 0, 0), deps=()):
    module = {"type": "data" if kind == "behavior" else "resources", "version": list(version)}
    return {"format_version": 2, "header": {"name": name, "description": "desc", "uuid": uid, "version": list(version)},
            "modules": [module], "dependencies": [{"uuid": d, "version": [1, 0, 0]} for d in deps]}


def zipbytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- unit tests
# Manifests with comments and trailing commas (Bedrock accepts them)
m = addons.parse_manifest(b'\xef\xbb\xbf{ // comment\n "header": {"name": "A // not a comment", "uuid": "%s", "version": [1,2,3],},\n'
                          b' /* block */ "modules": [{"type": "script"}],}' % BP.encode())
assert m["kind"] == "behavior" and m["name"] == "A // not a comment" and m["version"] == [1, 2, 3], m
try:
    addons.parse_manifest(json.dumps({"header": {"uuid": BP, "name": "Skin"}, "modules": [{"type": "skin_pack"}]}))
    assert False
except addons.AddonError as e:
    assert "skin_pack" in str(e)
assert server.installed_version(DATA) == "1.21.50.07"
assert server.installed_version("/nonexistent") is None
assert server.human_duration(90061) == "1d 1h 1m" and server.human_bytes(1536) == "1.5 KB"
stats = {"cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 2},
         "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
         "memory_stats": {"usage": 500, "limit": 1000, "stats": {"inactive_file": 100}}}
assert server.cpu_percent(stats) == 40.0 and server.memory_usage(stats) == (400, 1000)
assert server.cpu_percent({}) is None

# Zip-slip and symlinks are not extracted outside the pack folder
am = addons.Addons(DATA)
evil = zipbytes({"manifest.json": json.dumps(manifest("33333333-3333-3333-3333-333333333333", "behavior", "Evil")),
                 "../../escape.txt": "x", "/abs.txt": "x", "ok/file.txt": "fine"})
am.install(io.BytesIO(evil), "evil.mcpack", enable=False)
evil_dir = os.path.join(DATA, "behavior_packs", "33333333-3333-3333-3333-333333333333")
assert os.path.exists(os.path.join(evil_dir, "ok", "file.txt"))
assert not os.path.exists(os.path.join(DATA, "escape.txt")) and not os.path.exists(os.path.join(os.path.dirname(DATA), "escape.txt"))
am.remove("33333333-3333-3333-3333-333333333333")
assert not os.path.exists(evil_dir)
for bad, name in ((b"not a zip", "x.mcpack"), (zipbytes({"readme.txt": "hi"}), "x.mcpack"), (b"", "x.exe")):
    try:
        am.install(io.BytesIO(bad), name); assert False
    except addons.AddonError:
        pass

# ---------------------------------------------------------------- web tests
c = A.app.test_client()
def csrf(html): return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
t = csrf(c.get("/login").get_data(as_text=True))
html = c.post("/login", data={"csrf": t, "username": "admin", "password": "secretpass"}, follow_redirects=True).get_data(as_text=True)
assert 'href="/server"' in html

html = c.get("/server").get_data(as_text=True)
assert "1.21.50.07" in html and "(set to LATEST)" in html and "3/10" in html and "My World" in html, html
assert "No add-ons installed" in html and "vanilla" not in html

# Install a .mcaddon: behavior pack (in a folder, depends on the RP) + resource pack (nested .mcpack)
rp_pack = zipbytes({"manifest.json": json.dumps(manifest(RP, "resource", "pack.name")),
                    "texts/en_US.lang": "pack.name=Cool Textures\npack.description=Shiny"})
addon = zipbytes({"Cool BP/manifest.json": json.dumps(manifest(BP, "behavior", "Cool Mobs", deps=[RP])),
                  "Cool BP/entities/mob.json": "{}", "Cool RP.mcpack": rp_pack})
r = c.post("/server/addons", data={"csrf": t, "action": "install", "enable": "1", "pack": (io.BytesIO(addon), "cool.mcaddon")},
           content_type="multipart/form-data", follow_redirects=True)
html = r.get_data(as_text=True)
assert "Installed Cool Mobs (behavior), pack.name (resource)" in html, html  # flash uses manifest name
assert "Cool Textures" in html  # list resolves the .lang name
assert os.path.isfile(os.path.join(DATA, "behavior_packs", BP, "entities", "mob.json"))
assert os.path.isfile(os.path.join(DATA, "resource_packs", RP, "manifest.json"))
wb = os.path.join(DATA, "worlds", "My World", "world_behavior_packs.json")
wr = os.path.join(DATA, "worlds", "My World", "world_resource_packs.json")
assert json.load(open(wb)) == [{"pack_id": BP, "version": [1, 0, 0]}]
assert json.load(open(wr)) == [{"pack_id": RP, "version": [1, 0, 0]}]

# Disable / enable (enable pulls in the dependency)
c.post("/server/addons", data={"csrf": t, "action": "disable", "uuid": BP})
c.post("/server/addons", data={"csrf": t, "action": "disable", "uuid": RP})
assert json.load(open(wb)) == [] and json.load(open(wr)) == []
html = c.post("/server/addons", data={"csrf": t, "action": "enable", "uuid": BP}, follow_redirects=True).get_data(as_text=True)
assert "Enabled Cool Mobs, Cool Textures" in html, html
assert [e["pack_id"] for e in json.load(open(wr))] == [RP]

# Upload a new version of the behavior pack: replaces files, bumps version in the world file
v2 = zipbytes({"manifest.json": json.dumps(manifest(BP, "behavior", "Cool Mobs", version=(1, 1, 0), deps=[RP]))})
c.post("/server/addons", data={"csrf": t, "action": "install", "pack": (io.BytesIO(v2), "cool.mcpack")},
       content_type="multipart/form-data")
assert json.load(open(wb)) == [{"pack_id": BP, "version": [1, 1, 0]}]
assert not os.path.exists(os.path.join(DATA, "behavior_packs", BP, "entities"))

# Remove
html = c.post("/server/addons", data={"csrf": t, "action": "remove", "uuid": BP}, follow_redirects=True).get_data(as_text=True)
assert "Removed Cool Mobs" in html and json.load(open(wb)) == []
assert not os.path.exists(os.path.join(DATA, "behavior_packs", BP))
assert c.post("/server/addons", data={"csrf": t, "action": "enable", "uuid": "nope"}).status_code == 400
assert "isn&#39;t installed" in c.post("/server/addons", data={"csrf": t, "action": "enable", "uuid": BP},
                                      follow_redirects=True).get_data(as_text=True)

# Restart without Docker: sends `stop` on the console (restart policy brings it back)
A.console.history.clear()
html = c.post("/server/control", data={"csrf": t, "action": "restart"}, follow_redirects=True).get_data(as_text=True)
assert "Restarting now" in html and A.console.history == ["stop"], A.console.history
# Stop/start/pull need Docker
assert c.post("/server/control", data={"csrf": t, "action": "stop"}).status_code == 400


class FakeDocker:
    def __init__(self): self.calls = []
    def status(self, with_stats=True):
        return {"state": "running", "image": "itzg/minecraft-bedrock-server:latest", "image_id": "sha256:a",
                "restart_count": 0, "uptime": 3700, "cpu": 12.5, "mem_used": 512 * 1024 ** 2, "mem_limit": 4 * 1024 ** 3}
    def restart(self): self.calls.append("restart")
    def stop(self): self.calls.append("stop")
    def start(self): self.calls.append("start")
    def pull_image(self): self.calls.append("pull"); return "itzg/minecraft-bedrock-server:latest", True


fd = FakeDocker()
A.get_docker = lambda: fd
html = c.get("/server").get_data(as_text=True)
assert "1h 1m" in html and "12.5 %" in html and "512.0 MB" in html and "Check for image update" in html, html
A.console.history.clear()
for action in ("restart", "stop", "start", "pull"):
    html = c.post("/server/control", data={"csrf": t, "action": action}, follow_redirects=True).get_data(as_text=True)
assert fd.calls == ["restart", "stop", "start", "pull"] and A.console.history == []
assert "docker compose up -d" in html

# Audit log has every action
log = c.get("/log").get_data(as_text=True)
for s in ("[addon] installed behavior pack", "[addon] enabled Cool Mobs, Cool Textures", "[addon] disabled",
          "[addon] removed &#39;Cool Mobs&#39;", "[server] restart", "[server] stop", "[server] pulled image"):
    assert s in log, s

# Operators can't see or use any of it
t0 = csrf(c.get("/users").get_data(as_text=True))
c.post("/users", data={"csrf": t0, "action": "create", "username": "op", "password": "oppass123", "role": "operator"})
c2 = A.app.test_client(); t2 = csrf(c2.get("/login").get_data(as_text=True))
html = c2.post("/login", data={"csrf": t2, "username": "op", "password": "oppass123"}, follow_redirects=True).get_data(as_text=True)
assert 'href="/server"' not in html
assert c2.get("/server").status_code == 403
assert c2.post("/server/control", data={"csrf": t2, "action": "restart"}).status_code == 403
assert c2.post("/server/addons", data={"csrf": t2, "action": "remove", "uuid": RP}).status_code == 403
assert os.path.exists(os.path.join(DATA, "resource_packs", RP))

shutil.rmtree(DATA)
print("SERVER ADMIN OK")
