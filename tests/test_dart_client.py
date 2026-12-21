"""DartClient 캐시·응답 검증 (네트워크 없음: _get만 바꾼 가짜 클라이언트). silent-failure 리뷰 반영."""

import io
import json
import zipfile
from datetime import date, timedelta

import pytest

from fingraph.ingest.dart_client import DartClient
from fingraph.ingest.dart_ingest import resolve_coverage
from fingraph.ingest.financials import DartResponseError

pytestmark = pytest.mark.unit

LIST_OK = {"status": "000", "message": "정상", "page_no": 1, "total_page": 1,
           "list": [{"rcept_no": "20261028800036", "rcept_dt": "20261028", "report_nm": "x "}]}  # fmt: skip


class FakeClient(DartClient):
    def __init__(self, raw_dir, payload: bytes) -> None:
        super().__init__("test-key", raw_dir)
        self.payload = payload
        self.calls = 0

    def _get(self, endpoint, params):
        self.calls += 1
        return self.payload


def zipped(content: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("doc.xml", content)
    return buf.getvalue()


def test_list_is_cached_when_window_ended_in_the_past(tmp_path):
    client = FakeClient(tmp_path, json.dumps(LIST_OK).encode())
    end = date.today() - timedelta(days=1)

    client.list_disclosures("00164779", date(2026, 1, 1), end, "I")
    items = client.list_disclosures("00164779", date(2026, 1, 1), end, "I")

    assert client.calls == 1
    assert items[0]["report_nm"] == "x"


def test_list_is_not_cached_when_window_reaches_today(tmp_path):
    client = FakeClient(tmp_path, json.dumps(LIST_OK).encode())

    client.list_disclosures("00164779", date(2026, 1, 1), date.today(), "I")
    client.list_disclosures("00164779", date(2026, 1, 1), date.today(), "I")

    assert client.calls == 2  # 오늘 늦게 접수된 공시가 빠지지 않도록 매번 새로 받는다


def test_empty_list_result_is_not_cached(tmp_path):
    client = FakeClient(tmp_path, json.dumps({"status": "013", "message": "조회된 데이타가 없습니다."}).encode())
    end = date.today() - timedelta(days=1)

    client.list_disclosures("00164779", date(2026, 1, 1), end, "I")
    client.list_disclosures("00164779", date(2026, 1, 1), end, "I")

    assert client.calls == 2


def test_list_response_without_expected_fields_raises(tmp_path):
    client = FakeClient(tmp_path, json.dumps({"status": "000", "message": "정상"}).encode())

    with pytest.raises(DartResponseError, match="list"):
        client.list_disclosures("00164779", date(2026, 1, 1), date(2026, 1, 31), "I")


def test_document_that_is_not_utf8_raises_dart_error(tmp_path):
    client = FakeClient(tmp_path, zipped("당기실적".encode("euc-kr")))

    with pytest.raises(DartResponseError, match="20261028800036"):
        client.document_html("20261028800036")


def test_broken_cached_document_raises_with_cache_hint(tmp_path):
    (tmp_path / "doc").mkdir()
    (tmp_path / "doc" / "20261028800036.zip").write_bytes(b"PK broken")
    client = FakeClient(tmp_path, b"")

    with pytest.raises(DartResponseError, match="캐시"):
        client.document_html("20261028800036")


def test_resolve_coverage_names_missing_stock_codes():
    mapping = {"000660": ("00164779", "corp 00164779")}

    with pytest.raises(ValueError, match="999999"):
        resolve_coverage(["000660", "999999"], mapping)


def test_multi_file_annual_report_reads_main_document(tmp_path):
    # 사업보고서 ZIP: 본문 {rcept_no}.xml + 첨부 _00760·_00761 (20260317000635 실측 구조)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("20260317000635_00760.xml", "감사보고서".encode())
        z.writestr("20260317000635.xml", "사업보고서 본문".encode())
        z.writestr("20260317000635_00761.xml", "연결감사보고서".encode())
    client = FakeClient(tmp_path, buf.getvalue())

    assert client.document_html("20260317000635") == "사업보고서 본문"
