# 接受 AAOS 连接，完成身份验证并管理当前台站会话。
"""Single authenticated station, no reverse listener."""

import hmac
import logging
import socketserver
from copy import copy
from threading import Lock
from uuid import uuid4

from .protocol import handle, receive, send
from .session import Session
from .station import adapter

log = logging.getLogger(__name__)


# 负责单个连接的握手、会话接管与退出。
class Handler(socketserver.BaseRequestHandler):
    # 校验接入信息，为当前连接选择轮询或独立服务的消息处理方式。
    def handle(self):
        server = self.server
        sock = self.request
        sock.settimeout(5)
        try:
            hello = receive(sock)
            if (
                hello.get("v") != 1
                or hello.get("kind") != "hello"
                or hello.get("tel_id") != server.scheduler.site.tel_id
                or not hmac.compare_digest(hello.get("key", ""), server.key)
            ):
                return
            clock = getattr(server.scheduler, "clock", None)
            if hasattr(clock, "config") and hello.get("run") != clock.config["run"]:
                return
            with server.slot:
                if server.peer:
                    server.peer.retire()
                scheduler = copy(server.scheduler)
                if hasattr(scheduler, "session"):
                    peer = Session(sock, scheduler.dispatch, autostart=False)
                    scheduler.session(hello["run"], peer)
                    send(sock, {"kind": "welcome", "v": 1, "session": uuid4().hex})
                    server.peer = peer
                    peer.start()
                else:
                    clock = scheduler.clock
                    anchor = clock.sync() if hasattr(clock, "sync") else None
                    send(
                        sock,
                        {
                            "kind": "welcome",
                            "v": 1,
                            "session": uuid4().hex,
                            "anchor": anchor,
                            "utc": clock().isoformat(),
                        },
                    )
                    peer = Session(sock, lambda body: handle(scheduler, body), autostart=False)
                    scheduler.station = adapter(peer, scheduler.site.tel_id)
                    server.peer = peer
                    peer.start()
                log.info("station connected tel=%s", scheduler.site.tel_id)
            peer.closed.wait()
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            log.warning("handshake failed")


# 持有调度服务、连接密钥和当前活动会话的 TCP 服务器。
class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    # 校验密钥并初始化监听地址及会话管理状态。
    def __init__(self, address, scheduler, key):
        if not key:
            raise ValueError("AAOS_KEY required")
        self.scheduler, self.key = scheduler, key
        self.slot = Lock()
        self.peer = None
        super().__init__(address, Handler)

    # 关闭活动会话并释放服务器监听资源。
    def server_close(self):
        if self.peer:
            self.peer.close()
        super().server_close()
