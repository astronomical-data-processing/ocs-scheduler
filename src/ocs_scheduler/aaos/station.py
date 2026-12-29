"""Callbacks use the authenticated station's existing session."""


def adapter(peer, tel_id):
    def call(operation, **fields):
        return peer.call(
            {"GENERAL-INFO": {"operate": operation}, "TELESCOPE-INFO": {"tel_id": tel_id}, **fields}
        )

    return call
