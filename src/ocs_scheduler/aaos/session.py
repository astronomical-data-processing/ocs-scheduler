# 在同一条 TCP 连接上传递双向请求、应答和心跳。
"""One reader per peer. Only the reader resolves replies, even during nested RPC."""

import logging
import socket
import time
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Empty, Full, Queue
from threading import BoundedSemaphore, Event, Lock, Thread
from uuid import uuid4

from .protocol import receive, send

log = logging.getLogger(__name__)


# 维护连接上的待答请求、发送队列和后台工作线程。
class Session:
    # 绑定套接字与消息处理函数，按需启动后台线程。
    def __init__(self, sock, handler, *, autostart=True):
        self.sock, self.handler = sock, handler
        sock.settimeout(15)
        self.closed = Event()
        self.pending = {}
        self.lock = Lock()
        self.out = Queue(128)
        self.work = BoundedSemaphore(32)
        self.pool = ThreadPoolExecutor(4)
        self.control = ThreadPoolExecutor(2)
        self.last = time.monotonic()
        if autostart:
            self.start()

    # 启动发送、接收和心跳线程。
    def start(self):
        for target in (self.write, self.read, self.heartbeat):
            Thread(target=target, daemon=True).start()

    # 终止连接并通知仍在等待回复的调用方。
    def close(self):
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            for future in self.pending.values():
                future.set_exception(ConnectionError("session ended"))
            self.pending.clear()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        for pool in (self.pool, self.control):
            pool.shutdown(wait=False, cancel_futures=True)

    # 等待正在处理的请求结束，再允许新会话接管。
    def retire(self):
        """Drain running handlers before the server admits a replacement."""
        self.close()
        self.pool.shutdown(wait=True)
        self.control.shutdown(wait=True)

    # 把待发消息加入发送队列，避免多个线程同时写套接字。
    def enqueue(self, kind, body, **fields):
        try:
            self.out.put_nowait({"v": 1, "id": uuid4().hex, "kind": kind, "body": body} | fields)
        except Full:
            self.close()
            raise ConnectionError("send queue overflow")

    # 用唯一编号发起请求，等待对应回复或超时。
    def call(self, body, timeout=10):
        key, future = uuid4().hex, Future()
        with self.lock:
            if self.closed.is_set():
                raise ConnectionError("disconnected")
            self.pending[key] = future
        try:
            self.enqueue("request", body, id=key)
            reply = future.result(timeout)
            if "error" in reply:
                raise ValueError(reply["error"])
            return reply
        finally:
            with self.lock:
                self.pending.pop(key, None)

    # 按队列顺序把消息写入连接。
    def write(self):
        try:
            while not self.closed.is_set():
                try:
                    send(self.sock, self.out.get(timeout=1))
                except Empty:
                    continue
        except (OSError, ValueError, TypeError):
            self.close()

    # 定期检查连接活性并发送心跳。
    def heartbeat(self):
        while not self.closed.wait(5):
            if time.monotonic() - self.last >= 15:
                self.close()
                return
            self.enqueue("ping", {})

    # 执行对端请求，将结果或错误关联到原请求编号。
    def respond(self, key, body):
        try:
            try:
                reply = self.handler(body)
            except Exception:
                log.exception("RPC failed")
                reply = {"error": "invalid request or unavailable service"}
            self.enqueue("response", reply, reply_to=key)
        finally:
            self.work.release()

    # 持续读取消息，将应答交给等待者并分派对端请求。
    def read(self):
        try:
            while not self.closed.is_set():
                msg = receive(self.sock)
                kind, key, body = msg["kind"], msg["id"], msg["body"]
                if msg["v"] != 1 or not isinstance(key, str) or not isinstance(body, dict):
                    break
                self.last = time.monotonic()
                if kind == "response":
                    with self.lock:
                        future = self.pending.pop(msg["reply_to"], None)
                        if future:
                            future.set_result(body)
                elif kind == "request":
                    if not self.work.acquire(blocking=False):
                        break
                    op = body.get("GENERAL-INFO", {}).get("operate")
                    pool = self.control if op in ("control", "query", "etc") else self.pool
                    pool.submit(self.respond, key, body)
                elif kind == "ping":
                    self.enqueue("pong", {})
                elif kind != "pong":
                    break
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            Full,
            RuntimeError,
            AttributeError,
            RecursionError,
        ):
            pass
        finally:
            self.close()
