import os, re, sys
os.environ.update(MC_BACKEND="fake", DB_PATH="/tmp/webadmin-test.db", ADMIN_USERNAME="admin", ADMIN_PASSWORD="secretpass", SECRET_KEY="x")
if os.path.exists("/tmp/webadmin-test.db"): os.remove("/tmp/webadmin-test.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import app as A, mc

# parser
assert mc.parse_list_output(["junk","There are 2/10 players online:","Steve, Kid Builder"]) == {"online":2,"max":10,"players":["Steve","Kid Builder"]}
assert mc.parse_list_output(["[2026-12-08 16:00:00:000 INFO] There are 0/10 players online:"])["players"] == []
assert mc.parse_list_output(["There are 1/10 players online:"]) is None
assert mc.parse_list_output(["nothing"]) is None

c = A.app.test_client()
def csrf(html): return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
r = c.get("/"); assert r.status_code == 302 and "/login" in r.location
t = csrf(c.get("/login").get_data(as_text=True))
assert "Wrong" in c.post("/login", data={"csrf":t,"username":"admin","password":"bad"}, follow_redirects=True).get_data(as_text=True)
assert c.post("/login", data={"username":"admin","password":"secretpass"}).status_code == 400  # no csrf
r = c.post("/login", data={"csrf":t,"username":"admin","password":"secretpass"}, follow_redirects=True)
html = r.get_data(as_text=True); assert "Kid Builder" in html and "(3/10)" in html, html
t = csrf(html)
r = c.post("/gamemode", data={"csrf":t,"player":["Steve","Alex"],"mode":"creative"}, follow_redirects=True)
assert "Set Steve, Alex to creative" in r.get_data(as_text=True)
assert A.console.players["Steve"]["mode"] == "creative"
r = c.post("/teleport", data={"csrf":t,"player":["Steve","Alex","Kid Builder"],"target":"Kid Builder"}, follow_redirects=True)
assert "Teleported Steve, Alex to Kid Builder" in r.get_data(as_text=True)
print(A.console.history)
assert c.post("/gamemode", data={"csrf":t,"player":["Bad\nname"],"mode":"creative"}).status_code == 400
assert "Unknown gamemode" in c.post("/gamemode", data={"csrf":t,"player":["Steve"],"mode":"god"}, follow_redirects=True).get_data(as_text=True)
# accounts
r = c.post("/users", data={"csrf":t,"action":"create","username":"bob","password":"bobpass12","role":"operator"}, follow_redirects=True)
assert "Created bob" in r.get_data(as_text=True)
c.post("/logout", data={"csrf":t})
c2 = A.app.test_client(); t2 = csrf(c2.get("/login").get_data(as_text=True))
html = c2.post("/login", data={"csrf":t2,"username":"bob","password":"bobpass12"}, follow_redirects=True).get_data(as_text=True)
assert "Console command" not in html and "Accounts" not in html
assert c2.get("/users").status_code == 403
assert c2.post("/console", data={"csrf":csrf(html),"command":"op bob"}).status_code == 403
assert "gamemode creative" in c2.get("/log").get_data(as_text=True)
print("ALL OK")
