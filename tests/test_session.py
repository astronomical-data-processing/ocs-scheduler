# 验证双向 TCP 会话、模拟时钟和断线恢复。
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from ocs_scheduler.aaos.protocol import HEADER, receive
from ocs_scheduler.aaos.session import Session
from ocs_scheduler.clock import Clock
from ocs_scheduler.simulator import Device


# 检查分片、粘连及截断的 TCP 消息帧。
def test_frames_fragmented_coalesced_truncated():
    a, b = socket.socketpair()
    with a, b:
        raw = json.dumps({"id": "a"}).encode()
        packet = HEADER.pack(len(raw)) + raw
        assert packet[:4] == len(raw).to_bytes(4, "big")
        a.sendall(packet[:2])
        a.sendall(packet[2:] + packet + packet[:-1])
        a.shutdown(socket.SHUT_WR)
        assert receive(b) == receive(b) == {"id": "a"}
        with pytest.raises(ValueError, match="truncated"):
            receive(b)


# 模拟双向并发调用及超时后才到达的应答。
def test_full_duplex_and_late_reply():
    # Four blocked calls must not starve reverse control requests.
    a, b = socket.socketpair()
    barrier = threading.Barrier(4, timeout=3)
    release = threading.Event()

    # 按测试场景延迟回复或向请求方反向调用。
    def handler(body):
        if "slow" in body:
            release.wait(2)
            return body
        barrier.wait()
        return server.call({"GENERAL-INFO": {"operate": "control"}, "n": body["n"]})

    server = Session(a, handler)
    client = Session(b, lambda m: {"answer": m["n"]})
    try:
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(lambda n: client.call({"n": n}), range(4)))
        assert answers == [{"answer": n} for n in range(4)]
        with pytest.raises(TimeoutError):
            client.call({"slow": 1}, timeout=0.02)
        release.set()
        assert server.call({"n": 7}) == {"answer": 7}
    finally:
        client.close()
        server.close()


# 检查时间基准持久化及配置不一致时的拒绝行为。
def test_clock_persisted_and_mismatch(tmp_path):
    from conftest import ROOT

    config = ROOT / "config/simulation.yaml"
    path = tmp_path / "clock.json"
    clock = Clock(config, path)
    anchor = clock.sync()
    now = clock()
    restored = Clock(config, path)
    assert abs(restored() - now) < timedelta(seconds=2)
    with pytest.raises(ValueError):
        restored.sync(anchor | {"epoch": 0})


# 验证过期控制指令被拒绝且重复指令不会重复执行。
def test_stale_and_repeated_control(site, tmp_path, now):
    device = Device(site, lambda: now, tmp_path / "state.json")
    device.update(dispatch="D17")
    message = {
        "GENERAL-INFO": {"operate": "control"},
        "command": {"action": "INTERRUPT", "command_id": "C1", "dispatch_id": "D16"},
    }
    assert not device.callback(message)["accepted"]
    message["command"].update(dispatch_id="D17", command_id="C2")
    assert (
        device.callback(message)
        == device.callback(message)
        == {"accepted": True, "command_id": "C2"}
    )
    assert device.state["stop"] == "C2"


# 模拟确认丢失后从持久化状态重新提交结果。
def test_lost_ack_replays_persisted_result(scheduler, req, now, tmp_path):
    scheduler.submit([req])
    task = scheduler.get_next_task("R17")
    d = task.dispatch_id
    scheduler.bind(d, "81")
    path = tmp_path / "state.json"
    device = Device(scheduler.site, scheduler.clock, path)
    result = {
        "dispatch_id": d,
        "event_id": "E42",
        "task_id": "81",
        "status": "COMPLETE",
        "actual_nframes": 5,
        "ended_at": now.isoformat(),
        "released": True,
    }
    device.update(dispatch=d, id="81", result=result)
    from ocs_scheduler.aaos.protocol import handle

    # 把模拟台站消息传给调度器协议处理入口。
    def deliver(op, **fields):
        return handle(
            scheduler,
            {
                "GENERAL-INFO": {"operate": op},
                "TELESCOPE-INFO": {"tel_id": scheduler.site.tel_id},
                **fields,
            },
        )

    # 在消息已送达后模拟连接中断，使台站收不到确认。
    def lose(op, **fields):
        deliver(op, **fields)
        raise ConnectionError()

    device.rpc = lose
    with pytest.raises(ConnectionError):
        device.observe()
    restored = Device(scheduler.site, scheduler.clock, path)
    restored.rpc = deliver
    restored.observe()
    assert "dispatch" not in restored.state
    assert scheduler.lookup(d)["result"]["event_id"] == "E42"
    with pytest.raises(ValueError, match="event_id conflict"):
        deliver("result", result=result | {"reason": "changed"})
    with scheduler.db.transaction() as repo:
        repo.cur.execute(
            "SELECT count(*) FROM ocs.events WHERE tel_id=%s AND event_id='E42'",
            (scheduler.site.tel_id,),
        )
        assert repo.cur.fetchone()["count"] == 1


# 检查握手认证以及新连接接管旧会话。
def test_auth_and_session_replacement(scheduler):
    from ocs_scheduler.aaos.protocol import send
    from ocs_scheduler.aaos.server import Server

    with Server(("127.0.0.1", 0), scheduler, "secret") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        hello = {"v": 1, "kind": "hello", "key": "secret", "tel_id": scheduler.site.tel_id}
        try:
            with socket.create_connection(server.server_address, timeout=3) as first:
                send(first, hello)
                original = receive(first)["session"]
                with socket.create_connection(server.server_address, timeout=3) as bad:
                    send(bad, hello | {"key": "wrong"})
                    assert not bad.recv(1)
                send(first, {"kind": "ping", "id": "1", "body": {}, "v": 1})
                assert receive(first)["kind"] == "pong"
                with socket.create_connection(server.server_address, timeout=3) as second:
                    send(second, hello)
                    assert receive(second)["session"] != original
                    assert not first.recv(1)
        finally:
            server.shutdown()
            thread.join()


# 验证提交请求等待应答期间仍能响应反向调用。
def test_callback_while_push_waits(scheduler, req, now):
    from ocs_scheduler.aaos.protocol import handle
    from ocs_scheduler.aaos.station import adapter

    a, b = socket.socketpair()
    calls = []

    # 记录反向操作并返回模拟台站确认。
    def callback(body):
        calls.append(body["GENERAL-INFO"]["operate"])
        if "command" in body:
            return {"command_id": body["command"]["command_id"], "accepted": True}
        return {"dispatch_id": body["dispatch_id"]}

    server = Session(a, lambda msg: handle(scheduler, msg))
    station = Session(b, callback)
    scheduler.station = adapter(server, scheduler.site.tel_id)

    # 通过台站会话发起带望远镜编号的请求。
    def ask(op, **kwargs):
        return station.call(
            {
                "GENERAL-INFO": {"operate": op},
                "TELESCOPE-INFO": {"tel_id": scheduler.site.tel_id},
                **kwargs,
            }
        )

    try:
        ask("push", request=req.model_dump(mode="json"))
        task = ask("request")
        d = task["GENERAL-INFO"]["dispatch_id"]
        hidden = req.model_dump(mode="json") | {
            "target": "hidden",
            "request_id": "hidden",
            "level": "L0",
            "dec": -89,
        }
        assert ask("push", request=hidden)["advice"] is None
        alert = req.model_dump(mode="json") | {"request_id": "alert", "level": "L0"}
        assert ask("push", request=alert)["control"]["accepted"]
        assert station.call(
            {
                "GENERAL-INFO": {"operate": "reconcile", "dispatch_id": d},
                "TELESCOPE-INFO": {"tel_id": scheduler.site.tel_id},
            }
        ) == {"dispatch_id": d}
        assert calls == ["control", "query"]
        assert scheduler.query()["active"]["dispatch_id"] == d
    finally:
        station.close()
        server.close()
