# 定义 TCP 消息帧和独立服务的 AAOS 请求格式。
"""TCP v1: big-endian uint32 byte length and UTF-8 JSON."""

import json
import struct
from typing import Literal

from pydantic import Field

from ..models import Conditions, Identifier, Model, TaskResult, Timestamp
from .siu import encode

HEADER = struct.Struct("!I")
MAX_FRAME = 65536


# 循环接收指定字节数，连接提前关闭时报告消息截断。
def read_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ValueError("truncated packet")
        buf.extend(chunk)
    return buf


# 校验长度前缀并将一帧 UTF-8 消息解码为 JSON 对象。
def receive(sock):
    (n,) = HEADER.unpack(read_exact(sock, HEADER.size))
    if not 1 <= n <= MAX_FRAME:
        raise ValueError("invalid packet length")
    raw = read_exact(sock, n)
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict):
        raise TypeError("object required")
    return obj


# 将消息编码为 JSON，检查大小后连同四字节长度前缀发送。
def send(sock, msg):
    raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > MAX_FRAME:
        raise ValueError("payload too large")
    sock.sendall(HEADER.pack(len(raw)) + raw)


# 约束操作类型及关联请求或派发所需的标识。
class Header(Model):
    operate: Literal[
        "request", "result", "query", "conditions", "push", "bind", "sent", "withdraw", "reconcile"
    ]
    timestam: str | None = None
    request_id: Identifier | None = None
    dispatch_id: Identifier | None = None


# 关联调度派发号、台站任务号和可选的下发时间。
class Receipt(Model):
    dispatch_id: Identifier
    task_id: Identifier
    dispatched_at: Timestamp | None = None


# 指定要撤回的观测请求及其版本。
class Withdrawal(Model):
    request_id: Identifier
    revision: int = Field(ge=1)


# 校验消息中的望远镜编号类型。
class Telescope(Model):
    tel_id: int = Field(strict=True)


# 核对望远镜身份，按操作类型调用独立调度服务并构造回复。
def handle(scheduler, msg):
    header = Header.model_validate(msg.get("GENERAL-INFO"))
    tel = Telescope.model_validate(msg.get("TELESCOPE-INFO"))
    if tel.tel_id != scheduler.site.tel_id:
        raise ValueError("unknown telescope")
    op = header.operate
    if op == "request":
        return encode(
            scheduler.get_next_task(header.request_id), scheduler.site, native=not header.request_id
        )
    if op in ("bind", "sent"):
        receipt = Receipt.model_validate(msg.get("receipt"))
        if (op == "sent") != (receipt.dispatched_at is not None):
            raise ValueError("receipt time required only for sent")
        scheduler.bind(receipt.dispatch_id, receipt.task_id, receipt.dispatched_at)
        return {"ack": receipt.dispatch_id}
    if op == "withdraw":
        w = Withdrawal.model_validate(msg.get("withdraw"))
        return {"withdrawn": scheduler.withdraw(w.request_id, w.revision)}
    if op == "reconcile":
        if not header.dispatch_id:
            raise ValueError("missing dispatch")
        return scheduler.reconcile(header.dispatch_id)
    if op == "query":
        if header.dispatch_id:
            return {"record": scheduler.lookup(header.dispatch_id)}
        return scheduler.query()
    if op == "conditions":
        scheduler.observe_conditions(Conditions.model_validate(msg.get("conditions")))
    if op == "result":
        result = TaskResult.model_validate(msg.get("result"))
        scheduler.report_result(result)
        return {"ack": result.event_id}
    if op == "push":
        request = scheduler.resolve(msg.get("request"))
        scheduler.submit([request])
        return {"ack": request.request_id, **scheduler.control()}
    if op == "conditions" and scheduler.station:
        return {"ack": op, **scheduler.control()}
    return {"ack": op}
