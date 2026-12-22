"""FinGraph-Agent Streamlit 화면.

구성 순서: 종목 선택 → 메타 배지 → 리포트 초안 → 실적표(TSV/CSV) → Verifier 결과 → 근거 패널 → 검수·복사.
FastAPI를 HTTP로만 호출하며, 서버가 꺼져 있으면 오류 안내를 보여준다.
"""

from collections.abc import MutableMapping
from typing import Any
from uuid import UUID

import streamlit as st

from fingraph.schemas import DraftRequest, DraftResponse, FeedbackRequest
from ui.api_client import (
    AnalystOption,
    ApiConnectionError,
    ApiResponseError,
    DraftEvidence,
    FinGraphApiClient,
)
from ui.formatting import (
    MAX_ANALYST_EDIT_LENGTH,
    MAX_REGENERATIONS,
    build_quarter_options,
    build_sentence_evidences,
    dart_viewer_url,
    extract_draft_metadata,
    extract_rcept_nos,
    format_chunk_card_html,
    format_kg_path_html,
    format_metadata_bar_html,
    format_sentence_evidence_html,
    format_source_badges_html,
    format_text_html,
    format_verifier_badge,
    resolve_review_copy_text,
    split_context_lines,
    split_report_sections,
    table_to_csv,
    table_to_tsv,
)
from ui.quotes import attempt_row_html, attempt_rows, unsaved_error_note, verifier_error_rows

ERROR_TYPES: tuple[str, ...] = ("수치오류", "출처누락", "인과비약", "기타")
_LIVE_RESULT_KEY = "live_draft_result"


def _scenario_label(draft: DraftResponse, index: int) -> str:
    if draft.verifier_report is None:
        return f"#{index + 1} · Verifier 해당 없음"
    status_ko = "통과" if draft.verifier_report.final_status == "pass" else "경고"
    return f"#{index + 1} · Verifier {status_ko}"


def _render_selection(
    analysts: tuple[AnalystOption, ...],
    all_drafts: tuple[DraftResponse, ...],
) -> tuple[str, str, int, int, DraftResponse | None]:
    st.subheader("1. 종목 선택")

    col_analyst, col_stock, col_quarter = st.columns(3)
    analyst_map = {a.analyst_id: a for a in analysts}
    analyst_ids = list(analyst_map.keys())
    available_analysts = {d.analyst_id for d in all_drafts}
    default_analyst_idx = next((i for i, aid in enumerate(analyst_ids) if aid in available_analysts), 0)

    with col_analyst:
        analyst_id = st.selectbox("애널리스트 설정", options=analyst_ids, index=default_analyst_idx)

    selected_analyst = analyst_map[analyst_id]
    available_codes = {d.stock_code for d in all_drafts if d.analyst_id == analyst_id}
    default_stock_idx = next(
        (i for i, code in enumerate(selected_analyst.coverage) if code in available_codes),
        0,
    )
    with col_stock:
        stock_code = st.selectbox("종목코드", options=list(selected_analyst.coverage), index=default_stock_idx)

    quarter_options = build_quarter_options(all_drafts, analyst_id, stock_code)
    with col_quarter:
        fy, q = st.selectbox(
            "분기",
            options=quarter_options,
            format_func=lambda item: f"{item[1]}Q{str(item[0])[-2:]}",
        )

    matched_drafts = [
        d for d in all_drafts if (d.analyst_id, d.stock_code, d.fy, d.q) == (analyst_id, stock_code, fy, q)
    ]

    selected_preset: DraftResponse | None = None
    if len(matched_drafts) > 1:
        idx = st.radio(
            "초안 시나리오 선택",
            options=list(range(len(matched_drafts))),
            format_func=lambda i: _scenario_label(matched_drafts[i], i),
            horizontal=True,
        )
        selected_preset = matched_drafts[idx]
    elif len(matched_drafts) == 1:
        selected_preset = matched_drafts[0]

    return analyst_id, stock_code, fy, q, selected_preset


def resolve_active_live_draft(
    state: MutableMapping[str, Any],
    selection_key: tuple[str, str, int, int, UUID | None],
) -> DraftResponse | None:
    """현재 선택(캐시 시나리오 draft_id 포함)과 일치하는 실시간 결과만 유지하고, 다르면 해제한다."""
    cached_live = state.get(_LIVE_RESULT_KEY)
    if cached_live is None:
        return None
    if cached_live[0] == selection_key:
        return cached_live[1]
    state.pop(_LIVE_RESULT_KEY, None)
    return None


def _render_live_controls(
    client: FinGraphApiClient,
    analyst_id: str,
    stock_code: str,
    fy: int,
    q: int,
    selected_preset: DraftResponse | None,
) -> DraftResponse | None:
    preset_id = selected_preset.draft_id if selected_preset is not None else None
    selection_key = (analyst_id, stock_code, fy, q, preset_id)
    col_code, col_btn = st.columns([3, 1])
    with col_code:
        access_code = st.text_input(
            "실시간 생성 접근 코드",
            type="password",
            placeholder="접근 코드를 입력하면 선택한 종목·분기로 실시간 초안을 생성합니다.",
        )
    with col_btn:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        clicked = st.button("실시간 생성", use_container_width=True)

    if clicked:
        if not access_code.strip():
            st.warning("실시간 생성을 실행하려면 접근 코드를 입력해 주세요.")
        else:
            req = DraftRequest(analyst_id=analyst_id, stock_code=stock_code, fy=fy, q=q, mode="live")
            with st.spinner(
                "실시간 초안을 생성하고 Verifier로 검증하는 중입니다... (로컬 모델은 수 분 걸릴 수 있습니다)"
            ):
                try:
                    live_draft = client.request_draft(req, access_code=access_code)
                except ApiConnectionError as e:
                    st.error(str(e))
                except ApiResponseError as e:
                    st.error(f"실시간 생성 실패 ({e.status_code}): {e.detail}")
                else:
                    st.session_state[_LIVE_RESULT_KEY] = (selection_key, live_draft)
                    st.success("실시간 초안 생성을 완료했습니다.")

    return resolve_active_live_draft(st.session_state, selection_key)


def _fetch_evidence(client: FinGraphApiClient, draft: DraftResponse) -> tuple[DraftEvidence, str | None]:
    try:
        return client.get_evidence(draft.draft_id), None
    except ApiConnectionError as e:
        return DraftEvidence(), str(e)
    except ApiResponseError as e:
        return DraftEvidence(), f"근거 정보를 불러오지 못했습니다 ({e.status_code}): {e.detail}"


def _render_metadata_bar(draft: DraftResponse, evidence: DraftEvidence) -> None:
    meta = extract_draft_metadata(draft, evidence.chunks, evidence.kg_paths)
    st.markdown(format_metadata_bar_html(meta), unsafe_allow_html=True)


def _render_draft_section(draft: DraftResponse) -> None:
    sections = split_report_sections(draft.output_md)

    st.subheader("2. 리포트 초안")
    if sections.title:
        st.markdown(f"#### {sections.title}")
    if sections.disclaimer:
        st.caption(sections.disclaimer)
    st.caption(
        f"기준일(as_of): {draft.as_of.isoformat()} · 파이프라인: {draft.pipeline} · "
        f"모델: {draft.model_id} · 프롬프트: {draft.prompt_version}"
    )

    st.markdown("**핵심 요약**")
    signal_html = format_text_html(draft.output.signal)
    key_html = format_text_html(draft.output.key)
    key_sources_html = format_source_badges_html(draft.output.key_source_ids)
    step_html = format_text_html(draft.output.step)

    st.markdown(f"- **Signal:** {signal_html}", unsafe_allow_html=True)
    st.markdown(f"- **Key:** {key_html}{key_sources_html}", unsafe_allow_html=True)
    st.markdown(f"- **Step:** {step_html}", unsafe_allow_html=True)

    st.markdown("**밸류체인 영향 및 주요 맥락**")
    prose_lines, table_rows = split_context_lines(draft.output.context)
    for line in prose_lines:
        line_html = format_text_html(line.text)
        badges_html = format_source_badges_html(line.source_ids)
        st.markdown(f"- {line_html}{badges_html}", unsafe_allow_html=True)
    if table_rows:
        # 공시 표의 행을 그대로 옮긴 줄은 읽기 어려워 본문에서 빼되, 숨긴 줄이 있다는 사실은 남긴다.
        st.caption(f"공시 표의 행을 그대로 옮긴 맥락 {len(table_rows)}줄은 아래 '공시 원문 인용'에 접어 두었습니다.")
        with st.expander(f"공시 원문 인용 ({len(table_rows)}줄)"):
            for line in table_rows:
                badges_html = format_source_badges_html(line.source_ids)
                st.markdown(f"- {format_text_html(line.text)}{badges_html}", unsafe_allow_html=True)

    if sections.sources_line:
        st.markdown(format_text_html(sections.sources_line), unsafe_allow_html=True)


def _render_financial_table(draft: DraftResponse) -> None:
    sections = split_report_sections(draft.output_md)
    st.subheader("3. 실적표")
    if not sections.table_md:
        st.info("실적표 데이터가 없습니다.")
        return

    st.markdown(sections.table_md)

    rcept_nos = extract_rcept_nos(sections.table_md)
    if rcept_nos:
        links = " · ".join(
            f"[DART 원문 ({rcept})]({url})" for rcept in rcept_nos if (url := dart_viewer_url(rcept)) is not None
        )
        if links:
            st.markdown(f"공시 원문 바로가기: {links}")

    tsv_text = table_to_tsv(sections.table_md)
    csv_text = table_to_csv(sections.table_md)
    col_tsv, col_csv = st.columns(2)
    with col_tsv:
        with st.expander("엑셀 복사 (TSV)"):
            st.caption("우측 상단 복사 아이콘을 눌러 Excel에 바로 붙여넣기(Ctrl+V)할 수 있습니다.")
            st.code(tsv_text, language=None)
    with col_csv:
        st.download_button(
            "실적표 CSV 다운로드",
            data=csv_text.encode("utf-8"),
            file_name=f"{draft.stock_code}_{draft.q}Q{draft.fy % 100:02d}_table.csv",
            mime="text/csv",
            use_container_width=True,
        )


def _render_verifier_section(draft: DraftResponse) -> None:
    badge = format_verifier_badge(draft.verifier_report)
    st.subheader("4. Verifier 결과")
    st.markdown(badge.badge_html, unsafe_allow_html=True)

    col_status, col_regen, col_attempts, col_counts = st.columns(4)
    col_status.metric("검증 상태", badge.label)
    col_regen.metric("재생성 횟수", f"{badge.regenerations}회 / 최대 {MAX_REGENERATIONS}회")
    col_attempts.metric("총 시도", f"{badge.attempts}회")
    col_counts.metric("탐지 / 보정", f"{badge.detected}건 / {badge.corrected}건")
    st.caption(badge.summary)

    if badge.status == "warning":
        if badge.reasons:
            reason_lines = "\n".join(f"- {reason}" for reason in badge.reasons)
            st.warning(f"검증 경고 사유:\n{reason_lines}")
        else:
            st.warning("검증 경고가 발생했습니다.")

    _render_saved_errors(draft)


def _render_saved_errors(draft: DraftResponse) -> None:
    """시도별 기록이 있으면 "처음 쓴 문장 → 잡은 이유 → 최종 문장"으로, 없으면(이전 초안) 마지막 시도 오류만 보인다."""
    rows = attempt_rows(draft.verifier_report, draft.output)
    if rows:
        st.markdown("**시도별 검증 기록** (처음 쓴 문장 → 잡은 이유 → 최종 문장)")
        st.caption(
            "'근거를 찾지 못해 제외'는 그 항목에서 빠졌다는 뜻입니다. 같은 문장이 다른 항목에 남았으면 ③에 위치를, "
            "없으면 '최종 초안에 없음'을 적습니다. 최종 초안 내용은 위 리포트 초안을 보세요."
        )
        for row in rows:
            st.markdown(attempt_row_html(row), unsafe_allow_html=True)
        return
    rows = verifier_error_rows(draft.verifier_report, draft.output)
    if rows:
        st.markdown("**저장된 검증 오류 (마지막 시도)**")
        st.table([{"유형": r.rule, "위치": r.location, "해당 문장": r.sentence, "내용": r.detail} for r in rows])
    note = unsaved_error_note(draft.verifier_report)
    if note:
        st.caption(note)


def _render_evidence_panel(draft: DraftResponse, evidence: DraftEvidence, evidence_error: str | None) -> None:
    st.subheader("5. 근거 패널")
    if evidence_error:
        st.info(evidence_error)

    sentence_items = build_sentence_evidences(draft, evidence.chunks, evidence.kg_paths, evidence.quotes)
    tab_sentences, tab_chunks, tab_kg = st.tabs(
        [
            f"문장별 근거 ({len(sentence_items)})",
            f"검색 청크 ({len(evidence.chunks)})",
            f"KG 2-hop 경로 ({len(evidence.kg_paths)})",
        ]
    )

    with tab_sentences:
        st.caption(
            "배지에 마우스를 올리면 기준 설명이 표시됩니다. "
            "'출처 있음'은 출처 ID 확인을 뜻하며 문장 내용의 정확성을 보장하지 않습니다."
        )
        for item in sentence_items:
            st.markdown(format_sentence_evidence_html(item), unsafe_allow_html=True)

    with tab_chunks:
        if not evidence.chunks:
            st.info("연결된 근거 청크(RetrievedChunk)가 없습니다.")
        else:
            for chunk in evidence.chunks:
                st.markdown(format_chunk_card_html(chunk), unsafe_allow_html=True)

    with tab_kg:
        if not evidence.kg_paths:
            st.info("연결된 KG 2-hop 경로(KGPath)가 없습니다.")
        else:
            for path in evidence.kg_paths:
                st.markdown(format_kg_path_html(path), unsafe_allow_html=True)


def _render_feedback_form(client: FinGraphApiClient, draft: DraftResponse) -> None:
    st.subheader("6. 검수 · 수정본 복사 및 피드백")
    col_approve, col_err = st.columns(2)
    with col_approve:
        is_approved = st.checkbox("초안 승인", value=True, key=f"approve_{draft.draft_id}")
    with col_err:
        selected_error = st.selectbox(
            "오류 유형 (선택)",
            options=["없음", *ERROR_TYPES],
            key=f"error_type_{draft.draft_id}",
        )

    analyst_edit = st.text_area(
        "검수 수정본 / 애널리스트 수정 메모 (선택)",
        placeholder="수정본 코멘트를 입력하면 아래 복사 영역에 수정본이 반영됩니다. 비워 두면 생성 원문을 복사합니다.",
        max_chars=MAX_ANALYST_EDIT_LENGTH,
        key=f"analyst_edit_{draft.draft_id}",
    )

    copy_text, is_edited = resolve_review_copy_text(draft.output_md, analyst_edit)
    copy_status = (
        "복사 대상: 검수자 수정본"
        if is_edited
        else "복사 대상: 생성 원문 (위 입력칸에 수정본을 입력하면 수정본을 복사합니다)"
    )
    st.caption(copy_status)

    col_copy_box, col_save = st.columns([3, 1])
    with col_copy_box:
        with st.expander("검수 수정본 코멘트 복사"):
            st.code(copy_text, language="markdown")
    with col_save:
        submitted = st.button("피드백 저장", key=f"save_fb_{draft.draft_id}", use_container_width=True)

    if submitted:
        req = FeedbackRequest(
            draft_id=draft.draft_id,
            is_approved=is_approved,
            error_type=None if selected_error == "없음" else selected_error,
            analyst_edit=analyst_edit.strip() or None,
        )
        try:
            saved = client.submit_feedback(req)
        except ApiConnectionError as e:
            st.error(str(e))
        except ApiResponseError as e:
            st.error(f"피드백 저장 실패: {e.detail}")
        else:
            st.success(
                f"피드백이 저장되었습니다 (ID: {saved['id']}, "
                f"모델: {saved['model_id']}, 프롬프트: {saved['prompt_version']})."
            )


def main() -> None:
    st.set_page_config(page_title="FinGraph-Agent 실적 코멘트", layout="wide")
    st.title("FinGraph-Agent 실적 코멘트 초안")

    client = FinGraphApiClient()

    try:
        analysts = client.list_analysts()
        all_drafts = client.list_drafts()
    except ApiConnectionError as e:
        st.error(f"{e}\n\n백엔드 FastAPI 서버를 먼저 실행한 뒤 화면을 새로고침해 주세요.")
        st.stop()
    except ApiResponseError as e:
        st.error(f"API 응답 오류 ({e.status_code}): {e.detail}")
        st.stop()

    if not analysts:
        st.warning("등록된 애널리스트 설정이 없습니다.")
        st.stop()

    analyst_id, stock_code, fy, q, selected_preset = _render_selection(analysts, all_drafts)
    live_draft = _render_live_controls(client, analyst_id, stock_code, fy, q, selected_preset)
    st.divider()

    draft: DraftResponse | None = live_draft
    if draft is None:
        try:
            if selected_preset is not None:
                draft = client.get_draft(selected_preset.draft_id)
            else:
                draft = client.request_draft(
                    DraftRequest(analyst_id=analyst_id, stock_code=stock_code, fy=fy, q=q, mode="cached")
                )
        except ApiConnectionError as e:
            st.error(str(e))
            st.stop()
        except ApiResponseError as e:
            if e.status_code == 404:
                st.info(e.detail)
            else:
                st.error(f"초안 조회 오류 ({e.status_code}): {e.detail}")
            st.stop()

    evidence, evidence_error = _fetch_evidence(client, draft)
    _render_metadata_bar(draft, evidence)
    _render_draft_section(draft)
    st.divider()
    _render_financial_table(draft)
    st.divider()
    _render_verifier_section(draft)
    st.divider()
    _render_evidence_panel(draft, evidence, evidence_error)
    _render_feedback_form(client, draft)


if __name__ == "__main__":
    main()
