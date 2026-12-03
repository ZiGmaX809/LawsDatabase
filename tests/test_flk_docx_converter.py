# -*- coding: utf-8 -*-
"""flk_docx_converter 目录跳过算法的单元测试。

核心被测对象是纯函数 ``render_paragraphs``（docx 段落文本 → Markdown 正文行），
以及端到端的 ``convert_docx_to_markdown``（构造真实 docx 后转换并断言输出）。

背景：旧算法用「连续 3 段 len>20 的『第x条』」确认正文开始，
一旦前几条含多款段落（第二款不以「第x条」开头）或短条文（≤20 字），
计数清零并丢弃已缓存条文，导致大量法规丢失开头条文。
新算法改为：目录标题 = 去空白后恰为「目录」；缓存到首个「带内容条文」，
再在缓冲内定位目录/正文边界（``_split_toc``），并对「正文开头标题按目录
最前几条原序再现」做回声修正。

夹具取自真实语料的开头段落（监督法 2006 / 宪法 2018 / 民诉法解释 2022 /
矿产资源法实施条例 2026），与全量评估覆盖的形态一致。
"""

from typing import List

from docx import Document

from laws_database.sources.flk_docx_converter import (
    MAX_TOC_LINES,
    convert_docx_to_markdown,
    render_paragraphs,
)


class _QuietLogger:
    """转换器要求的极简 logger（只收集消息，测试中用于断言转换成功）。"""

    def __init__(self):
        self.messages = []

    def log(self, message, *args, **kwargs):
        self.messages.append(str(message))


def _make_docx(path, paragraphs):
    """用 python-docx 构造一个每段一行的最小 docx 文件。"""
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    doc.save(str(path))
    return path


# ---------------------------------------------------------------------------
# 真实语料夹具：各级人民代表大会监督法（2006）开头 16 段。
# 形态：目录只列章条目（含 50 字超长章标题），正文开头标题按目录原序再现
# （回声），第一条后紧跟不另起条号的款段。
# ---------------------------------------------------------------------------
SUPERVISION_LAW_PARAS: List[str] = [
    "中华人民共和国各级人民代表大会\n常务委员会监督法",
    "（2006年8月27日第十届全国人民代表大会常务委员会第二十三次会议通过）",
    "目　　录",
    "第一章　总　　则",
    "第二章　听取和审议人民政府、人民法院和人民检察院的专项工作报告",
    "第三章　审查和批准决算，听取和审议国民经济和社会发展计划、预算的执行情况报告，听取和审议审计工作报告",
    "第四章　法律法规实施情况的检查",
    "第五章　规范性文件的备案审查",
    "第六章　询问和质询",
    "第七章　特定问题调查",
    "第八章　撤职案的审议和决定",
    "第九章　附　　则",
    "第一章　总　　则",
    "第一条　为保障全国人民代表大会常务委员会和县级以上地方各级人民代表大会常务委员会依法行使监督职权，发展社会主义民主，推进依法治国。",
    "第二条　各级人民代表大会常务委员会依据宪法和有关法律的规定，行使监督职权。",
    "各级人民代表大会常务委员会行使监督职权的程序，适用本法；本法没有规定的，适用有关法律的规定。",
]

# 宪法（2018 修正文本）开头：目录含「序　　言」条目，正文先再现「序　　言」
# 再接长序言段（>40 字的非目录样行是边界触发点），最后第一章+第一条+款段。
CONSTITUTION_PARAS: List[str] = [
    "中华人民共和国宪法",
    "（1982年12月4日第五届全国人民代表大会第五次会议通过　1982年12月4日全国人民代表大会公告公布施行",
    "目　　录",
    "序　　言",
    "第一章　总　　纲",
    "第二章　公民的基本权利和义务",
    "第三章　国家机构",
    "第一节　全国人民代表大会",
    "第二节　中华人民共和国主席",
    "第三节　国务院",
    "第四节　中央军事委员会",
    "第五节　地方各级人民代表大会和地方各级人民政府",
    "第六节　民族自治地方的自治机关",
    "第七节　监察委员会",
    "第八节　人民法院和人民检察院",
    "第四章　国旗、国歌、国徽、首都",
    "序　　言",
    "中国是世界上历史最悠久的国家之一。中国各族人民共同创造了光辉灿烂的文化，具有光荣的革命传统。",
    "一八四〇年以后，封建的中国逐渐变成半殖民地、半封建的国家。中国人民为国家独立、民族解放和民主自由进行了前仆后继的英勇奋斗。",
    "第一章　总　　纲",
    "第一条　中华人民共和国是工人阶级领导的、以工农联盟为基础的人民民主专政的社会主义国家。",
    "社会主义制度是中华人民共和国的根本制度。中国共产党领导是中国特色社会主义最本质的特征。",
]

# 民诉法解释（2022）开头：目录条目是「一、管辖」式中文序号（23 条，这里取
# 5 条），目录后正文先接长序言段再出现「一、管辖」小标题与第一条。
MSS_INTERPRETATION_PARAS: List[str] = [
    "最高人民法院",
    "关于适用《中华人民共和国民事诉讼法》的\n解释",
    "目　　录",
    "一、管辖",
    "二、回避",
    "三、诉讼参加人",
    "四、证据",
    "五、期间和送达",
    "2012年8月31日，第十一届全国人民代表大会常务委员会第二十八次会议审议通过了《关于修改〈中华人民共和国民事诉讼法〉的决定》。根据修改后的民事诉讼法，结合人民法院民事审判和执行工作实际，制定本解释。",
    "一、管辖",
    "第一条　民事诉讼法第十九条第一项规定的重大涉外案件，包括争议标的额大的案件、案情复杂的案件，或者一方当事人人数众多等具有重大影响的案件。",
]

# 矿产资源法实施条例（2026）开头：无「目录」标题行，正文第三条含
# 「矿产资源目录」字样——旧算法的包含匹配曾在此误触发。
MINERAL_REGULATION_PARAS: List[str] = [
    "中华人民共和国矿产资源法实施条例",
    "第一章　总　　则",
    "第一条　根据《中华人民共和国矿产资源法》（以下简称矿产资源法），制定本条例。",
    "第二条　国家促进矿产资源合理开发利用，加强矿产资源和生态环境保护，推动矿业高质量发展，保障矿产资源安全。",
    "第三条　矿产资源目录的确定和调整，由国务院自然资源主管部门会同国务院发展改革部门提出，报国务院批准后公布。",
    "矿产资源目录包括矿产资源矿种和分类。",
]


class TestRenderParagraphsBasic:
    """无目录时的基础渲染测试。"""

    def test_plain_paragraphs_pass_through(self):
        """普通段落原样输出。"""
        paras = ["中华人民共和国测试法", "（2024年1月1日通过）"]
        assert render_paragraphs(paras) == paras

    def test_article_forced_plain_text(self):
        """「第x条」开头的段落即使含「节/编」等字也强制普通正文，不加 # 前缀。

        回归点：找回的开头条文曾因含「节」字被误渲染成 #### 标题。
        """
        paras = [
            "第一条　为了本法的目的，涉及消防救援衔等级的编制事项依照有关节次执行。",
        ]
        assert render_paragraphs(paras) == paras

    def test_bian_zhang_jie_heading_levels(self):
        """编=###、纯章=###、含「编」字的章保持普通正文、节=####、附则=###。

        含「编」字的章标题（如「第二章　消防救援衔等级的编制」）先落入编
        分支、「第x编」前缀匹配失败后立即返回 0（普通正文）——这是与旧
        实现逐条等价的关键点，不能落进章分支判成 ####。
        """
        paras = [
            "第一编　总则",
            "第一章　任务和基本原则",
            "第二章　消防救援衔等级的编制",
            "第一节　一般规定",
            "附则",
        ]
        assert render_paragraphs(paras) == [
            "### 第一编　总则",
            "### 第一章　任务和基本原则",
            "第二章　消防救援衔等级的编制",
            "#### 第一节　一般规定",
            "### 附则",
        ]

    def test_bian_shaped_word_kept_plain(self):
        """以「第」开头含「编」但「第x编」前缀匹配失败的段落保持普通正文。

        如「第七百条编制说明」——「编」字不在中文数字集合里，前缀匹配在
        「条」处失败。
        """
        paras = ["第七百条编制说明由国务院有关部门公布。"]
        assert render_paragraphs(paras) == paras

    def test_empty_and_whitespace_paragraphs_dropped(self):
        """空白段落被丢弃。"""
        assert render_paragraphs(["第一条　正文。", "  ", ""]) == ["第一条　正文。"]


class TestSplitTocWithRealFixtures:
    """目录/正文边界定位：以真实语料开头段落为夹具。"""

    def test_supervision_law_2006(self):
        """监督法：超长章标题目录条目整段丢弃；回声标题渲染为 ###；条文与款段保留。"""
        out = render_paragraphs(SUPERVISION_LAW_PARAS)
        assert out == [
            "中华人民共和国各级人民代表大会\n常务委员会监督法",
            "（2006年8月27日第十届全国人民代表大会常务委员会第二十三次会议通过）",
            "### 第一章　总　　则",
            SUPERVISION_LAW_PARAS[13],  # 第一条全文
            SUPERVISION_LAW_PARAS[14],  # 第二条全文
            SUPERVISION_LAW_PARAS[15],  # 条二款段（不以「第x条」开头）
        ]

    def test_constitution_2018(self):
        """宪法：回声「序　　言」保留，目录条目丢弃，长序言段全部保留。"""
        out = render_paragraphs(CONSTITUTION_PARAS)
        assert out == [
            CONSTITUTION_PARAS[0],
            CONSTITUTION_PARAS[1],
            "序　　言",  # 正文回声标题（目录同款已被丢弃，只出现这一次）
            CONSTITUTION_PARAS[17],  # 长序言段
            CONSTITUTION_PARAS[18],  # 长序言段
            "### 第一章　总　　纲",
            CONSTITUTION_PARAS[20],  # 第一条全文
            CONSTITUTION_PARAS[21],  # 款段
        ]

    def test_mss_interpretation_2022(self):
        """民诉法解释：「一、管辖」式目录条目丢弃；长序言段与小标题「一、管辖」保留。"""
        out = render_paragraphs(MSS_INTERPRETATION_PARAS)
        assert out == [
            MSS_INTERPRETATION_PARAS[0],
            MSS_INTERPRETATION_PARAS[1],
            MSS_INTERPRETATION_PARAS[8],  # 长序言段
            "一、管辖",  # 正文小标题（与目录条目同名，但回声起点起保留）
            MSS_INTERPRETATION_PARAS[10],  # 第一条全文
        ]

    def test_mineral_regulation_no_toc_trigger(self):
        """无「目录」标题的文档整篇原样渲染：正文含「目录」字样不得误触发。

        回归点：旧算法对「矿产资源目录」做包含匹配曾误清空计数丢条文。
        """
        out = render_paragraphs(MINERAL_REGULATION_PARAS)
        assert out == [
            MINERAL_REGULATION_PARAS[0],
            "### 第一章　总　　则",
            MINERAL_REGULATION_PARAS[2],
            MINERAL_REGULATION_PARAS[3],
            MINERAL_REGULATION_PARAS[4],
            MINERAL_REGULATION_PARAS[5],
        ]


class TestSplitTocSynthetic:
    """边界情形：用小型构造语料覆盖真实夹具未及的分支。"""

    def test_toc_entry_wrapped_line(self):
        """(e) 目录条目折行续行（如「的没收程序」）：续行随目录一起丢弃。"""
        paras = [
            "目录",
            "第三章　缺席审判程序",
            "第四章　犯罪嫌疑人、被告人逃匿、死亡案件违法所得",
            "的没收程序",
            "第一条　为了规范刑事诉讼的若干问题，制定本解释。",
        ]
        assert render_paragraphs(paras) == [
            "第一条　为了规范刑事诉讼的若干问题，制定本解释。",
        ]

    def test_toc_until_end_without_article(self):
        """(h) 目录后直到文末都没有条文：目录整体丢弃，不输出任何缓冲内容。"""
        paras = [
            "目录",
            "第一章　总则",
            "第二章　分则",
            "附则",
        ]
        assert render_paragraphs(paras) == []

    def test_short_article_with_sentence_end_triggers(self):
        """(j) ≤20 字但以句读结尾的短条文可作为「带内容条文」确认正文。

        回归点：婚姻法「第一条　本法是婚姻家庭关系的基本准则。」（19 字）
        与刑诉法解释「第一条　人民法院直接受理的自诉案件包括：」（20 字、
        冒号结尾）在旧算法下会清空计数。
        """
        paras = [
            "目录",
            "第一章　总则",
            "第一条　本法是婚姻家庭关系的基本准则。",
            "第二条　实行婚姻自由、一夫一妻、男女平等的婚姻制度。",
        ]
        assert render_paragraphs(paras) == [
            "第一条　本法是婚姻家庭关系的基本准则。",
            "第二条　实行婚姻自由、一夫一妻、男女平等的婚姻制度。",
        ]

    def test_toc_over_line_limit_aborts_skip(self):
        """(k) 目录样行数超上限（首个非目录样下标 > MAX_TOC_LINES）：放弃跳过。

        民法典目录很长（数百行）依赖此上限兜底；放弃后全部按正文渲染。
        """
        cn = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]
        # 505 行「附件一」式条目（无正文条文）→ j=506 > 上限 → return 0；
        # 「目录」标题行本身始终丢弃（新旧实现一致），其余 505 行全输出
        paras = ["目录"] + [f"附件{cn[n % 10]}" for n in range(MAX_TOC_LINES + 5)]
        out = render_paragraphs(paras)
        assert len(out) == MAX_TOC_LINES + 5
        assert "目录" not in out
        assert out[0] == "附件一"


class TestConvertDocxToMarkdown:
    """端到端测试：构造真实 docx → convert_docx_to_markdown → 断言输出文件。"""

    LAW_INFO = {
        "title": "中华人民共和国测试法",
        "gbrq": "2024-01-01",
        "sxrq": "2024-02-01",
        "zdjgName": "全国人民代表大会",
        "flxz": "法律",
        "sxx": 3,
        "bbbs": "abcdef1234ffffffffffff",
    }

    def _convert(self, tmp_path, paragraphs):
        """构造 docx → 转换 → 返回输出文本。"""
        docx_path = _make_docx(tmp_path / "src.docx", paragraphs)
        md_path = tmp_path / "out.md"
        ok = convert_docx_to_markdown(docx_path, md_path, dict(self.LAW_INFO), _QuietLogger())
        assert ok, "转换应成功"
        return md_path.read_text(encoding="utf-8")

    def test_header_and_body(self, tmp_path):
        """头部元数据完整写入；正文含找回的头条文。"""
        text = self._convert(
            tmp_path,
            [
                "目录",
                "第一章　总则",
                "第一条　本法是测试用的基本法律，条文长度超过二十个字以便确认。",
            ],
        )
        assert text.startswith("# 中华人民共和国测试法\n## 元数据\n")
        assert "- **公布日期**: 2024-01-01\n" in text
        assert "- **生效日期**: 2024-02-01\n" in text
        assert "- **制定机关**: 全国人民代表大会\n" in text
        assert "- **法律类型**: 法律\n" in text
        assert "- **时效性**: 有效\n" in text
        assert "- **唯一标识**: abcdef1234ffffffffffff\n" in text
        assert "---\n" in text
        assert "## 正文\n" in text
        # 目录被跳过；条文保留
        assert "目录" not in text.split("## 正文", 1)[1]
        assert "第一条　本法是测试用的基本法律，条文长度超过二十个字以便确认。" in text

    def test_multi_paragraph_article_survives(self, tmp_path):
        """多款条文（第二款不以「第x条」开头）不再被丢弃。

        回归点：旧算法要求连续 3 段都是「第x条」且 len>20，
        条文之间的款段会清空计数。
        """
        text = self._convert(
            tmp_path,
            [
                "目录",
                "第一章　总则",
                "第一条　为了保护当事人的合法权益，规范本法的适用程序，特制定本解释。",
                "第二款是独立段落，不以「第x条」开头，旧算法在此清空计数。",
                "第二条　专利纠纷案件由知识产权法院、最高人民法院确定的中级人民法院管辖。",
            ],
        )
        body = text.split("## 正文", 1)[1]
        assert "第一条　为了保护当事人的合法权益" in body
        assert "第二款是独立段落" in body
        assert "第二条　专利纠纷案件" in body

    def test_real_constitution_docx(self, tmp_path):
        """真实宪法夹具端到端：目录跳过 + 回声保留 + 头部完整。"""
        text = self._convert(tmp_path, CONSTITUTION_PARAS)
        body = text.split("## 正文", 1)[1]
        # 目录区不泄漏（「目　　录」与其后的章/节条目都不在正文里）
        assert "目　　录" not in body
        assert "### 第二节　中华人民共和国主席" not in body
        # 正文开头保留：回声「序　　言」+ 长序言段 + 第一章 + 第一条
        assert "序　　言" in body
        assert "### 第一章　总　　纲" in body
        assert CONSTITUTION_PARAS[20] in body
