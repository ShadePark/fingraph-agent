"""Neo4j Aura 연결. 접속 정보는 .env의 NEO4J_URI·NEO4J_USERNAME·NEO4J_PASSWORD (값은 로그에 남기지 않는다).

TLS 검증은 끄지 않는다. 이 개발 PC의 Windows 인증서 저장소에는 Aura 인증서 발급자(SSL Corporation)의
루트가 없어 neo4j+s:// 기본 검증이 SSLCertVerificationError로 실패했다(2026-12-21 실측). 그래서 certifi의
CA 묶음으로 검증한다: neo4j+s://host → neo4j://host + encrypted + TrustCustomCAs(certifi).
"""

import certifi
from neo4j import Driver, GraphDatabase, TrustCustomCAs

from fingraph.config import ConfigError, require_env

SECURE_SCHEMES = {"neo4j+s": "neo4j", "bolt+s": "bolt"}


def open_driver() -> Driver:
    uri = require_env("NEO4J_URI")
    scheme, sep, rest = uri.partition("://")
    if not sep or scheme not in SECURE_SCHEMES:
        raise ConfigError("NEO4J_URI는 neo4j+s:// 또는 bolt+s:// 형식이어야 함 (.env 확인)")
    return GraphDatabase.driver(
        f"{SECURE_SCHEMES[scheme]}://{rest}",
        auth=(require_env("NEO4J_USERNAME"), require_env("NEO4J_PASSWORD")),
        encrypted=True,
        trusted_certificates=TrustCustomCAs(certifi.where()),
    )
