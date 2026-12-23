-- draft_v3.2 IR 청크의 사업부·섹션 제목(선택 열). schema.sql과 같은 내용을 복사본 fingraph_v3_2에 적용한다.
-- 001_ir_chunks.sql 다음에 적용한다. 운영 DB·fingraph_v3·fingraph_v3_1에는 적용하지 않는다(조회 코드는 열이 없어도 동작).
BEGIN;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS ir_section TEXT;
COMMIT;
