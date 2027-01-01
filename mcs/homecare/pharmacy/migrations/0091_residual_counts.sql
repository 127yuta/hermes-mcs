-- 空欄のままの旧記録には、登録時刻を現物の計数時刻・取り分けた時刻として補わない。
ALTER TABLE pharmacy_residual_items ADD COLUMN counted_at TEXT
  CHECK(counted_at IS NULL OR length(counted_at)=16);
ALTER TABLE pharmacy_residual_items ADD COLUMN stock_ref TEXT NOT NULL DEFAULT ''
  CHECK(length(stock_ref)<=80 AND stock_ref=trim(stock_ref));
ALTER TABLE pharmacy_residual_uses ADD COLUMN used_at TEXT
  CHECK(used_at IS NULL OR length(used_at)=16);

-- 別の現物と明示されたものだけを同一訪問・同一薬で区別する。旧記録同士の制約はそのまま。
DROP INDEX pharmacy_residual_items_drug;
CREATE UNIQUE INDEX pharmacy_residual_items_drug ON pharmacy_residual_items(visit_id,code_system,
  CASE WHEN drug_code='' THEN drug_name ELSE drug_code END,stock_ref) WHERE removed=0 AND visit_id IS NOT NULL;
