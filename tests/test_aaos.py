# 检查 AAOS 消息边界和套接字上的请求应答。
import socket
import threading

import pytest

from ocs_scheduler.aaos.protocol import HEADER, receive, send
from ocs_scheduler.aaos.server import Server


# 验证非法长度的消息帧会被拒绝。
def test_bad_length():
    a, b = socket.socketpair()
    with a, b:
        a.sendall(HEADER.pack(65537))
        with pytest.raises(ValueError):
            receive(b)


# 通过套接字检查台站与调度器的消息交换。
def test_socket_exchange(scheduler, req, now):
    s = scheduler
    with Server(("127.0.0.1", 0), s, "test") as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        client = socket.create_connection(server.server_address)
        send(client, {"kind": "hello", "v": 1, "key": "test", "tel_id": s.site.tel_id})
        assert receive(client)["kind"] == "welcome"
        from ocs_scheduler.aaos.session import Session

        peer = Session(client, lambda body: {})

        # 发送指定操作并读取对应的台站协议回复。
        def exchange(op, **kwargs):
            try:
                return peer.call(
                    {
                        "GENERAL-INFO": {"operate": op, "timestam": now.isoformat()},
                        "TELESCOPE-INFO": {"tel_id": s.site.tel_id},
                        **kwargs,
                    }
                )
            except ValueError:
                return {"error": True}

        try:
            assert exchange("request")["TARGET-INFO"]["targname"] == "daytime"
            assert "error" in exchange("request", **{"TELESCOPE-INFO": {"tel_id": 2}})
            assert exchange("push", request=req.model_dump(mode="json"))["ack"] == req.request_id
            task = exchange("request")
            assert task["TELESCOPE-INFO"]["nframes"] == 5
            assert "task_id" not in task["GENERAL-INFO"]
            assert exchange("request")["OCS"]["action"] == "WAIT"
            result = {
                "dispatch_id": task["GENERAL-INFO"]["dispatch_id"],
                "task_id": "81",
                "event_id": "E1",
                "ended_at": now.isoformat(),
                "actual_nframes": 5,
                "status": "COMPLETE",
                "released": True,
            }
            for _ in range(2):
                assert exchange("result", result=result) == {"ack": "E1"}
            assert exchange("query")["active"] is None
        finally:
            peer.close()
            server.shutdown()
            thread.join()
