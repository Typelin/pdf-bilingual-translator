"""LAN access for phones on the same Wi-Fi.

The main server stays on 127.0.0.1. When the user turns LAN access on, a
second listener on 0.0.0.0 serves the same app. Requests from other machines
must carry a device cookie obtained by pairing: the PC shows a short-lived
6-digit code (also embedded in a QR code), the phone submits it once and gets
a long random token. Only the SHA-256 of each token is stored.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import subprocess
import threading
import time
from typing import Any

import uvicorn

logger = logging.getLogger("app")

COOKIE = "pdfbt_device"
COOKIE_MAX_AGE = 400 * 24 * 3600  # browsers cap cookie lifetime at 400 days
CODE_TTL = 600
MAX_FAILS = 5
LAN_PORTS = range(7960, 7980)
LOOPBACK = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
_VIRTUAL = ("vethernet", "virtualbox", "vmware", "hyper-v", "wsl", "docker", "loopback",
            "tailscale", "zerotier", "bluetooth", "teredo", "isatap", "npcap", "vpn")


def is_loopback(host: str | None) -> bool:
    return (host or "") in LOOPBACK


def _private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and a.is_private and not a.is_loopback and not a.is_link_local


def lan_addresses() -> list[str]:
    """Private IPv4 addresses of this PC, the one on the default route first."""
    primary = None
    with contextlib.suppress(OSError):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1; connect() on UDP sends nothing
            primary = s.getsockname()[0]
    found: list[str] = []
    try:
        import psutil

        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            if any(v in name.lower() for v in _VIRTUAL):
                continue
            st = stats.get(name)
            if st is not None and not st.isup:
                continue
            found += [a.address for a in addrs if a.family == socket.AF_INET and _private(a.address)]
    except Exception:  # noqa: BLE001
        logger.debug("interface enumeration failed", exc_info=True)
    out = [primary] if primary and _private(primary) else []
    return out + [ip for ip in found if ip not in out]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def device_label(user_agent: str) -> str:
    ua = user_agent or ""
    for key, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android 裝置"),
                       ("Macintosh", "Mac"), ("Windows", "Windows 電腦"), ("Linux", "Linux 電腦")):
        if key in ua:
            return label
    return "未知裝置"


class _QuietServer(uvicorn.Server):
    """Second uvicorn server on the main loop; the main server owns the signals."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class LanAccess:
    def __init__(self, config):
        self.config = config
        self.server: _QuietServer | None = None
        self.task: asyncio.Task | None = None
        self.port: int | None = None
        self.error: str | None = None
        self.code: dict[str, Any] | None = None
        self._addr_cache: tuple[float, list[str]] = (0.0, [])
        self._fw_cache: tuple[float, dict[str, Any] | None] = (0.0, None)
        self._lock = threading.Lock()

    # ---- addresses ----------------------------------------------------------
    def addresses(self) -> list[str]:
        at, ips = self._addr_cache
        if time.monotonic() - at > 15:
            ips = lan_addresses()
            self._addr_cache = (time.monotonic(), ips)
        return ips

    def urls(self) -> list[str]:
        return [f"http://{ip}:{self.port}/" for ip in self.addresses()] if self.port else []

    def host_allowed(self, host: str, local: bool) -> bool:
        """Reject foreign Host headers (DNS rebinding)."""
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if name in ("127.0.0.1", "localhost", "[::1]"):
            return local
        return self.port is not None and name in self.addresses()

    # ---- listener -----------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.server is not None

    def _bind(self, main_port: int) -> socket.socket:
        preferred = main_port + 100 if main_port + 100 in LAN_PORTS else None
        for port in ([preferred] if preferred else []) + [p for p in LAN_PORTS if p != preferred]:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(("0.0.0.0", port))
                return sock
            except OSError:
                sock.close()
        raise ValueError(f"找不到可用的連接埠（{LAN_PORTS[0]}–{LAN_PORTS[-1]} 都被占用）")

    async def start(self, app, main_port: int) -> None:
        if self.server:
            return
        sock = self._bind(main_port)
        port = sock.getsockname()[1]
        cfg = uvicorn.Config(app, host="0.0.0.0", port=port, lifespan="off", log_level="warning",
                             access_log=False, proxy_headers=False, server_header=False,
                             timeout_graceful_shutdown=3)
        server = _QuietServer(cfg)
        # Sockets are bound here so uvicorn never calls sys.exit() on a bind error.
        task = asyncio.create_task(server.serve(sockets=[sock]))
        for _ in range(100):
            if server.started or task.done():
                break
            await asyncio.sleep(0.05)
        if not server.started:
            server.should_exit = True
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(task, 3)
            sock.close()
            self.error = "手機連線無法啟動，請重新啟動翻譯工具再試"
            raise ValueError(self.error)
        self.server, self.task, self.port, self.error = server, task, port, None
        self._fw_cache = (0.0, None)
        logger.warning("手機連線已開啟：%s", ", ".join(self.urls()) or f"連接埠 {port}")

    async def stop(self) -> None:
        server, task = self.server, self.task
        self.server = self.task = self.port = None
        self.code = None
        if server:
            server.should_exit = True
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(task, 5)
            logger.warning("手機連線已關閉")

    # ---- pairing ------------------------------------------------------------
    def new_code(self) -> dict[str, Any]:
        self.code = {"code": f"{secrets.randbelow(10**6):06d}", "expires": time.time() + CODE_TTL, "fails": 0}
        return self.code_info()

    def code_info(self) -> dict[str, Any] | None:
        c = self.code
        if not c or time.time() > c["expires"]:
            return None
        return {"code": c["code"], "expires": c["expires"]}

    def pair(self, code: str, name: str, user_agent: str, ip: str) -> tuple[str, dict[str, Any]]:
        with self._lock:
            c = self.code
            if not c or time.time() > c["expires"]:
                raise ValueError("配對碼已過期，請輸入電腦「設定 → 手機連線」目前顯示的那一組")
            if not hmac.compare_digest(str(code).strip(), c["code"]):
                c["fails"] += 1
                left = MAX_FAILS - c["fails"]
                if left <= 0:
                    self.code = None
                    raise ValueError("配對碼錯太多次，已經失效。電腦上會自動換一組新的，請輸入新的那組")
                raise ValueError(f"配對碼不對，還可以再試 {left} 次")
            self.code = None
            token = secrets.token_urlsafe(32)
            now = time.time()
            device = {"id": secrets.token_hex(6), "name": (name or "").strip()[:40] or device_label(user_agent),
                      "hash": _hash(token), "created": now, "last_seen": now, "ip": ip}
            self.config.add_lan_device(device)
            return token, self.public_device(device)

    def device_for(self, token: str | None, ip: str) -> dict[str, Any] | None:
        if not token:
            return None
        h = _hash(token)
        for d in self.config.lan_settings()["devices"]:
            if hmac.compare_digest(d["hash"], h):
                self.config.touch_lan_device(d["id"], ip)
                return d
        return None

    @staticmethod
    def public_device(d: dict[str, Any]) -> dict[str, Any]:
        return {k: d.get(k) for k in ("id", "name", "created", "last_seen", "ip")}

    # ---- Windows firewall ---------------------------------------------------
    def firewall(self) -> dict[str, Any] | None:
        """Inbound rules Windows holds for this Python and the network category."""
        at, cached = self._fw_cache
        if cached is not None and time.monotonic() - at < 30:
            return cached
        try:
            import psutil

            exe = psutil.Process().exe().replace("'", "''")
            script = (
                "$ErrorActionPreference='SilentlyContinue';"
                f"$p='{exe}';"
                "$r=@(Get-NetFirewallApplicationFilter -Program $p | Get-NetFirewallRule |"
                " Where-Object { [string]$_.Enabled -eq 'True' -and [string]$_.Direction -eq 'Inbound' } |"
                " ForEach-Object { @{a=[string]$_.Action; p=[string]$_.Profile} });"
                "$n=@(Get-NetConnectionProfile | ForEach-Object { [string]$_.NetworkCategory });"
                "@{rules=$r; net=$n} | ConvertTo-Json -Compress -Depth 4"
            )
            enc = base64.b64encode(script.encode("utf-16-le")).decode()
            out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                                 capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            data = json.loads(out.stdout.decode("utf-8", "replace").strip() or "{}")
        except Exception:  # noqa: BLE001
            logger.debug("firewall query failed", exc_info=True)
            return None
        rules = data.get("rules") or []
        rules = [rules] if isinstance(rules, dict) else rules
        nets = data.get("net") or []
        nets = [nets] if isinstance(nets, str) else nets
        category = "Public" if "Public" in nets else ("Private" if "Private" in nets else (nets[0] if nets else ""))

        def covers(rule: dict[str, Any]) -> bool:
            prof = rule.get("p") or ""
            return prof == "Any" or not category or ("Public" in prof if category == "Public" else
                                                       ("Domain" in prof if category.startswith("Domain") else "Private" in prof))

        applicable = [r for r in rules if covers(r)]
        if any(r.get("a") == "Block" for r in applicable):
            state = "blocked"
        elif any(r.get("a") == "Allow" for r in applicable):
            state = "allowed"
        else:
            state = "none"
        result = {"state": state, "network": category}
        self._fw_cache = (time.monotonic(), result)
        return result

    # ---- status for the settings page --------------------------------------
    def status(self) -> dict[str, Any]:
        s = self.config.lan_settings()
        return {
            "enabled": s["enabled"],
            "running": self.running,
            "port": self.port,
            "urls": self.urls(),
            "error": self.error,
            "code": self.code_info(),
            "devices": [self.public_device(d) for d in s["devices"]],
        }
