"""職種横断の文書レンダラ（documents A04, #1102）の回帰固定。完全合成。

core へ移した共有レンダラの振る舞い: HTMLエスケープ・欠損表示・下書き透かし・改行・長文・
薬局側の互換経路。確定版の表示値を現在設定で再計算しない契約は呼出側（凍結写し）が担う。"""
import homecare_document_render as render
import pharmacy_document


def sample(**kwargs):
    values = {"title": "合成の書面", "fields": [("項目", "値")], "draft": False}
    values.update(kwargs)
    return render.document(values.pop("title"), values.pop("fields"), **values)


# ---- エスケープ（悪意あるHTML） ----

def test_html_in_title_labels_and_values_is_escaped():
    out = sample(title='<script>alert("x")</script>',
                 fields=[('<img src=x onerror=alert(1)>', '<b>太字</b>のつもり')])
    assert "<script>" not in out["html"]
    assert "&lt;script&gt;" in out["html"]
    assert "<img" not in out["html"]
    assert "&lt;img" in out["html"]
    assert "&lt;b&gt;" in out["html"]
    assert out["html"].count("<") == out["html"].count(">")


def test_quotes_and_ampersands_are_escaped():
    out = sample(fields=[("引用", 'A&B "とも" \'ある\'')])
    assert "A&amp;B" in out["html"]
    assert "&quot;" in out["html"] or '"' in out["html"]


# ---- 欠損表示 ----

def test_missing_values_show_the_default_missing_label():
    out = sample(fields=[("空欄", ""), ("無し", None)])
    assert out["html"].count("未登録") == 2
    assert out["fields"] == [("空欄", "未登録"), ("無し", "未登録")]


def test_missing_label_can_be_customized():
    out = sample(fields=[("空欄", "")], missing="—")
    assert "—" in out["html"] and "未登録" not in out["html"]


def test_only_whitespace_is_missing_but_indentation_and_lines_are_preserved():
    text = "　合成の記録\n  続き\n"
    for missing in ("未登録", "—"):
        out = sample(fields=[("空欄", "　 \t\n" * 100), ("経過", text)], missing=missing)
        assert out["fields"] == [("空欄", missing), ("経過", text)]
        assert f"<td>{missing}</td>" in out["html"] and f"<td>{text}</td>" in out["html"]


def test_zero_counts_and_rates_are_distinct_from_missing_in_both_outputs():
    for draft in (False, True):
        out = sample(fields=[("回数", 0), ("割合", 0.0), ("空欄", ""), ("未入力", None)], draft=draft, missing="—")
        assert out["fields"] == [("回数", "0"), ("割合", "0.0"), ("空欄", "—"), ("未入力", "—")]
        assert "<td>0</td>" in out["html"] and "<td>0.0</td>" in out["html"]
        assert out["html"].count("<td>—</td>") == 2


def test_present_values_are_not_missing():
    out = sample(fields=[("項目", "値あり")])
    assert "値あり" in out["html"]
    assert "未登録" not in out["html"]


# ---- 下書きの透かしと状態 ----

def test_draft_carries_the_watermark_and_status():
    out = sample(draft=True)
    assert out["watermark"] == "下書き"
    assert '<div class="watermark">下書き</div>' in out["html"]
    assert "（下書き）" in out["html"]
    assert out["html"].count("下書き") >= 3  # 透かし・タイトル・ヘッダ


def test_confirmed_has_no_watermark_and_shows_confirmed_status():
    out = sample(draft=False)
    assert out["watermark"] == ""
    # 透かしの div は出ない（CSS のクラス定義は常に残る）
    assert '<div class="watermark">' not in out["html"]
    assert "（確定済み）" in out["html"]


# ---- 改行と長文 ----

def test_newlines_in_values_are_kept_literal_for_pre_wrap_rendering():
    out = sample(fields=[("経過", "1行目\n2行目\n3行目")])
    assert "1行目\n2行目\n3行目" in out["html"]
    assert "white-space:pre-wrap" in out["html"]


def test_long_text_passes_through_untruncated():
    long_text = "あ" * 5000
    out = sample(fields=[("長文", long_text)])
    assert long_text in out["html"]


def test_print_layout_reserves_value_column_and_allows_long_rows_to_span_pages():
    text = "\n".join(f"合成の記録 {i}" for i in range(108))
    for draft in (False, True):
        out = sample(fields=[("経過", text), ("末尾", "合成の注記")], draft=draft)
        page = out["html"]
        # A fixed-layout table takes widths from its first row, which spans both columns.
        assert "<colgroup><col><col></colgroup><thead>" in page
        assert "col:first-child{width:30%}" in page
        assert "break-inside:avoid" not in page
        assert f'<th colspan="2">{("下書き" if draft else "確定済み")}</th>' in page
        assert f"<td>{text}</td>" in page and "<td>合成の注記</td>" in page


def test_non_string_values_are_rendered_as_text():
    out = sample(fields=[("回数", 3), ("割合", 0.5)])
    assert ">3</td>" in out["html"]
    assert ">0.5</td>" in out["html"]


# ---- 文書の構造 ----

def test_the_html_is_standalone_and_japanese():
    out = sample()
    assert out["html"].startswith("<!DOCTYPE html>")
    assert 'lang="ja"' in out["html"]
    assert "@media print" in out["html"]


def test_the_return_shape_is_stable():
    out = sample()
    assert set(out) == {"title", "fields", "watermark", "html"}
    assert out["title"] == "合成の書面"


# ---- 互換経路 ----

def test_the_pharmacy_compat_path_is_the_same_function():
    assert pharmacy_document.document is render.document


def test_the_compat_path_renders_identically():
    fields = [("項目", "値"), ("空欄", "")]
    assert pharmacy_document.document("題", fields, draft=True)["html"] == render.document("題", fields, draft=True)["html"]
