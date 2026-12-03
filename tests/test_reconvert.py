# -*- coding: utf-8 -*-
"""就地重转换（--reconvert）的单元测试。

被测对象：
  * :func:`~laws_database.sources.flk_docx_converter.parse_md_header`
    —— 从现有 md 头部回读 law_info（与转换器写头部对称）；
  * :func:`~laws_database.sources.flk_laws_batch.find_source_docx`
    —— 按（标题基名 + 公布日期 + 唯一标识前 10 位）回溯源 docx；
  * :meth:`~laws_database.sources.flk_laws_batch.FLKBatchOps.reconvert_markdown_files`
    —— 就地重转换主流程（临时文件 + 头部比对 + 原子替换 + dry-run）。

安全设计：重转换只允许「头部逐字节不变」的替换；头部一旦变化立即回滚，
保证文件名与元数据永不被意外改写。
"""

import os

import pytest
from docx import Document

from laws_database.sources.flk_docx_converter import parse_md_header
from laws_database.sources.flk_laws import FLKDownloader
from laws_database.sources.flk_laws_batch import find_source_docx

LAW_INFO = {
    "title": "中华人民共和国测试法",
    "gbrq": "2024-01-01",
    "sxrq": "2024-02-01",
    "zdjgName": "全国人民代表大会",
    "flxz": "法律",
    "sxx": 3,
    "bbbs": "abcdef1234ffffffffffff",
}


def _make_docx(path, paragraphs):
    """构造一个每段一行的最小 docx 文件。"""
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def _make_md(path, title="中华人民共和国测试法", body="正文从第六条开始，缺开头条文。"):
    """写一份模拟旧产出的 md（头部与转换器格式一致）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"# {title}\n"
        "## 元数据\n"
        f"- **公布日期**: {LAW_INFO['gbrq']}\n"
        f"- **生效日期**: {LAW_INFO['sxrq']}\n"
        f"- **制定机关**: {LAW_INFO['zdjgName']}\n"
        f"- **法律类型**: {LAW_INFO['flxz']}\n"
        "- **时效性**: 有效\n"
        f"- **唯一标识**: {LAW_INFO['bbbs']}\n"
        "\n---\n"
        f"## 正文\n\n{body}\n\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def downloader(tmp_path):
    """指向 tmp_path 的 FLKDownloader（不联网，仅用其批处理方法）。"""
    return FLKDownloader(
        data_dir=tmp_path / "data",
        state_file=tmp_path / "state.json",
        versions_db_file=tmp_path / "versions.db",
        organized_dir=None,
    )


class TestParseMdHeader:
    """parse_md_header 头部回读测试。"""

    def test_roundtrip_with_converter_output(self, tmp_path):
        """用真实转换器输出回读，字段应与传入 law_info 一致。"""
        from laws_database.sources.flk_docx_converter import convert_docx_to_markdown

        docx = _make_docx(tmp_path / "src.docx", ["第一条　测试条文，长度超过二十个字以便正常输出。"])
        md = tmp_path / "out.md"
        assert convert_docx_to_markdown(docx, md, dict(LAW_INFO), _Quiet())
        info = parse_md_header(md.read_text(encoding="utf-8"))
        assert info["title"] == LAW_INFO["title"]
        assert info["gbrq"] == LAW_INFO["gbrq"]
        assert info["sxrq"] == LAW_INFO["sxrq"]
        assert info["zdjgName"] == LAW_INFO["zdjgName"]
        assert info["flxz"] == LAW_INFO["flxz"]
        assert info["bbbs"] == LAW_INFO["bbbs"]
        assert info["sxx"] == 3  # 「有效」映射回数字

    def test_missing_field_returns_none(self):
        """缺任一字段（如被截断的头部）应返回 None。"""
        assert parse_md_header("# 标题\n## 元数据\n- **公布日期**: 2024\n") is None

    def test_unknown_gbrq_kept_as_is(self):
        """公布日期为「未知」时原样回读（匹配 docx 时的空 gbrq 形态）。"""
        text = (
            "# 标题\n## 元数据\n"
            "- **公布日期**: 未知\n- **生效日期**: 未知\n- **制定机关**: 未知\n"
            "- **法律类型**: 法律\n- **时效性**: 已废止\n- **唯一标识**: abcdef1234ffff\n"
            "\n---\n## 正文\n\n略\n\n"
        )
        info = parse_md_header(text)
        assert info["gbrq"] == "未知"
        assert info["sxx"] == 1  # 「已废止」→ 1


class _Quiet:
    """极简 logger。"""

    def log(self, message, *args, **kwargs):
        pass


class TestFindSourceDocx:
    """find_source_docx 源 docx 匹配测试。"""

    def _plant_docx(self, root, rel):
        """在 root 下放置（可能为空的）docx 文件。"""
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"PK")  # 匹配阶段只看文件名，不打开内容
        return p

    def test_unique_match(self, tmp_path):
        """bbbs 前 10 位 + 公布日期 + 标题基名共同命中唯一 docx。"""
        self._plant_docx(tmp_path, "法律/法律/中华人民共和国测试法_20240101_abcdef1234.docx")
        hits = find_source_docx("中华人民共和国测试法", "2024-01-01", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 1
        assert hits[0].name == "中华人民共和国测试法_20240101_abcdef1234.docx"

    def test_md_year_suffix_matches_base_name(self, tmp_path):
        """md 标题带年份后缀（多版本法律）时应按基名匹配。"""
        self._plant_docx(tmp_path, "法律/法律/中华人民共和国测试法_20190101_abcdef1234.docx")
        hits = find_source_docx("中华人民共和国测试法（2021）", "2021-03-11", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 0  # gbrq 不同：2019 的 docx 不匹配 2021 的 md

        self._plant_docx(tmp_path, "法律/法律/中华人民共和国测试法_20210311_abcdef1234.docx")
        hits = find_source_docx("中华人民共和国测试法（2021）", "2021-03-11", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 1

    def test_empty_gbrq_uses_double_underscore_name(self, tmp_path):
        """公布日期为「未知」时，docx 文件名的 gbrq 段为空（双下划线形态）。"""
        self._plant_docx(tmp_path, "法律/有关法律问题和重大问题的决定（部分）/某决定__abcdef1234.docx")
        hits = find_source_docx("某决定", "未知", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 1

    def test_legacy_none_gbrq_treated_as_empty(self, tmp_path):
        """老版本转换器把缺失日期写成字符串 "None"：匹配时同样视为空段。"""
        self._plant_docx(tmp_path, "法律/有关法律问题和重大问题的决定（部分）/某决定__abcdef1234.docx")
        hits = find_source_docx("某决定", "None", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 1

    def test_dirty_title_trailing_spaces_stripped(self, tmp_path):
        """老数据标题带尾部空格（脏元数据）：基名比较前应去除。"""
        self._plant_docx(tmp_path, "法律/法律/中华人民共和国测试法_20240101_abcdef1234.docx")
        hits = find_source_docx("中华人民共和国测试法　  ", "2024-01-01", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 1

    def test_empty_paren_suffix_normalized(self, tmp_path):
        """空括号后缀「（）」（早期数据的缺失日期残留）：与无后缀标题按同基名匹配。

        多个同基名 docx 候选时返回全部，由调用方按歧义跳过。
        """
        self._plant_docx(tmp_path, "法律/法律/某决定（1999）__abcdef1234.docx")
        self._plant_docx(tmp_path, "法律/法律/某决定（2005）__abcdef1234.docx")
        hits = find_source_docx("某决定（）", "None", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 2

    def test_no_match(self, tmp_path):
        """无源 docx 时返回空列表。"""
        assert find_source_docx("中华人民共和国不存在法", "2024-01-01", "zzzzzzzz99ffffffffffff", tmp_path) == []

    def test_ambiguous_multiple_candidates(self, tmp_path):
        """同名多候选（重名法规）时返回全部候选，由调用方跳过。"""
        self._plant_docx(tmp_path, "分类A/中华人民共和国测试法_20240101_abcdef1234.docx")
        self._plant_docx(tmp_path, "分类B/中华人民共和国测试法_20240101_abcdef1234.docx")
        hits = find_source_docx("中华人民共和国测试法", "2024-01-01", "abcdef1234ffffffffffff", tmp_path)
        assert len(hits) == 2


class TestReconvertMarkdownFiles:
    """reconvert_markdown_files 就地重转换主流程测试。"""

    def test_reconvert_restores_missing_articles(self, downloader, tmp_path):
        """缺条文旧 md 经重转换后：正文找回，头部逐字节不变。"""
        md_dir = tmp_path / "markdown"
        old_md = _make_md(md_dir / "法律/法律/中华人民共和国测试法.md")
        old_text = old_md.read_text(encoding="utf-8")
        _make_docx(
            tmp_path / "docx/法律/法律/中华人民共和国测试法_20240101_abcdef1234.docx",
            [
                "目录",
                "第一章　总则",
                "第一条　本法是测试用的基本法律，条文长度超过二十个字以便确认。",
            ],
        )

        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx")

        assert stats["converted"] == 1
        new_text = old_md.read_text(encoding="utf-8")
        # 头部（## 正文 之前）逐字节不变
        assert new_text.partition("## 正文\n\n")[0] == old_text.partition("## 正文\n\n")[0]
        # 正文找回头条文，目录不泄漏
        body = new_text.partition("## 正文\n\n")[2]
        assert "第一条　本法是测试用的基本法律" in body
        assert "目录" not in body
        # 临时文件不残留
        assert not list(md_dir.rglob("*.tmp"))

    def test_dry_run_keeps_file_untouched(self, downloader, tmp_path):
        """dry-run 只统计，不写文件。"""
        md_dir = tmp_path / "markdown"
        old_md = _make_md(md_dir / "法律/法律/中华人民共和国测试法.md")
        old_text = old_md.read_text(encoding="utf-8")
        _make_docx(
            tmp_path / "docx/法律/法律/中华人民共和国测试法_20240101_abcdef1234.docx",
            ["目录", "第一章　总则", "第一条　本法是测试用的基本法律，条文超过二十字。"],
        )
        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx", dry_run=True)
        assert stats["converted"] == 0
        assert stats["would_convert"] == 1
        assert old_md.read_text(encoding="utf-8") == old_text

    def test_no_source_docx_skipped(self, downloader, tmp_path):
        """找不到源 docx 时跳过并计数，不动文件。"""
        md_dir = tmp_path / "markdown"
        old_md = _make_md(md_dir / "法律/法律/中华人民共和国测试法.md")
        old_text = old_md.read_text(encoding="utf-8")
        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx")
        assert stats["converted"] == 0
        assert stats["skipped_no_source"] == 1
        assert old_md.read_text(encoding="utf-8") == old_text

    def test_ambiguous_candidates_skipped(self, downloader, tmp_path):
        """多候选（同名 docx）时跳过，不做猜测。"""
        md_dir = tmp_path / "markdown"
        old_md = _make_md(md_dir / "法律/法律/中华人民共和国测试法.md")
        old_text = old_md.read_text(encoding="utf-8")
        for sub in ("A", "B"):
            _make_docx(
                tmp_path / f"docx/{sub}/中华人民共和国测试法_20240101_abcdef1234.docx",
                ["第一条　测试。"],
            )
        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx")
        assert stats["converted"] == 0
        assert stats["skipped_ambiguous"] == 1
        assert old_md.read_text(encoding="utf-8") == old_text

    def test_head_mismatch_rolled_back(self, downloader, tmp_path, monkeypatch):
        """转换后头部与原 md 不一致时回滚：原文件保持不变。

        用假转换函数注入「头部被改写」的异常输出，验证安全闸口。
        """
        import laws_database.sources.flk_laws_batch as batch

        md_dir = tmp_path / "markdown"
        old_md = _make_md(md_dir / "法律/法律/中华人民共和国测试法.md")
        old_text = old_md.read_text(encoding="utf-8")
        _make_docx(
            tmp_path / "docx/法律/法律/中华人民共和国测试法_20240101_abcdef1234.docx",
            ["目录", "第一章　总则", "第一条　本法是测试用的基本法律，条文超过二十字。"],
        )

        def evil_convert(docx_path, md_path, law_info, logger):
            """假转换：故意改写头部标题，模拟头部意外变化的场景。"""
            md_path.write_text("# 被改写的标题\n## 元数据\n## 正文\n\n第一条\n\n", encoding="utf-8")
            return True

        monkeypatch.setattr(batch, "convert_docx_to_markdown", evil_convert)
        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx")
        assert stats["converted"] == 0
        assert stats["head_mismatch_rolled_back"] == 1
        assert old_md.read_text(encoding="utf-8") == old_text
        # 临时文件不残留
        assert not list(md_dir.rglob("*.tmp"))

    def test_unparseable_header_skipped(self, downloader, tmp_path):
        """头部无法回读的 md 跳过并计数。"""
        md_dir = tmp_path / "markdown"
        bad = md_dir / "法律/法律/坏文件.md"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("这不是转换器输出的 md\n随便的内容\n", encoding="utf-8")
        stats = downloader.reconvert_markdown_files(md_dir=md_dir, docx_dir=tmp_path / "docx")
        assert stats["converted"] == 0
        assert stats["skipped_bad_header"] == 1
