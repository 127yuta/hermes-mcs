-- 下書きが結びつきの世代を持つ（#726 の送信直前の再検査。解除や再参加で古い下書きを送出しない）
ALTER TABLE notice_drafts ADD COLUMN link_generation INTEGER;
ALTER TABLE reply_drafts ADD COLUMN link_generation INTEGER;
