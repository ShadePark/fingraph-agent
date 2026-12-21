"""Aura에서 24시간마다 호출할 쓰기 작업. 스케줄러는 배포 단계에서 연결한다."""

from neo4j import Session


def heartbeat(session: Session) -> None:
    session.run("MERGE (h:Heartbeat {id: $id}) SET h.ts = datetime()", id=1).consume()
