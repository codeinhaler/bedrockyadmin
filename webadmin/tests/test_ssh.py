"""Tests the SSH backend against a small fake of itzg's SSH console."""
import os, socket, sys, threading
import paramiko
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mc

KEY = paramiko.RSAKey.generate(2048)
received = []

class Server(paramiko.ServerInterface):
    def check_auth_password(self, u, p): return paramiko.AUTH_SUCCESSFUL if p == "pw123" else paramiko.AUTH_FAILED
    def get_allowed_auths(self, u): return "password"
    def check_channel_request(self, kind, cid): return paramiko.OPEN_SUCCEEDED
    def check_channel_pty_request(self, *a): return True
    def check_channel_shell_request(self, c): return True

def handle(conn):
    t = paramiko.Transport(conn); t.add_server_key(KEY); t.start_server(server=Server())
    ch = t.accept(10)
    if ch is None: return
    ch.send(b"\x1b[0mearlier output\r\n")
    buf = b""
    while True:
        d = ch.recv(1024)
        if not d: break
        buf += d
        while b"\r" in buf:
            line, buf = buf.split(b"\r", 1)
            received.append(line.decode())
            ch.send(line + b"\r\n")
            if line == b"list":
                ch.send(b"\x1b[32mThere are 2/10 players online:\r\nSteve, Kid Builder\r\n")

sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.listen(5)
port = sock.getsockname()[1]
threading.Thread(target=lambda: [threading.Thread(target=handle, args=(sock.accept()[0],), daemon=True).start() for _ in iter(int, 1)], daemon=True).start()

c = mc.SSHConsole("127.0.0.1", port, "pw123")
assert c.list_players() == {"online": 2, "max": 10, "players": ["Steve", "Kid Builder"]}
c.set_gamemode("Kid Builder", "creative")
c.teleport("Steve", "Kid Builder")
import time; time.sleep(0.5)
assert received == ["list", 'gamemode creative "Kid Builder"', 'tp "Steve" "Kid Builder"'], received
try:
    mc.SSHConsole("127.0.0.1", port, "wrong").send("list"); raise AssertionError("bad password accepted")
except mc.ConsoleError:
    pass
print("SSH OK")
