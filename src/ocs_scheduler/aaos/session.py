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


class Session:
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

    def start(self):
        for target in (self.write, self.read, self.heartbeat):
            Thread(target=target, daemon=True).start()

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

    def retire(self):
        """Drain running handlers before the server admits a replacement."""
        self.close()
        self.pool.shutdown(wait=True)
        self.control.shutdown(wait=True)

    def enqueue(self, kind, body, **fields):
        try:
            self.out.put_nowait({"v": 1, "id": uuid4().hex, "kind": kind, "body": body} | fields)
        except Full:
            self.close()
            raise ConnectionError("send queue overflow")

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

    def write(self):
        try:
            while not self.closed.is_set():
                try:
                    send(self.sock, self.out.get(timeout=1))
                except Empty:
                    continue
        except (OSError, ValueError, TypeError):
            self.close()

    def heartbeat(self):
        while not self.closed.wait(5):
            if time.monotonic() - self.last >= 15:
                self.close()
                return
            self.enqueue("ping", {})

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
