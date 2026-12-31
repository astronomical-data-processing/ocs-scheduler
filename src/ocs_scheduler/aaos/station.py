# 将调度器对台站的操作封装成当前会话上的反向请求。
"""Callbacks use the authenticated station's existing session."""


# 为指定望远镜创建绑定当前会话的调用函数。
def adapter(peer, tel_id):
    # 补齐操作名和望远镜编号后向 AAOS 发起请求。
    def call(operation, **fields):
        return peer.call(
            {"GENERAL-INFO": {"operate": operation}, "TELESCOPE-INFO": {"tel_id": tel_id}, **fields}
        )

    return call
