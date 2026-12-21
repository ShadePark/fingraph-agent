"""FinGraph-Agent Streamlit 화면.

구성 순서: 종목 선택 → 리포트 초안 → 실적표 → Verifier 결과.
FastAPI를 HTTP로만 호출하며, 서버가 꺼져 있으면 오류 안내를 보여준다.
"""

import streamlit as st

from fingraph.schemas import DraftRequest, DraftResponse, FeedbackRequest
from ui.api_client import (
    AnalystOption,
    ApiConnectionError,
    ApiResponseError,
    FinGraphApiClient,
    resolve_api_base_url,
)
from ui.formatting import (
    format_source_badges_html,
    format_text_html,
    format_verifier_badge,
    split_report_sections,
)

DEFAULT_QUARTER_OPTIONS: tuple[tuple[int, int], ...] = ((2026, 3), (2026, 2), (2026, 1), (2025, 4))
ERROR_TYPES: tuple[str, ...] = ("수치오류", "출처누락", "인과비약", "기타")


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

    matched_quarters = sorted(
        {(d.fy, d.q) for d in all_drafts if d.analyst_id == analyst_id and d.stock_code == stock_code},
        reverse=True,
    )
    quarter_options = list(dict.fromkeys([*matched_quarters, *DEFAULT_QUARTER_OPTIONS]))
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
    for line in draft.output.context:
        line_html = format_text_html(line.text)
        badges_html = format_source_badges_html(line.source_ids)
        st.markdown(f"- {line_html}{badges_html}", unsafe_allow_html=True)

    if sections.sources_line:
        st.markdown(format_text_html(sections.sources_line), unsafe_allow_html=True)


def _render_financial_table(draft: DraftResponse) -> None:
    sections = split_report_sections(draft.output_md)
    st.subheader("3. 실적표")
    if sections.table_md:
        st.markdown(sections.table_md)
    else:
        st.info("실적표 데이터가 없습니다.")


def _render_verifier_section(draft: DraftResponse) -> None:
    badge = format_verifier_badge(draft.verifier_report)
    st.subheader("4. Verifier 결과")
    st.markdown(badge.badge_html, unsafe_allow_html=True)
    st.caption(badge.summary)

    if badge.status == "warning":
        if badge.reasons:
            reason_lines = "\n".join(f"- {reason}" for reason in badge.reasons)
            st.warning(f"검증 경고 사유:\n{reason_lines}")
        else:
            st.warning("검증 경고가 발생했습니다.")


def _render_feedback_form(client: FinGraphApiClient, draft: DraftResponse) -> None:
    with st.expander("검수 및 피드백 기록"):
        with st.form(key=f"feedback_form_{draft.draft_id}"):
            is_approved = st.checkbox("초안 승인", value=True)
            selected_error = st.selectbox("오류 유형 (선택)", options=["없음", *ERROR_TYPES])
            analyst_edit = st.text_area("애널리스트 수정 메모 (선택)", placeholder="수정 의견을 입력하세요.")
            submitted = st.form_submit_button("피드백 저장")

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

    api_url = resolve_api_base_url()
    client = FinGraphApiClient(base_url=api_url)

    try:
        analysts = client.list_analysts()
        all_drafts = client.list_drafts()
    except ApiConnectionError as e:
        st.error(
            f"{e}\n\n"
            f"- 현재 API 주소(`API_BASE_URL`): `{api_url}`\n"
            "- 실행 예시: `.venv\\Scripts\\python -m uvicorn api.main:app --reload`"
        )
        st.stop()
    except ApiResponseError as e:
        st.error(f"API 응답 오류 ({e.status_code}): {e.detail}")
        st.stop()

    if not analysts:
        st.warning("등록된 애널리스트 설정이 없습니다.")
        st.stop()

    analyst_id, stock_code, fy, q, selected_preset = _render_selection(analysts, all_drafts)
    st.divider()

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

    _render_draft_section(draft)
    st.divider()
    _render_financial_table(draft)
    st.divider()
    _render_verifier_section(draft)
    _render_feedback_form(client, draft)


if __name__ == "__main__":
    main()
