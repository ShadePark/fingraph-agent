---
name: handoff
description: Compact the current conversation into a handoff document for another agent to pick up.
argument-hint: "What will the next session be used for?"
disable-model-invocation: true
---

> **FinGraph 프로젝트 메모**
> - 문서에 현재 Phase 번호, 마지막 커밋, 실행한 테스트 결과(건수), 남은 할 일, 막힌 점을 적는다. SPEC.md와 docs/troubleshooting.md는 내용을 옮기지 말고 경로로만 가리킨다.
> - 다음 세션(Claude Code, Codex CLI 등)이 가장 먼저 SPEC.md와 CLAUDE.md를 읽게 하라고 적는다.
> - .env 값, API 키, Neo4j 비밀번호는 절대 넣지 않는다.


Write a handoff document summarising the current conversation so a fresh agent can continue the work. Save to the temporary directory of the user's OS (`$TMPDIR`, else `/tmp`; `%TEMP%` on Windows) - not the current workspace.

Start the document with the date and time you wrote it, and tell the next agent that every claim was true then but may have moved on: check any state (branches, PRs, issues) before acting on it.

Include a "suggested skills" section in the document, naming which skills the next agent should call the Skill tool for.

Do not duplicate content already captured in other artifacts (specs, plans, ADRs, issues, commits, diffs). Reference them by path or URL instead.

Redact any sensitive information, such as API keys, passwords, or personally identifiable information.

If the user passed arguments, treat them as a description of what the next session will focus on and tailor the doc accordingly.
