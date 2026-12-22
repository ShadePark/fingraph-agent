-- draft_v3 IR 청크용 선택 열. schema.sql과 같은 내용을 이미 있는 DB(복사본 fingraph_v3)에 적용한다.
-- 운영 DB에는 적용하지 않는다. 기존 행은 모두 NULL이라 제약을 만족한다.
BEGIN;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_source_type_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_source_type_check
  CHECK (source_type IN ('dart', 'concall', 'memo', 'ir'));
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS ir_quarter TEXT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS ir_page INT;
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS ir_label TEXT CHECK (ir_label IN ('원인', '전망'));
ALTER TABLE chunks ADD COLUMN IF NOT EXISTS ir_doc_type TEXT;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS chunks_ir_meta_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_ir_meta_check CHECK (
  (source_type = 'ir') = (ir_quarter IS NOT NULL AND ir_page IS NOT NULL AND ir_label IS NOT NULL)
);
COMMIT;
