-- 訪問の延期や変更に連動させない。既存の記録から予定日は推定しない。
ALTER TABLE pharmacy_intervention_outcomes ADD COLUMN review_on TEXT NOT NULL DEFAULT ''
    CHECK (review_on='' OR review_on GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]');
