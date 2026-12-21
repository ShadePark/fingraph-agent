"""OpenDART 호출과 data/raw 캐시. 필드명은 2026-12-21 실제 응답으로 확인했다.

- corpCode.xml: ZIP → CORPCODE.xml <list>{corp_code, corp_name, stock_code}
- list.json: status, total_page, list[]{corp_code, corp_name, stock_code, report_nm, rcept_no, rcept_dt, rm}
- fnlttSinglAcntAll.json: status "000" 정상, "013" 조회된 데이타 없음
- document.xml: ZIP 1개 파일(HTML, UTF-8 바이트)
API 키는 로그·예외 메시지에 넣지 않는다.
"""

import io
import json
import logging
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from pathlib import Path

import requests

from fingraph.ingest.financials import DartResponseError

log = logging.getLogger(__name__)

BASE_URL = "https://opendart.fss.or.kr/api"
RAW_DIR = Path("data/raw")
TIMEOUT_S = 60
PAGE_COUNT = 100
OK = "000"
NO_DATA = "013"


class DartClient:
    def __init__(self, api_key: str, raw_dir: Path = RAW_DIR) -> None:
        self._key = api_key
        self._raw = raw_dir

    def _get(self, endpoint: str, params: dict[str, str | int]) -> bytes:
        try:
            resp = requests.get(f"{BASE_URL}/{endpoint}", params={"crtfc_key": self._key, **params}, timeout=TIMEOUT_S)
            resp.raise_for_status()
        except requests.RequestException as e:  # 예외 문자열에 키가 든 URL이 있을 수 있어 종류만 남긴다
            raise DartResponseError(f"{endpoint} 요청 실패: {type(e).__name__}") from None
        return resp.content

    def _json(self, endpoint: str, params: dict[str, str | int]) -> dict:
        data = json.loads(self._get(endpoint, params))
        if data.get("status") not in (OK, NO_DATA):
            raise DartResponseError(f"{endpoint} {params}: {data.get('status')} {data.get('message')}")
        return data

    @staticmethod
    def _write(path: Path, content: bytes) -> None:
        """임시 파일에 쓴 뒤 바꿔 끼운다. 중간에 끊겨도 깨진 캐시가 남지 않는다."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(content)
        tmp.replace(path)

    def _cached(self, path: Path, fetch) -> bytes:
        if path.exists():
            return path.read_bytes()
        content = fetch()
        self._write(path, content)
        return content

    def corp_codes(self) -> dict[str, tuple[str, str]]:
        """stock_code → (corp_code, corp_name)."""

        def fetch() -> bytes:
            content = self._get("corpCode.xml", {})
            if content[:2] != b"PK":
                raise DartResponseError(f"corpCode 응답이 ZIP이 아님: {content[:100]!r}")
            return content

        content = self._cached(self._raw / "corpCode.zip", fetch)
        root = ET.fromstring(zipfile.ZipFile(io.BytesIO(content)).read("CORPCODE.xml"))
        out: dict[str, tuple[str, str]] = {}
        for e in root.iter("list"):
            stock_code = (e.findtext("stock_code") or "").strip()
            if stock_code:
                out[stock_code] = ((e.findtext("corp_code") or "").strip(), (e.findtext("corp_name") or "").strip())
        return out

    def list_disclosures(self, corp_code: str, bgn: date, end: date, pblntf_ty: str) -> list[dict]:
        """공시 목록 전체 페이지. report_nm 앞뒤 공백은 지운다.

        기간이 끝난(end < 오늘) 비어 있지 않은 결과만 캐시한다. 오늘까지인 목록이나 빈 결과를 캐시하면
        나중에 접수된 공시가 계속 빠진다.
        """
        path = self._raw / "list" / f"{corp_code}_{pblntf_ty}_{bgn:%Y%m%d}_{end:%Y%m%d}.json"
        if path.exists():
            items = json.loads(path.read_bytes())
        else:
            items = self._fetch_list(corp_code, bgn, end, pblntf_ty)
            if items and end < date.today():
                self._write(path, json.dumps(items, ensure_ascii=False).encode("utf-8"))
        return [{**it, "report_nm": it["report_nm"].strip()} for it in items]

    def _fetch_list(self, corp_code: str, bgn: date, end: date, pblntf_ty: str) -> list[dict]:
        items: list[dict] = []
        page = 1
        while True:
            params = {"corp_code": corp_code, "bgn_de": f"{bgn:%Y%m%d}", "end_de": f"{end:%Y%m%d}",
                      "pblntf_ty": pblntf_ty, "page_no": page, "page_count": PAGE_COUNT}  # fmt: skip
            data = self._json("list.json", params)
            if data["status"] == NO_DATA:
                return items
            try:
                items.extend(data["list"])
                total_page = int(data["total_page"])
            except (KeyError, TypeError, ValueError) as e:
                raise DartResponseError(f"list.json 응답에 list·total_page 필드 없음 ({type(e).__name__})") from e
            if page >= total_page:
                return items
            page += 1

    def fnltt(self, corp_code: str, year: int, reprt_code: str, fs_div: str) -> dict:
        """fnlttSinglAcntAll 응답 그대로. status가 "013"이면 아직 제출 전이거나 해당 재무제표가 없다.

        "000"만 캐시한다. "013"을 캐시하면 나중에 보고서가 제출돼도 계속 없는 것으로 읽힌다.
        """
        path = self._raw / "fnltt" / f"{corp_code}_{year}_{reprt_code}_{fs_div}.json"
        if path.exists():
            return json.loads(path.read_bytes())
        params = {"corp_code": corp_code, "bsns_year": str(year), "reprt_code": reprt_code, "fs_div": fs_div}
        data = self._json("fnlttSinglAcntAll.json", params)
        if data["status"] == OK:
            self._write(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        return data

    def document_html(self, rcept_no: str) -> str:
        def fetch() -> bytes:
            content = self._get("document.xml", {"rcept_no": rcept_no})
            if content[:2] != b"PK":
                raise DartResponseError(f"document {rcept_no} 응답이 ZIP이 아님: {content[:100]!r}")
            return content

        path = self._raw / "doc" / f"{rcept_no}.zip"
        try:
            with zipfile.ZipFile(io.BytesIO(self._cached(path, fetch))) as z:
                names = z.namelist()
                # 사업보고서는 본문 {rcept_no}.xml과 첨부(_00760·_00761 감사보고서)가 함께 온다(실측). 본문만 읽는다.
                main = names[0] if len(names) == 1 else f"{rcept_no}.xml"
                if main not in names:
                    raise DartResponseError(f"document {rcept_no}: ZIP 안 본문 파일을 특정할 수 없음 {names}")
                return z.read(main).decode("utf-8")  # meta는 euc-kr이지만 실제 바이트는 UTF-8 (실측)
        except zipfile.BadZipFile as e:
            raise DartResponseError(f"document {rcept_no}: 깨진 ZIP. 캐시 {path.name} 삭제 후 재시도") from e
        except UnicodeDecodeError as e:
            raise DartResponseError(f"document {rcept_no}: UTF-8이 아닌 원문 (지원하지 않는 양식)") from e
