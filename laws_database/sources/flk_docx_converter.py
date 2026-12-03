# -*- coding: utf-8 -*-
"""
docx → Markdown 转换器（国家法律法规数据库专用）
================================================

从原 ``flk_downloader.downloader`` 提取的文档转换逻辑，独立为函数模块。
将下载的 docx（或旧版 doc）法律文件转换为结构化 Markdown，
识别目录区并跳过，将"编/章/节"转为对应层级标题，"第x条"作为普通正文。

转换失败时回退到系统工具：macOS 用 ``textutil``，Linux 用 ``libreoffice``。

目录跳过算法（2026-12 重写，旧算法缺陷见下）
---------------------------------------------
旧算法用「连续 3 段 len>20 的『第x条』」确认正文开始，存在三类缺陷：
  1. 任意*包含*「目录/contents/索引」字样的正文段落被误判为目录标题
     （如「矿产资源目录的确定和调整」「第三章　目录管理」）；
  2. 前几条条文含多款段落（第二款不以「第x条」开头）或短条文（≤20 字）
     时计数清零，已缓存的开头条文被整体丢弃（宪法、民诉法解释等数百部）；
  3. 触发后直到文末都没确认 → 整篇内容丢弃。

新算法（``render_paragraphs``）改为：
  * 目录标题 = 去空白后*恰为*「目录」的段落（不再用包含匹配）；
  * 遇目录标题后缓存段落，直到首个「带内容条文」（``第x条`` 开头且
    len>20 或以句读结尾）才定位目录/正文边界；
  * 边界定位（``_split_toc``）：取缓冲内首个「非目录样」行的下标 j，
    目录样 = 有序号前缀（第x编/章/节/条、N、（N）、附件N）或已知裸标题
    （序言/附则/总则等），或紧随目录样行且 ≤40 字的折行续行；
    j 超过 :data:`MAX_TOC_LINES` 视为整篇都是目录样（放弃跳过）；
  * 回声修正：正文开头的标题常按目录最前几条的原顺序再出现一遍
    （宪法类文档形态），此时边界回退到回声起点，正文标题得以保留。

已知局限（现有全库语料 2,437 份 docx 验证过，均不触发）：
  * 无「目录」标题行的文档，其目录条目无法识别（全库仅 2 份）；
  * 目录标题后紧跟的「带内容条文」会立即触发边界定位——若目录首条
    本身是带内容条文形态，会被泄漏为正文。

从原类方法重构为模块级函数，日志通过 :class:`~laws_database.core.logger.Logger`
参数注入，转换逻辑本身保持与原实现一致（功能等价）。
"""

import platform
import re
import subprocess
import zipfile
from pathlib import Path
from typing import Dict, List

from laws_database.core.logger import Logger

# 中文数字正则片段（编/章/节/条共用），匹配"第x编/章/节/条"
_CN_NUM = r'[一二三四五六七八九十百零千]+'

# ---------------------------------------------------------------------------
# 目录跳过算法：常量与纯函数（render_paragraphs 及其辅助函数均为纯函数，
# 不访问文件系统，便于单元测试 —— 见 tests/test_flk_docx_converter.py）
# ---------------------------------------------------------------------------

# "第x条"开头（用于强制普通正文 / 识别带内容条文）
_ARTICLE_HEAD = re.compile(rf"第{_CN_NUM}条")
# 空白符（全半角空格/制表符等），比较前统一去除
_WS = re.compile(r"\s+")
# 目录条目的序号前缀形态（按全库语料归纳，勿凭空添加）
_TOC_ENTRY_PATTERNS = [
    re.compile(rf"^第{_CN_NUM}分?[编章节]"),
    re.compile(rf"^第{_CN_NUM}条"),
    re.compile(rf"^{_CN_NUM}、"),
    re.compile(rf"^（{_CN_NUM}）"),
    re.compile(r"^附件\s*[一二三四五六七八九十百零千\d]+"),
]
# 目录里无序号的裸标题（正文也常用这些标题，配合回声修正保留）
_TOC_BARE_TITLES = {"序言", "附则", "总则", "分则", "附录", "引言", "前言", "正文"}
# 带内容条文的句读结尾（目录条目一般以页码或换行结束，正文条文以句读结尾）
_SENTENCE_END = "。；：！？;"
# 目录条目折行续行的最大长度（续行本身无序号，紧跟目录样行且较短）
MAX_TOC_ENTRY_LEN = 40
# 目录样行数上限：首个非目录样行下标超过它则视为整篇目录样，放弃跳过
MAX_TOC_LINES = 500
# "第x编"（三级标题）与"第x章"（三级/四级标题）
_BIAN = re.compile(rf"第{_CN_NUM}编")
_ZHANG = re.compile(rf"第{_CN_NUM}章")


def _norm(text: str) -> str:
    """去除全部空白字符（含全角空格），用于归一化比较。"""
    return _WS.sub("", text)


def _is_toc_title(text: str) -> bool:
    """是否为目录标题：去空白后恰为「目录」二字。

    注意不能用包含匹配——正文中「矿产资源目录」「目录管理」等段落极常见。
    """
    return _norm(text) == "目录"


def _is_entry_shaped(text: str) -> bool:
    """是否具备目录条目形态：有序号前缀，或属于已知裸标题。"""
    return _norm(text) in _TOC_BARE_TITLES or any(p.match(text) for p in _TOC_ENTRY_PATTERNS)


def _is_article_with_content(text: str) -> bool:
    """是否为「带内容条文」：``第x条`` 开头，且长度 >20 或以句读结尾。

    目录条目通常以页码/换行结束且偏短；正文条文要么较长要么以句读收尾。
    """
    if not text.startswith("第") or not _ARTICLE_HEAD.match(text):
        return False
    return len(text) > 20 or text[-1] in _SENTENCE_END


def _split_toc(buffer: List[str]) -> int:
    """在「目录标题之后、首个带内容条文之前」的缓冲内定位正文起点下标 j。

    ``buffer[:j]`` 视为目录丢弃，``buffer[j:]`` 视为正文开头保留。

    规则：
      1. j = 首个非目录样行的下标；j 超过 :data:`MAX_TOC_LINES` 视为
         整篇都是目录样（放弃跳过，返回 0）；
      2. 回声修正：若存在 p∈[1,j) 使 ``buffer[p:]`` 与 ``buffer[:j-p]``
         去空白后逐行相等，说明正文开头标题按目录最前几条原序再现了一遍
         （宪法类形态），返回 p 而不是 j——否则正文标题会被当目录头丢掉。

    Args:
        buffer: 目录标题之后到首个带内容条文之前的段落列表。

    Returns:
        正文起点下标 j（0 表示放弃跳过）。
    """
    n = len(buffer)

    def toc_like(i: int) -> bool:
        """第 i 行是否属目录样：自身有条目形态，或是紧跟目录样行的短折行。"""
        if _is_entry_shaped(buffer[i]):
            return True
        # 长条目折行后的续行：本身没有序号，紧跟在目录样行之后且很短
        return i > 0 and len(buffer[i]) <= MAX_TOC_ENTRY_LEN and toc_like(i - 1)

    j = next((i for i in range(n) if not toc_like(i)), n)
    if j > MAX_TOC_LINES:
        return 0
    # 回声修正：p 必须从 1 开始——p=0 会平凡成立导致边界错误归零
    for p in range(1, j):
        if _norm(buffer[p]) == _norm(buffer[0]) and [_norm(x) for x in buffer[p:j]] == [_norm(x) for x in buffer[: j - p]]:
            return p
    return j


def _heading_level(text: str) -> int:
    """按旧实现逐条等价的标题层级判定（0 = 普通正文）。

    注意各分支必须早返回：含「编」字的章标题（如「第三章　消防救援衔
    等级的编制」）要落进章分支按规则判级，不能被编分支吞掉后误判。
    """
    if "编" in text and text.startswith("第"):
        if _BIAN.match(text):
            return 3
        return 0
    if "章" in text and text.startswith("第"):
        if not any(c in text for c in ["编", "节", "条"]) and _ZHANG.match(text):
            return 3
        return 4
    if "节" in text and text.startswith("第"):
        return 4
    if text in ["附则", "附录"]:
        return 3
    return 0


def _render(line: str) -> str:
    """正文段的渲染：``第x条`` 强制普通正文；编/章/节/附则按层级加 # 前缀。"""
    if _ARTICLE_HEAD.match(line):
        return line
    lvl = _heading_level(line)
    return ("#" * lvl + " " + line) if lvl else line


def render_paragraphs(paragraphs) -> List[str]:
    """将 docx 段落文本列表渲染为 Markdown 正文行列表（核心纯函数）。

    状态机：
      * 正常态：段落经 :func:`_render` 后直接输出；
      * 目录态（遇目录标题进入）：段落缓存进 pending，直到出现首个
        「带内容条文」→ 用 :func:`_split_toc` 在缓冲内定位边界，
        边界之后的段落按正文渲染输出，回到正常态；
      * 文末仍在目录态：同样用 :func:`_split_toc` 收尾（覆盖
        「目录后直到文末无条文」与「目录超限放弃跳过」两种情况）。

    Args:
        paragraphs: docx 段落文本列表（未 strip，函数内部处理空白）。

    Returns:
        Markdown 正文行列表（不含行尾空行，调用方负责段落间距）。
    """
    out: List[str] = []
    pending = None
    for raw in paragraphs:
        text = raw.strip()
        if not text:
            continue
        if pending is None:
            if _is_toc_title(text):
                pending = []
            else:
                out.append(_render(text))
            continue
        pending.append(text)
        if _is_article_with_content(text):
            j = _split_toc(pending[:-1])
            out.extend(_render(line) for line in pending[j:])
            pending = None
    if pending is not None:
        j = _split_toc(pending)
        out.extend(_render(line) for line in pending[j:])
    return out


# 头部字段的回读规则：md 行格式 → (law_info 字段名, 提取正则, 后处理)。
# 与 _convert_docx_file 写头部的格式一一对应；sxx 在 md 里是中文、
# 在 law_info 里是数字，用 SXX_BY_LABEL 互转。
_SXX_BY_LABEL = {"已废止": 1, "已修改": 2, "有效": 3, "尚未生效": 4}
_HEADER_FIELDS = [
    ("gbrq", r"- \*\*公布日期\*\*: (.*)\n", None),
    ("sxrq", r"- \*\*生效日期\*\*: (.*)\n", None),
    ("zdjgName", r"- \*\*制定机关\*\*: (.*)\n", None),
    ("flxz", r"- \*\*法律类型\*\*: (.*)\n", None),
    ("sxx", r"- \*\*时效性\*\*: (.*)\n", "sxx"),
    ("bbbs", r"- \*\*唯一标识\*\*: (.*)\n", None),
]


def parse_md_header(text: str):
    """从转换器产出的 md 文本头部回读 law_info（与写头部对称）。

    就地重转换时用现文件的头部作为元数据源，保证重转换后头部逐字节不变。

    Args:
        text: md 文件全文。

    Returns:
        law_info 字典（title/gbrq/sxrq/zdjgName/flxz/sxx/bbbs，sxx 为数字）；
        标题或任一字段缺失时返回 None。
    """
    m = re.match(r"# (.*)\n## 元数据\n", text)
    if not m:
        return None
    info = {"title": m.group(1)}
    for key, pattern, post in _HEADER_FIELDS:
        mm = re.search(pattern, text)
        if not mm:
            return None
        info[key] = _SXX_BY_LABEL.get(mm.group(1), 0) if post == "sxx" else mm.group(1)
    return info


def convert_docx_to_markdown(
    docx_path: Path, md_path: Path, law_info: Dict, logger: Logger
) -> bool:
    """
    将 docx/doc 文件转换为 Markdown。

    自动识别有效 docx（zip 结构含 ``[Content_Types].xml``）；无效则按旧版 doc
    处理，回退到系统工具（textutil / libreoffice）。

    Args:
        docx_path: docx/doc 文件路径。
        md_path: 输出 Markdown 文件路径。
        law_info: 法律元数据字典（title/gbrq/sxrq/zdjgName/flxz/sxx/bbbs）。
        logger: 日志器。

    Returns:
        是否转换成功。
    """
    try:
        # docx 实际上是 zip 文件，通过该特征判断有效性
        is_docx = False
        try:
            with zipfile.ZipFile(docx_path, "r") as zip_ref:
                if any("[Content_Types].xml" in f for f in zip_ref.namelist()):
                    is_docx = True
        except (zipfile.BadZipFile, Exception):
            is_docx = False

        if is_docx:
            result = _convert_docx_file(docx_path, md_path, law_info, logger)
            if result:
                return True
            # docx 转换失败，可能是伪装的 doc 格式，尝试 fallback
            logger.log(f"docx转换失败，尝试作为.doc文件处理: {docx_path.name}")
            return convert_doc_to_markdown_fallback(docx_path, md_path, law_info, logger)
        else:
            logger.log(f"检测到非标准docx格式，尝试作为.doc文件处理: {docx_path.name}")
            return convert_doc_to_markdown_fallback(docx_path, md_path, law_info, logger)
    except Exception as e:
        logger.log(f"文件转换失败: {e} ({docx_path.name})")
        logger.log(f"最后尝试使用系统工具转换: {docx_path.name}")
        try:
            return convert_doc_to_markdown_fallback(docx_path, md_path, law_info, logger)
        except Exception:
            return False


def convert_doc_to_markdown_fallback(
    doc_path: Path, md_path: Path, law_info: Dict, logger: Logger
) -> bool:
    """
    使用系统工具转换旧版 ``.doc`` 文件为 Markdown。

    - macOS：``textutil -convert docx -stdout``
    - Linux：``libreoffice --headless --convert-to docx``

    Args:
        doc_path: doc 文件路径。
        md_path: 输出 Markdown 文件路径。
        law_info: 法律元数据字典。
        logger: 日志器。

    Returns:
        是否转换成功。
    """
    system = platform.system()
    temp_docx = doc_path.parent / f"{doc_path.stem}_temp.docx"

    try:
        if system == "Darwin":  # macOS
            result = subprocess.run(
                ["textutil", "-convert", "docx", "-stdout", str(doc_path)],
                capture_output=True,
                timeout=30,
            )
            if result.returncode == 0:
                with open(temp_docx, "wb") as f:
                    f.write(result.stdout)
                success = _convert_docx_file(temp_docx, md_path, law_info, logger)
                try:
                    temp_docx.unlink()
                except Exception:
                    pass
                return success
        elif system == "Linux":
            result = subprocess.run(
                [
                    "libreoffice", "--headless", "--convert-to", "docx",
                    "--outdir", str(doc_path.parent), str(doc_path),
                ],
                capture_output=True,
                timeout=30,
            )
            temp_docx_path = doc_path.parent / f"{doc_path.stem}.docx"
            if temp_docx_path.exists():
                success = _convert_docx_file(temp_docx_path, md_path, law_info, logger)
                try:
                    temp_docx_path.unlink()
                except Exception:
                    pass
                return success

        logger.log(f"无法转换.doc文件，系统: {system}，建议安装 LibreOffice 或使用 macOS")
        return False

    except FileNotFoundError:
        logger.log(f"转换工具未找到，无法转换.doc文件: {doc_path.name}")
        return False
    except Exception as e:
        logger.log(f".doc文件转换失败: {e}")
        return False


def _convert_docx_file(
    docx_path: Path, md_path: Path, law_info: Dict, logger: Logger
) -> bool:
    """
    内部方法：转换已确认是 docx 格式的文件。

    正文渲染委托给 :func:`render_paragraphs`（目录跳过 + 标题层级识别
    的核心纯函数），本方法只负责读 docx、写文件头与落盘。

    Args:
        docx_path: docx 文件路径。
        md_path: 输出 Markdown 文件路径。
        law_info: 法律元数据字典。
        logger: 日志器。

    Returns:
        是否转换成功。
    """
    try:
        from docx import Document

        doc = Document(docx_path)
        md_content = []

        # 标题与元数据
        title = law_info.get("title", "未知标题")
        md_content.append(f"# {title}\n")
        md_content.append("## 元数据\n")
        md_content.append(f"- **公布日期**: {law_info.get('gbrq', '未知')}\n")
        md_content.append(f"- **生效日期**: {law_info.get('sxrq', '未知')}\n")
        md_content.append(f"- **制定机关**: {law_info.get('zdjgName', '未知')}\n")
        md_content.append(f"- **法律类型**: {law_info.get('flxz', '未知')}\n")
        # 时效性映射: 1=已废止, 2=已修改, 3=有效, 4=尚未生效
        sxx = law_info.get("sxx", 0)
        sxx_map = {1: "已废止", 2: "已修改", 3: "有效", 4: "尚未生效"}
        md_content.append(f"- **时效性**: {sxx_map.get(sxx, '未知')}\n")
        md_content.append(f"- **唯一标识**: {law_info.get('bbbs', '')}\n")
        md_content.append("\n---\n")
        md_content.append("## 正文\n\n")

        # 正文：目录跳过 + 标题层级渲染（核心逻辑在 render_paragraphs 纯函数里）
        for line in render_paragraphs(para.text for para in doc.paragraphs):
            md_content.append(f"{line}\n\n")

        with open(md_path, "w", encoding="utf-8") as f:
            f.writelines(md_content)

        logger.log(f"转换成功: {md_path.name}")
        return True

    except Exception as e:
        error_msg = str(e)
        if "relationship" in error_msg.lower():
            logger.log(f"转换失败: 文件可能已损坏或格式异常 ({docx_path.name})")
        else:
            logger.log(f"转换失败: {e} ({docx_path.name})")
        return False
