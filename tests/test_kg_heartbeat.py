from unittest.mock import Mock

from fingraph.kg.heartbeat import heartbeat


def test_heartbeat_uses_merge():
    session = Mock()
    heartbeat(session)
    query = session.run.call_args.args[0]
    assert "MERGE (h:Heartbeat {id: $id})" in query
    assert "SET h.ts = datetime()" in query
    session.run.return_value.consume.assert_called_once()
