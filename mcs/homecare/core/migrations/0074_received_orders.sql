-- 受け取った文書のうち、指示書だけが持つ項目（#1182）。交付日・有効期間・版・打ち消しは受領の行（received_documents）が持ち、
-- ここへは写さない。指示書はこの3つの日付がそろった受領だけに付き、打ち消しの行には付かない。
-- 職種ごとの項目は、各モジュールが receipt_id を参照する自分の表に持つ。
CREATE TABLE received_orders (
  receipt_id INTEGER PRIMARY KEY REFERENCES received_documents(receipt_id),
  physician_name TEXT NOT NULL CHECK (length(physician_name) BETWEEN 1 AND 60)
);
CREATE TRIGGER received_orders_dated_receipt BEFORE INSERT ON received_orders
WHEN NOT EXISTS (
  SELECT 1 FROM received_documents held WHERE held.receipt_id = NEW.receipt_id AND held.reverses IS NULL
    AND held.issued_on IS NOT NULL AND held.valid_from IS NOT NULL AND held.valid_until IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'order_without_period'); END;
CREATE TRIGGER received_orders_append_only_update BEFORE UPDATE ON received_orders
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER received_orders_append_only_delete BEFORE DELETE ON received_orders
BEGIN SELECT RAISE(ABORT, 'append_only'); END;
