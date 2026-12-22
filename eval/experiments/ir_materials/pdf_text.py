"""Zero-dependency PDF page-by-page text extractor for IR presentations.

Supports PDF 1.4-1.7 with FlateDecode streams, ObjStm compressed objects,
Page tree traversal, Form XObjects, ToUnicode CMaps (bfchar/bfrange),
and coordinate-based line reconstruction using Python's standard library only.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass
from pathlib import Path

_OBJ_RE = re.compile(rb"(?:^|[\r\n])\s*(\d+)\s+(\d+)\s+obj\b", re.S)
_REF_RE = re.compile(rb"(\d+)\s+\d+\s+R\b")
_STREAM_KW = re.compile(rb"stream(?:\r\n|\n|\r)")


@dataclass(frozen=True)
class PageText:
    page: int
    text: str


class _PDFDoc:
    def __init__(self, data: bytes):
        self.data = data
        self.objects: dict[int, bytes] = {}
        self.streams: dict[int, tuple[bytes, bytes]] = {}
        self._index_objects()

    def _index_objects(self) -> None:
        data = self.data
        pos = 0
        while True:
            m = _OBJ_RE.search(data, pos)
            if not m:
                break
            obj_num = int(m.group(1))
            body_start = m.end()
            endobj_pos = data.find(b"endobj", body_start)
            if endobj_pos == -1:
                break
            chunk = data[body_start:endobj_pos]
            sm = _STREAM_KW.search(chunk)
            if sm:
                dict_bytes = chunk[: sm.start()]
                stream_start = body_start + sm.end()
                length = self._inline_length(dict_bytes)
                if length is not None and stream_start + length <= len(data):
                    stream_bytes = data[stream_start : stream_start + length]
                    next_endobj = data.find(b"endobj", stream_start + length)
                    pos = next_endobj + 6 if next_endobj != -1 else stream_start + length
                else:
                    endstream_pos = data.find(b"endstream", stream_start)
                    if endstream_pos == -1:
                        pos = endobj_pos + 6
                        continue
                    stream_bytes = data[stream_start:endstream_pos].rstrip(b"\r\n")
                    next_endobj = data.find(b"endobj", endstream_pos)
                    pos = next_endobj + 6 if next_endobj != -1 else endstream_pos + 9
                self.objects[obj_num] = dict_bytes
                self.streams[obj_num] = (dict_bytes, stream_bytes)
            else:
                self.objects[obj_num] = chunk
                pos = endobj_pos + 6
        self._unpack_objstms()

    @staticmethod
    def _inline_length(dict_bytes: bytes) -> int | None:
        m = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", dict_bytes)
        return int(m.group(1)) if m else None

    def get_stream(self, obj_num: int) -> bytes:
        if obj_num not in self.streams:
            return b""
        dict_bytes, raw = self.streams[obj_num]
        if b"/FlateDecode" in dict_bytes:
            try:
                return zlib.decompress(raw)
            except zlib.error:
                try:
                    return zlib.decompressobj().decompress(raw)
                except zlib.error:
                    return b""
        return raw

    def _unpack_objstms(self) -> None:
        for obj_num, (dict_bytes, _) in list(self.streams.items()):
            if not re.search(rb"/Type\s*/ObjStm\b", dict_bytes):
                continue
            n_m = re.search(rb"/N\s+(\d+)", dict_bytes)
            first_m = re.search(rb"/First\s+(\d+)", dict_bytes)
            if not n_m or not first_m:
                continue
            n = int(n_m.group(1))
            first = int(first_m.group(1))
            dec = self.get_stream(obj_num)
            if not dec:
                continue
            header_nums = [int(x) for x in dec[:first].split()]
            if len(header_nums) < 2 * n:
                continue
            pairs = [(header_nums[2 * i], header_nums[2 * i + 1]) for i in range(n)]
            for idx, (inner_num, offset) in enumerate(pairs):
                start = first + offset
                end = first + pairs[idx + 1][1] if idx + 1 < n else len(dec)
                self.objects.setdefault(inner_num, dec[start:end])

    def resolve_dict_entry(self, obj_bytes: bytes, key: bytes) -> bytes | None:
        m = re.search(re.escape(key) + rb"(?=[\s/<\[(\d])", obj_bytes)
        if not m:
            return None
        i = m.end()
        n = len(obj_bytes)
        while i < n and obj_bytes[i] in b" \t\r\n":
            i += 1
        if i >= n:
            return None
        c = obj_bytes[i : i + 1]
        if obj_bytes[i : i + 2] == b"<<":
            return self._balanced(obj_bytes, i, b"<<", b">>")
        if c == b"[":
            return self._balanced(obj_bytes, i, b"[", b"]")
        if c == b"(":
            return self._balanced_paren(obj_bytes, i)
        if c == b"<":
            end = obj_bytes.find(b">", i + 1)
            return obj_bytes[i : end + 1] if end != -1 else None
        if c == b"/":
            j = i + 1
            while j < n and obj_bytes[j] not in b" \t\r\n/<>[]()%":
                j += 1
            return obj_bytes[i:j]
        rm = re.match(rb"\d+\s+\d+\s+R\b", obj_bytes[i:])
        if rm:
            return rm.group(0)
        pm = re.match(rb"[^\s/<>\[\]()]+", obj_bytes[i:])
        return pm.group(0) if pm else None

    @staticmethod
    def _balanced(buf: bytes, start: int, opener: bytes, closer: bytes) -> bytes:
        depth = 0
        i = start
        n = len(buf)
        olen, clen = len(opener), len(closer)
        while i < n:
            if buf[i : i + olen] == opener:
                depth += 1
                i += olen
            elif buf[i : i + clen] == closer:
                depth -= 1
                i += clen
                if depth == 0:
                    return buf[start:i]
            elif buf[i : i + 1] == b"(":
                i += 1
                pdepth = 1
                while i < n and pdepth > 0:
                    if buf[i : i + 1] == b"\\":
                        i += 2
                    elif buf[i : i + 1] == b"(":
                        pdepth += 1
                        i += 1
                    elif buf[i : i + 1] == b")":
                        pdepth -= 1
                        i += 1
                    else:
                        i += 1
            else:
                i += 1
        return buf[start:]

    @staticmethod
    def _balanced_paren(buf: bytes, start: int) -> bytes:
        i = start + 1
        depth = 1
        n = len(buf)
        while i < n and depth > 0:
            if buf[i : i + 1] == b"\\":
                i += 2
            elif buf[i : i + 1] == b"(":
                depth += 1
                i += 1
            elif buf[i : i + 1] == b")":
                depth -= 1
                i += 1
            else:
                i += 1
        return buf[start:i]

    def deref(self, val: bytes | None) -> bytes:
        if not val:
            return b""
        m = re.fullmatch(rb"\s*(\d+)\s+\d+\s+R\s*", val)
        if m:
            return self.objects.get(int(m.group(1)), b"")
        return val

    def page_objects(self) -> list[tuple[int, bytes]]:
        root_pages: int | None = None
        for body in self.objects.values():
            if re.search(rb"/Type\s*/Catalog\b", body):
                pages_val = self.resolve_dict_entry(body, b"/Pages")
                if pages_val:
                    rm = _REF_RE.search(pages_val)
                    if rm:
                        root_pages = int(rm.group(1))
                        break
        if root_pages is None:
            for obj_num, body in self.objects.items():
                if re.search(rb"/Type\s*/Pages\b", body) and b"/Parent" not in body:
                    root_pages = obj_num
                    break
        if root_pages is None:
            return []

        result: list[tuple[int, bytes]] = []
        visited: set[int] = set()

        def walk(node_num: int, inherited_res: bytes) -> None:
            if node_num in visited:
                return
            visited.add(node_num)
            body = self.objects.get(node_num, b"")
            res_val = self.resolve_dict_entry(body, b"/Resources")
            res = self.deref(res_val) if res_val else inherited_res
            if re.search(rb"/Type\s*/Pages\b", body):
                kids_val = self.deref(self.resolve_dict_entry(body, b"/Kids"))
                for rm in _REF_RE.finditer(kids_val):
                    walk(int(rm.group(1)), res)
            elif re.search(rb"/Type\s*/Page\b", body):
                result.append((node_num, res))

        walk(root_pages, b"")
        return result


class _FontDecoder:
    def __init__(self, cmap: dict[int, str], code_len: int, encoding: str):
        self.cmap = cmap
        self.code_len = code_len
        self.encoding = encoding

    def decode(self, raw: bytes) -> str:
        if self.cmap:
            out: list[str] = []
            i = 0
            n = len(raw)
            step = self.code_len
            while i < n:
                if step == 2 and i + 2 <= n:
                    code = (raw[i] << 8) | raw[i + 1]
                    if code in self.cmap:
                        out.append(self.cmap[code])
                        i += 2
                        continue
                if raw[i] in self.cmap and step == 1:
                    out.append(self.cmap[raw[i]])
                    i += 1
                    continue
                if i + 2 <= n:
                    code2 = (raw[i] << 8) | raw[i + 1]
                    if code2 in self.cmap:
                        out.append(self.cmap[code2])
                        i += 2
                        continue
                if raw[i] in self.cmap:
                    out.append(self.cmap[raw[i]])
                    i += 1
                else:
                    i += step if i + step <= n else 1
            return "".join(out)
        if self.encoding == "Identity-H":
            try:
                return raw.decode("utf-16-be", errors="ignore")
            except UnicodeDecodeError:
                return ""
        return raw.decode("cp1252", errors="ignore")


def _hex_to_str(hex_bytes: bytes) -> str:
    raw = bytes.fromhex(hex_bytes.decode("ascii"))
    if len(raw) % 2 == 1:
        raw = b"\x00" + raw
    return raw.decode("utf-16-be", errors="ignore")


def _parse_cmap(cmap_bytes: bytes) -> tuple[dict[int, str], int]:
    cmap: dict[int, str] = {}
    code_len = 2
    cs = re.search(rb"begincodespacerange\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", cmap_bytes)
    if cs:
        code_len = max(1, len(cs.group(1)) // 2)

    for block in re.findall(rb"beginbfchar(.*?)endbfchar", cmap_bytes, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            code_len = max(1, len(src) // 2)
            cmap[int(src, 16)] = _hex_to_str(dst)

    for block in re.findall(rb"beginbfrange(.*?)endbfrange", cmap_bytes, re.S):
        for m in re.finditer(
            rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]+)>|\[([^\]]+)\])",
            block,
            re.S,
        ):
            start_hex, end_hex, scalar_dst, arr_dst = m.groups()
            code_len = max(1, len(start_hex) // 2)
            start, end = int(start_hex, 16), int(end_hex, 16)
            if scalar_dst:
                base = bytes.fromhex(scalar_dst.decode("ascii"))
                if len(base) % 2 == 1:
                    base = b"\x00" + base
                base_int = int.from_bytes(base, "big")
                width = len(base)
                for offset in range(end - start + 1):
                    val_bytes = (base_int + offset).to_bytes(width, "big", signed=False)
                    cmap[start + offset] = val_bytes.decode("utf-16-be", errors="ignore")
            elif arr_dst:
                items = re.findall(rb"<([0-9A-Fa-f]+)>", arr_dst)
                for offset, item in enumerate(items):
                    if start + offset <= end:
                        cmap[start + offset] = _hex_to_str(item)
    return cmap, code_len


def _build_fonts(doc: _PDFDoc, resources: bytes, cache: dict[int, _FontDecoder]) -> dict[str, _FontDecoder]:
    fonts: dict[str, _FontDecoder] = {}
    font_dict = doc.deref(doc.resolve_dict_entry(resources, b"/Font"))
    if not font_dict:
        return fonts
    for m in re.finditer(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R", font_dict):
        fname = m.group(1).decode("latin1")
        fobj_num = int(m.group(2))
        if fobj_num not in cache:
            fbody = doc.objects.get(fobj_num, b"")
            enc_val = doc.resolve_dict_entry(fbody, b"/Encoding") or b""
            encoding = enc_val.lstrip(b"/").decode("latin1") if enc_val.startswith(b"/") else "WinAnsiEncoding"
            tu_val = doc.resolve_dict_entry(fbody, b"/ToUnicode")
            cmap: dict[int, str] = {}
            code_len = 2 if encoding == "Identity-H" else 1
            if tu_val:
                rm = _REF_RE.search(tu_val)
                if rm:
                    cmap, code_len = _parse_cmap(doc.get_stream(int(rm.group(1))))
            cache[fobj_num] = _FontDecoder(cmap, code_len, encoding)
        fonts[fname] = cache[fobj_num]
    return fonts


def _unescape_pdf_str(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 92 and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in b"01234567":
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(n, i + 4) and raw[j] in b"01234567":
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            elif nxt == ord("n"):
                out.append(10)
                i += 2
            elif nxt == ord("r"):
                out.append(13)
                i += 2
            elif nxt == ord("t"):
                out.append(9)
                i += 2
            elif nxt == ord("b"):
                out.append(8)
                i += 2
            elif nxt == ord("f"):
                out.append(12)
                i += 2
            elif nxt in (10, 13):
                i += 2
                if nxt == 13 and i < n and raw[i] == 10:
                    i += 1
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def _tokenize_content(stream: bytes) -> list[tuple[str, object]]:
    tokens: list[tuple[str, object]] = []
    i = 0
    n = len(stream)
    while i < n:
        c = stream[i]
        if c in b" \t\r\n\x0c\x00":
            i += 1
        elif c == ord("%"):
            nl = stream.find(b"\n", i)
            i = nl + 1 if nl != -1 else n
        elif c == ord("("):
            j = i + 1
            depth = 1
            while j < n and depth > 0:
                if stream[j] == 92:
                    j += 2
                elif stream[j] == ord("("):
                    depth += 1
                    j += 1
                elif stream[j] == ord(")"):
                    depth -= 1
                    j += 1
                else:
                    j += 1
            tokens.append(("str", _unescape_pdf_str(stream[i + 1 : j - 1])))
            i = j
        elif c == ord("<"):
            if i + 1 < n and stream[i + 1] == ord("<"):
                tokens.append(("op", "<<"))
                i += 2
            else:
                end = stream.find(b">", i + 1)
                if end == -1:
                    break
                hx = re.sub(rb"\s+", b"", stream[i + 1 : end])
                if len(hx) % 2 == 1:
                    hx += b"0"
                try:
                    tokens.append(("str", bytes.fromhex(hx.decode("ascii"))))
                except ValueError:
                    tokens.append(("str", b""))
                i = end + 1
        elif c == ord(">") and i + 1 < n and stream[i + 1] == ord(">"):
            tokens.append(("op", ">>"))
            i += 2
        elif c == ord("["):
            tokens.append(("[", "["))
            i += 1
        elif c == ord("]"):
            tokens.append(("]", "]"))
            i += 1
        elif c == ord("/"):
            j = i + 1
            while j < n and stream[j] not in b" \t\r\n/<>[]()%":
                j += 1
            tokens.append(("name", stream[i + 1 : j].decode("latin1")))
            i = j
        else:
            j = i
            while j < n and stream[j] not in b" \t\r\n/<>[]()%":
                j += 1
            word = stream[i:j].decode("latin1")
            try:
                tokens.append(("num", float(word)))
            except ValueError:
                tokens.append(("op", word))
            i = j
    return tokens


Matrix = tuple[float, float, float, float, float, float]
_IDENT: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m1: Matrix, m2: Matrix) -> Matrix:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _extract_spans(
    doc: _PDFDoc,
    stream: bytes,
    resources: bytes,
    font_cache: dict[int, _FontDecoder],
    ctm: Matrix = _IDENT,
    depth: int = 0,
) -> list[tuple[float, float, int, str]]:
    """Return [(y, x, seq, text)] spans in page coordinates."""
    if depth > 4 or not stream:
        return []
    fonts = _build_fonts(doc, resources, font_cache)
    xobj_dict = doc.deref(doc.resolve_dict_entry(resources, b"/XObject"))
    tokens = _tokenize_content(stream)

    spans: list[tuple[float, float, int, str]] = []
    ctm_stack: list[Matrix] = []
    cur_ctm = ctm
    tm = _IDENT
    tlm = _IDENT
    tl = 0.0
    cur_font: _FontDecoder | None = None
    operands: list[tuple[str, object]] = []
    in_array = False
    array_items: list[tuple[str, object]] = []
    seq = 0

    def emit(text: str) -> None:
        nonlocal seq
        if not text:
            return
        full = _mul(tm, cur_ctm)
        x, y = full[4], full[5]
        spans.append((y, x, seq, text))
        seq += 1

    for kind, val in tokens:
        if kind == "[":
            in_array = True
            array_items = []
            continue
        if kind == "]":
            in_array = False
            operands.append(("arr", array_items))
            continue
        if in_array:
            array_items.append((kind, val))
            continue
        if kind != "op":
            operands.append((kind, val))
            continue

        op = str(val)
        if op == "q":
            ctm_stack.append(cur_ctm)
        elif op == "Q" and ctm_stack:
            cur_ctm = ctm_stack.pop()
        elif op == "cm" and len(operands) >= 6 and all(operands[i][0] == "num" for i in range(-6, 0)):
            m = tuple(float(operands[i][1]) for i in range(-6, 0))
            cur_ctm = _mul(m, cur_ctm)  # type: ignore[arg-type]
        elif op == "BT":
            tm = _IDENT
            tlm = _IDENT
        elif op == "Tf" and len(operands) >= 2 and operands[-2][0] == "name":
            cur_font = fonts.get(str(operands[-2][1]))
        elif op == "TL" and operands and operands[-1][0] == "num":
            tl = float(operands[-1][1])
        elif op in ("Td", "TD") and len(operands) >= 2 and operands[-1][0] == "num" and operands[-2][0] == "num":
            tx, ty = float(operands[-2][1]), float(operands[-1][1])
            if op == "TD":
                tl = -ty
            tlm = _mul((1.0, 0.0, 0.0, 1.0, tx, ty), tlm)
            tm = tlm
        elif op == "Tm" and len(operands) >= 6 and all(operands[i][0] == "num" for i in range(-6, 0)):
            m = tuple(float(operands[i][1]) for i in range(-6, 0))
            tlm = m  # type: ignore[assignment]
            tm = m  # type: ignore[assignment]
        elif op == "T*":
            tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
            tm = tlm
        elif op in ("Tj", "'", '"') and operands:
            if op in ("'", '"'):
                tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -tl), tlm)
                tm = tlm
            if operands[-1][0] == "str":
                raw = operands[-1][1]
                assert isinstance(raw, bytes)
                emit(cur_font.decode(raw) if cur_font else raw.decode("cp1252", errors="ignore"))
        elif op == "TJ" and operands and operands[-1][0] == "arr":
            arr = operands[-1][1]
            assert isinstance(arr, list)
            buf: list[str] = []
            for ak, av in arr:
                if ak == "str":
                    assert isinstance(av, bytes)
                    buf.append(cur_font.decode(av) if cur_font else av.decode("cp1252", errors="ignore"))
                elif ak == "num" and float(av) < -300 and buf and not buf[-1].endswith(" "):
                    buf.append(" ")
            emit("".join(buf))
        elif op == "Do" and operands and operands[-1][0] == "name" and xobj_dict:
            xname = str(operands[-1][1]).encode("latin1")
            m = re.search(b"/" + re.escape(xname) + rb"\s+(\d+)\s+\d+\s+R", xobj_dict)
            if m:
                xnum = int(m.group(1))
                xbody = doc.objects.get(xnum, b"")
                if re.search(rb"/Subtype\s*/Form\b", xbody):
                    xres_val = doc.resolve_dict_entry(xbody, b"/Resources")
                    xres = doc.deref(xres_val) if xres_val else resources
                    sub = _extract_spans(doc, doc.get_stream(xnum), xres, font_cache, cur_ctm, depth + 1)
                    for sy, sx, _, stext in sub:
                        spans.append((sy, sx, seq, stext))
                        seq += 1
        operands.clear()

    return spans


def _merge_column(spans: list[tuple[float, float, int, str]], y_tol: float = 3.0) -> list[str]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (-round(s[0], 1), s[1], s[2]))
    groups: list[tuple[float, list[tuple[float, int, str]]]] = []
    for y, x, seq, text in ordered:
        if groups and abs(groups[-1][0] - y) <= y_tol:
            groups[-1][1].append((x, seq, text))
        else:
            groups.append((y, [(x, seq, text)]))
    lines: list[str] = []
    for _, items in groups:
        items.sort(key=lambda it: (it[0], it[1]))
        parts: list[str] = []
        prev_x: float | None = None
        prev_len = 0
        for x, _, text in items:
            if prev_x is not None and parts:
                est_end = prev_x + prev_len * 4.5
                if x - est_end > 18.0 and not parts[-1].endswith(" ") and not text.startswith(" "):
                    parts.append(" ")
            parts.append(text)
            prev_x = x
            prev_len = len(text)
        line = re.sub(r"[ \t]{2,}", " ", "".join(parts)).strip()
        if line:
            lines.append(line)
    return lines


def _detect_split_columns(spans: list[tuple[float, float, int, str]]) -> tuple[float, float] | None:
    """Detect side-by-side actuals ('경영실적') and outlook ('전망') columns on a slide."""
    # Group spans on the same visual y row into horizontal clusters separated by > 40pt.
    ordered = sorted(spans, key=lambda s: (-round(s[0], 1), s[1], s[2]))
    rows: list[tuple[float, list[tuple[float, str]]]] = []
    for y, x, _, text in ordered:
        if rows and abs(rows[-1][0] - y) <= 5.0:
            rows[-1][1].append((x, text))
        else:
            rows.append((y, [(x, text)]))
    for y, items in rows:
        items.sort(key=lambda it: it[0])
        clusters: list[tuple[float, str]] = []
        last_x: float | None = None
        for x, text in items:
            if last_x is not None and x - last_x <= 60.0 and clusters:
                clusters[-1] = (clusters[-1][0], clusters[-1][1] + text)
            else:
                clusters.append((x, text))
            last_x = x
        left_x = next((cx for cx, ct in clusters if "".join(ct.split()) == "경영실적"), None)
        right_x = next((cx for cx, ct in clusters if "".join(ct.split()) == "전망"), None)
        if left_x is not None and right_x is not None and right_x - left_x > 150.0:
            return (y + 12.0, right_x - 15.0)
    return None


def _spans_to_lines(spans: list[tuple[float, float, int, str]], y_tol: float = 3.0) -> list[str]:
    if not spans:
        return []
    split = _detect_split_columns(spans)
    if split is None:
        return _merge_column(spans, y_tol=y_tol)
    header_y, split_x = split
    header = [s for s in spans if s[0] > header_y]
    left = [s for s in spans if s[0] <= header_y and s[1] < split_x]
    right = [s for s in spans if s[0] <= header_y and s[1] >= split_x]
    return _merge_column(header, y_tol=y_tol) + _merge_column(left, y_tol=y_tol) + _merge_column(right, y_tol=y_tol)


def extract_pdf_pages(pdf_path: Path) -> list[PageText]:
    """Extract 1-indexed page text from a PDF file."""
    doc = _PDFDoc(pdf_path.read_bytes())
    font_cache: dict[int, _FontDecoder] = {}
    pages: list[PageText] = []
    for idx, (page_num, resources) in enumerate(doc.page_objects(), start=1):
        body = doc.objects.get(page_num, b"")
        contents_val = doc.resolve_dict_entry(body, b"/Contents")
        stream_chunks: list[bytes] = []
        if contents_val:
            if re.fullmatch(rb"\s*\d+\s+\d+\s+R\s*", contents_val):
                ref_num = int(_REF_RE.search(contents_val).group(1))
                if ref_num in doc.streams:
                    stream_chunks.append(doc.get_stream(ref_num))
                else:
                    arr = doc.objects.get(ref_num, b"")
                    for rm in _REF_RE.finditer(arr):
                        stream_chunks.append(doc.get_stream(int(rm.group(1))))
            else:
                for rm in _REF_RE.finditer(contents_val):
                    stream_chunks.append(doc.get_stream(int(rm.group(1))))
        combined = b"\n".join(stream_chunks)
        spans = _extract_spans(doc, combined, resources, font_cache)
        lines = _spans_to_lines(spans)
        pages.append(PageText(page=idx, text="\n".join(lines)))
    return pages
