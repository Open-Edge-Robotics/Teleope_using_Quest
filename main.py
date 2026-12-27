"""퀘스트가 잡은 손가락 관절을 PC 화면에 점과 선으로 보여 준다.

퀘스트 브라우저 -> (USB 또는 무선) -> 이 프로그램 -> PC 브라우저

    python main.py                  USB 로 연결
    python main.py --wifi           무선으로 연결 (같은 공유기)
"""
import argparse
import asyncio
import json
import shutil
import socket
import ssl
import subprocess
import time
import webbrowser
from pathlib import Path

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

HERE = Path(__file__).resolve().parent
CERT_DIR = Path.home() / ".quest_hand_view"            # 무선용 비밀키는 이 코드 폴더 밖에 둔다 (코드와 함께 공유되지 않게)
PAGES = {"/": "view.html", "/headset": "headset.html"}


class Hub:
    """퀘스트에서 온 가장 최근 손 관절을 들고 있다가 PC 화면으로 넘긴다."""

    def __init__(self):
        self.frame = {"hands": {}, "head": None}   # hands: {"left": [[x, y, z] x 25], "right": ...} (m)
        self.version = 0
        self.headsets = 0
        self.rate, self.count, self.t_rate = 0.0, 0, time.monotonic()
        self.t_last = 0.0
        self.hint = ""                             # 연결 전에 PC 화면에 띄울 안내
        self.changed = asyncio.Event()

    def put(self, hands, head):
        self.frame = {"hands": {s: p for s, p in hands.items() if s in ("left", "right") and len(p) == 25}, "head": head}
        self.version += 1
        self.count += 1
        self.t_last = time.monotonic()
        self.changed.set()

    def tick_rate(self):
        now = time.monotonic()
        if now - self.t_rate >= 1.0:
            self.rate, self.count, self.t_rate = self.count / (now - self.t_rate), 0, now

    def message(self):
        self.tick_rate()
        live = time.monotonic() - self.t_last < 0.5
        return json.dumps({"hands": self.frame["hands"] if live else {}, "head": self.frame["head"], "live": live,
                           "headset": self.headsets > 0, "rate": round(self.rate), "hint": self.hint}, ensure_ascii=False)


def http_page(pages, origins=None):
    """/in, /out 은 웹소켓으로, 나머지는 웹 화면으로.
    웹소켓은 이 프로그램이 띄운 화면에서 온 것만 받는다 (다른 웹사이트가 손 데이터를 가져가지 못하게)."""
    def handle(connection, request):
        path = request.path.split("?")[0]
        if path in ("/in", "/out"):
            allowed = origins or (f"https://{request.headers.get('Host')}",)
            return None if request.headers.get("Origin") in allowed else connection.respond(403, "forbidden\n")
        name = pages.get(path)
        body = (HERE / "web" / name).read_bytes() if name else b"not found"
        return Response(200 if name else 404, "OK" if name else "Not Found",
                        Headers({"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
                                 "Content-Length": str(len(body))}), body)
    return handle


def make_handler(hub, allow_view):
    async def from_headset(ws):
        hub.headsets += 1
        print("[연결] 퀘스트가 연결됐습니다.")
        try:
            async for msg in ws:
                try:
                    d = json.loads(msg)
                    hub.put(d.get("hands") or {}, d.get("head"))
                except (ValueError, TypeError, AttributeError):
                    continue
        except ConnectionClosed:
            pass
        finally:
            hub.headsets -= 1
            print("[연결] 퀘스트 연결이 끊겼습니다.")

    async def to_viewer(ws):
        sent = -1
        try:
            while True:
                try:                                          # 새 손이 오면 바로, 없으면 0.25 초마다 상태만
                    await asyncio.wait_for(hub.changed.wait(), 0.25)
                except asyncio.TimeoutError:
                    sent = -1
                hub.changed.clear()
                if hub.version != sent:
                    sent = hub.version
                    await ws.send(hub.message())              # 느리면 그동안의 프레임은 건너뛰고 최신만 보낸다
        except ConnectionClosed:
            pass

    async def handler(ws):
        path = ws.request.path.split("?")[0]
        if path == "/in":
            await from_headset(ws)
        elif path == "/out" and allow_view:
            await to_viewer(ws)
    return handler


# ---------------------------------------------------------------- 퀘스트 연결
def run(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


async def usb_loop(hub, port, open_browser):
    """USB 로 꽂힌 퀘스트를 찾아 이 PC 의 주소를 이어 준다. 다시 꽂아도 알아서 잇는다."""
    adb = shutil.which("adb")
    if adb is None:
        hub.hint = "adb 가 없습니다. 'sudo apt install adb' 로 설치하거나 --wifi 로 실행하세요."
        print("[USB]", hub.hint)
        return
    linked, opened, said = False, False, None
    while True:
        _, out = await asyncio.to_thread(run, adb, "devices")
        states = [l.split()[-1] for l in out.splitlines() if "\t" in l]
        if "device" in states:
            if not linked:
                code, out = await asyncio.to_thread(run, adb, "reverse", f"tcp:{port}", f"tcp:{port}")
                linked = code == 0
                if linked and open_browser and not opened:
                    await asyncio.to_thread(run, adb, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d",
                                            f"http://localhost:{port}/headset", "com.oculus.browser")
                    opened = True
            hub.hint = "퀘스트를 쓰고 '손 추적 시작'을 누르세요." if linked else "USB 연결에 실패했습니다: " + out
        elif "unauthorized" in states:
            linked, hub.hint = False, "퀘스트 안에 뜬 'USB 디버깅 허용'을 누르세요."
        else:
            linked, hub.hint = False, "퀘스트를 USB 로 연결하세요."
        if hub.hint != said:
            said = hub.hint
            print("[USB]", said)
        await asyncio.sleep(3)


def lan_addresses():
    """이 PC 의 공유기 주소 (도커 같은 가상 연결은 뺀다)."""
    code, out = run("ip", "-4", "-o", "addr", "show", "scope", "global")
    if code:                                                  # ip 명령이 없는 컴퓨터 (연결은 하지 않고 내 주소만 알아낸다)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return [s.getsockname()[0]]
    rows = [l.split() for l in out.splitlines()]
    return [r[3].split("/")[0] for r in rows if len(r) > 3 and not r[1].startswith(("docker", "br-", "veth", "virbr"))]


def tls_context():
    """퀘스트 브라우저는 https 에서만 손 추적을 허용한다. 이 PC 에서만 쓸 인증서를 처음 한 번 만든다."""
    key, crt = CERT_DIR / "key.pem", CERT_DIR / "cert.pem"
    if not (key.exists() and crt.exists()):
        CERT_DIR.mkdir(mode=0o700, exist_ok=True)
        code, out = run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                        "-subj", "/CN=quest-hand-view", "-keyout", str(key), "-out", str(crt))
        if code:
            raise SystemExit("인증서를 만들지 못했습니다 (openssl 필요):\n" + out)
        key.chmod(0o600)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    return ctx


async def amain(a):
    hub = Hub()
    view_url = f"http://localhost:{a.port}/"
    local = (f"http://localhost:{a.port}", f"http://127.0.0.1:{a.port}")
    servers = [await serve(make_handler(hub, True), "127.0.0.1", a.port, process_request=http_page(PAGES, local), max_size=2 ** 20)]
    tasks = []
    if a.wifi:                                              # 무선으로는 퀘스트용 화면만 열어 준다 (PC 화면은 이 PC 에서만)
        servers.append(await serve(make_handler(hub, False), "0.0.0.0", a.port + 1, ssl=tls_context(),
                                   process_request=http_page({"/": "headset.html"}), max_size=2 ** 20))
        urls = [f"https://{ip}:{a.port + 1}" for ip in lan_addresses()]
        hub.hint = "퀘스트 브라우저에서 여세요: " + "  또는  ".join(urls)
        print("[무선]", hub.hint, "\n[무선] 보안 경고가 나오면 '고급' -> '계속'을 누르세요.")
    else:
        tasks.append(asyncio.create_task(usb_loop(hub, a.port, not a.no_open)))
    print(f"[화면] {view_url}   (끝낼 때는 Ctrl+C)")
    if not a.no_open:
        await asyncio.to_thread(webbrowser.open, view_url)
    await asyncio.gather(*(s.serve_forever() for s in servers), *tasks)


def main():
    ap = argparse.ArgumentParser(description="퀘스트 손가락 관절을 PC 화면에 점과 선으로 보여 줍니다.")
    ap.add_argument("--wifi", action="store_true", help="USB 대신 무선으로 연결")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않음")
    try:
        asyncio.run(amain(ap.parse_args()))
    except KeyboardInterrupt:
        print("\n끝냈습니다.")
    except OSError as e:
        raise SystemExit(f"시작하지 못했습니다: {e}\n이미 켜져 있으면 끄거나 --port 로 다른 번호를 쓰세요.")


if __name__ == "__main__":
    main()
