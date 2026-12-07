"""月度报表导出 PDF 核心模块。

修复的六个问题：

1. 表头按页重复 —— :class:`GroupedLongTable` 以 ``repeatRows=1`` 让表头在每个分页自动重绘。
2. 分页按行高合并 —— 同组行不允许跨页断开（按行高分页、只在组边界分页），
   并合并尾部不足两行的孤行组，避免最后一页只剩一行数据却独占整页。
3. 字体按子集嵌入 —— 注册随包分发、经 fontTools 预子集化的 ReportCN TTF
   （标准 cmap format 4，规避 reportlab 动态子集 format 6 的 CJK 码位碰撞），
   PDF 内以子集形式嵌入，中文不再变方块；找不到内嵌字体时按候选链回退，
   最终才使用 CID 字体兜底。
4. 图表按容器缩放 —— :class:`ChartFlowable` 在 ``wrap`` 时取得容器尺寸，
   ``draw`` 时按比例缩放到容器内，右侧不再被裁切。
5. 方向按参数生效 —— ``orientation`` 参数选择 A4 纵向/横向，写入 MediaBox。
6. 页码按连续编号 —— :class:`NumberedCanvas` 在文档保存时统一绘制
   “第 X 页 / 共 Y 页”，编号跨全文档连续。
"""

from __future__ import annotations

import hashlib
import io
import os
import random
import tempfile

import pymupdf
from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Flowable, LongTable, Paragraph, SimpleDocTemplate, Spacer

# ---------------------------------------------------------------------------
# 常量与字体注册
# ---------------------------------------------------------------------------

FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
# 由 fonts/build_fonts.py 用 fontTools 预子集化生成（cmap format 4，避免 reportlab
# 动态子集 format 6 的 CJK 码位碰撞），仅含报表所需字符，单文件约 110KB。
BUNDLED_REGULAR = os.path.join(FONT_DIR, "ReportCN-Regular.ttf")
BUNDLED_BOLD = os.path.join(FONT_DIR, "ReportCN-Bold.ttf")

# 找不到随包字体时的系统候选路径（Linux / WSL / 常见发行版）。
SYSTEM_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf",
    "/mnt/c/Windows/Fonts/NotoSerifSC-VF.ttf",
]
SYSTEM_BOLD_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf",
]

FONT_REGULAR = "ReportCN"
FONT_BOLD = "ReportCN-Bold"
# 最终兜底（不嵌入，但保证中文不是方块）。
CID_FALLBACK = "STSong-Light"

_FONT_CACHE: dict[str, str] = {}

# 表格配色
COLOR_HEADER_BG = colors.HexColor("#1F4E79")
COLOR_HEADER_FG = colors.white
COLOR_GRID = colors.HexColor("#9DB2C7")
COLOR_BAR = colors.HexColor("#2E75B6")
COLOR_AXIS = colors.HexColor("#404040")

# invariant 模式下写入 trailer 的固定文件 ID，消除 reportlab 残留的随机来源。
_FIXED_DOC_ID = (
    b"\n[<5eed5eed5eed5eed5eed5eed5eed5eed>"
    b"<5eed5eed5eed5eed5eed5eed5eed5eed>]\n"
)


def _try_register(font_name: str, path: str) -> bool:
    """尝试把 *path* 注册为 *font_name*，成功返回 True。"""
    if not path or not os.path.exists(path):
        return False
    try:
        pdfmetrics.registerFont(TTFont(font_name, path))
        return True
    except Exception:
        return False


def ensure_fonts(preferred_regular: str | None = None,
                 preferred_bold: str | None = None) -> tuple[str, str, bool]:
    """注册中文字体并返回 ``(正文字体名, 粗体字体名, 是否为嵌入字体)``。

    优先级：显式指定路径 → 随包 TTF（子集嵌入）→ 系统 CJK 字体 → CID 兜底。
    注册过程幂等，重复调用直接命中缓存。
    """
    if _FONT_CACHE:
        regular = _FONT_CACHE.get("regular", CID_FALLBACK)
        bold = _FONT_CACHE.get("bold", regular)
        return regular, bold, _FONT_CACHE.get("embedded", False)

    regular_name: str = ""
    bold_name: str = ""

    regular_chain = [preferred_regular, BUNDLED_REGULAR, *SYSTEM_FONT_CANDIDATES]
    for path in regular_chain:
        if _try_register(FONT_REGULAR, path):
            regular_name = FONT_REGULAR
            _FONT_CACHE["regular_path"] = path
            break

    bold_chain = [preferred_bold, BUNDLED_BOLD, *SYSTEM_BOLD_CANDIDATES]
    for path in bold_chain:
        if _try_register(FONT_BOLD, path):
            bold_name = FONT_BOLD
            break

    embedded = bool(regular_name)
    if not regular_name:
        # 所有 TTF 都不可用：使用 reportlab 自带 CID 字体兜底（中文可显示但不嵌入）。
        pdfmetrics.registerFont(UnicodeCIDFont(CID_FALLBACK))
        regular_name = CID_FALLBACK
    if not bold_name:
        bold_name = regular_name

    _FONT_CACHE["regular"] = regular_name
    _FONT_CACHE["bold"] = bold_name
    _FONT_CACHE["embedded"] = embedded
    return regular_name, bold_name, embedded


# ---------------------------------------------------------------------------
# 分页规划：按行高合并 + 孤行组合并
# ---------------------------------------------------------------------------

def merge_widow_groups(group_labels: list[int], min_tail_rows: int = 2) -> list[int]:
    """合并尾部的孤行组。

    若最后一个分组包含的行数少于 ``min_tail_rows``，把它并入前一个分组，
    使分页时这些行整体上移，避免最后一页只有一行数据却独占一整页。
    """
    labels = list(group_labels)
    if len(labels) < min_tail_rows + 1:
        return labels
    last = labels[-1]
    tail = 0
    for label in reversed(labels):
        if label == last:
            tail += 1
        else:
            break
    if tail < min_tail_rows:
        previous = labels[-tail - 1]
        labels[-tail:] = [previous] * tail
    return labels


def group_split_positions(group_labels: list[int], header_rows: int = 1) -> tuple[int, ...]:
    """返回允许分页的行位置（绝对行号，含表头偏移）。

    只在分组边界允许分页，组内行保持在同一页；表头行位置不允许分页。
    """
    positions: list[int] = [header_rows]
    prev = None
    for offset, label in enumerate(group_labels):
        absolute = header_rows + offset
        if prev is not None and label != prev:
            positions.append(absolute)
        prev = label
    positions.append(header_rows + len(group_labels))
    return tuple(sorted(set(positions)))


class GroupedLongTable(LongTable):
    """支持“组内不分页”的长表格。

    - ``repeatRows`` 让表头在每页自动重复；
    - 重写分页位置计算：reportlab 按行高算出候选断点后，回退到最近的组边界，
      同一分组的行不会被拆到两页；
    - 若首个分组本身高于整页（回退后无法前进），放行普通按行分页，保证不死循环。
    """

    def __init__(self, *args, group_starts: tuple[int, ...] | None = None, **kwargs):
        kwargs.setdefault("repeatRows", 1)
        super().__init__(*args, **kwargs)
        self._group_starts = group_starts

    def _getFirstPossibleSplitRowPosition(self, availHeight, ignoreSpans=0):  # noqa: N802
        candidate = super()._getFirstPossibleSplitRowPosition(availHeight, ignoreSpans)
        if not self._group_starts or candidate == len(self._rowHeights):
            return candidate
        boundary = max((p for p in self._group_starts if p <= candidate), default=None)
        repeat_rows = self.repeatRows if isinstance(self.repeatRows, int) else 1
        if boundary is None or boundary <= repeat_rows:
            # 第一个分组比一页还高，退化为按行分页。
            return candidate
        return boundary


# ---------------------------------------------------------------------------
# 图表：按容器缩放
# ---------------------------------------------------------------------------

class ChartFlowable(Flowable):
    """柱状图 Flowable，按容器可用尺寸等比缩放，杜绝右侧被裁切。"""

    def __init__(self, data: list[tuple[str, float]], title: str = "图表",
                 width: float | None = None, height: float = 170,
                 font_name: str | None = None):
        super().__init__()
        self.data = list(data)
        self.title = title
        self._fixed_width = width
        self.height = height
        self.font_name = font_name or FONT_REGULAR
        self._avail_width = width or 0
        # 设计坐标系中的固定尺寸，draw 时整体缩放到容器。
        self.design_w = 760.0
        self.design_h = 380.0

    def wrap(self, availWidth, availHeight):  # noqa: N802
        self._avail_width = min(availWidth, self._fixed_width or availWidth)
        self.height = min(self.height, availHeight or self.height)
        self.width = self._avail_width
        return self.width, self.height

    def draw(self):
        c = self.canv
        scale = min(self.width / self.design_w, self.height / self.design_h)
        c.saveState()
        c.scale(scale, scale)
        c.setLineWidth(1 / scale)

        left, right = 70, 30
        top, bottom = 46, 60
        plot_w = self.design_w - left - right
        plot_h = self.design_h - top - bottom
        n = max(len(self.data), 1)
        slot = plot_w / n
        bar_w = slot * 0.58
        max_value = max((v for _, v in self.data), default=1) or 1

        # 标题
        c.setFont(self.font_name, 20)
        c.setFillColor(colors.black)
        c.drawCentredString(self.design_w / 2, self.design_h - 30, self.title)

        # 坐标轴
        c.setStrokeColor(COLOR_AXIS)
        c.line(left, bottom, left, bottom + plot_h)
        c.line(left, bottom, left + plot_w, bottom)

        # 柱体与标签
        c.setFont(self.font_name, 11)
        for i, (label, value) in enumerate(self.data):
            x = left + slot * i + (slot - bar_w) / 2
            bar_h = plot_h * (value / max_value)
            c.setFillColor(COLOR_BAR)
            c.rect(x, bottom, bar_w, bar_h, stroke=0, fill=1)
            c.setFillColor(colors.black)
            c.drawCentredString(x + bar_w / 2, bottom + bar_h + 6, str(value))
            # x 轴标签（允许较长的中文标签）
            text = label if len(label) <= 6 else label[:5] + "…"
            c.drawCentredString(x + bar_w / 2, bottom - 18, text)
        c.restoreState()


# ---------------------------------------------------------------------------
# 连续页码
# ---------------------------------------------------------------------------

class NumberedCanvas(canvas.Canvas):
    """文档全部排版完成后统一绘制页脚，页码跨全文档连续。"""

    footer_font = FONT_REGULAR
    force_invariant = False

    def __init__(self, *args, **kwargs):
        # 用已注册的嵌入字体替换默认 Helvetica，杜绝未嵌入的内置字体。
        # 注意：SimpleDocTemplate 会显式传 initialFontName=None，不能用 setdefault。
        if not kwargs.get("initialFontName"):
            kwargs["initialFontName"] = self.footer_font
        if self.force_invariant:
            kwargs["invariant"] = True
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict] = []
        self._freeze_document_id()

    def _freeze_document_id(self):
        """invariant 模式下固定 trailer /ID，使产物字节级可复现。

        reportlab 的 invariant 只固定时间戳，/ID 仍是内容 md5（含对象编号等
        不稳定因素），这里直接写入常量 ID 消除最后的随机来源。
        """
        if getattr(self._doc, "invariant", False):
            self._doc._ID = _FIXED_DOC_ID

    def showPage(self):  # noqa: N802
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for index, state in enumerate(self._saved_page_states, start=1):
            self.__dict__.update(state)
            self._draw_footer(index, total)
            super().showPage()
        super().save()

    def _draw_footer(self, index: int, total: int):
        self.saveState()
        self.setFont(self.footer_font, 9)
        self.setFillColor(colors.HexColor("#595959"))
        _, page_h = self._pagesize
        self.drawCentredString(
            self._pagesize[0] / 2, 8 * mm,
            f"第 {index} 页 / 共 {total} 页",
        )
        self.restoreState()


class InvariantNumberedCanvas(NumberedCanvas):
    """固定时间戳与文件 ID 的页码画布，用于确定性复现。"""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("invariant", True)
        super().__init__(*args, **kwargs)


# ---------------------------------------------------------------------------
# 样例数据与 load / build / render 管线
# ---------------------------------------------------------------------------

HEADER = ["科目编号", "科目名称", "一月", "二月", "三月", "季度合计"]
CATEGORIES = [
    ("营业收入", ["主营业务收入", "服务收入", "渠道分成", "技术授权"]),
    ("营业成本", ["原材料", "人工成本", "物流费用", "设备折旧"]),
    ("销售费用", ["市场推广", "差旅招待", "展会费用", "客户维护"]),
    ("管理费用", ["行政办公", "人员薪酬", "法律咨询", "审计评估"]),
    ("研发费用", ["人力投入", "试验耗材", "软件许可", "专利申请"]),
    ("财务费用", ["利息支出", "汇兑损益", "银行手续费", "融资担保"]),
    ("营业外收支", ["政府补助", "资产处置", "捐赠支出", "违约金"]),
    ("投资收益", ["股权投资", "理财收益", "债券利息", "基金分红"]),
    ("资产减值", ["坏账准备", "存货跌价", "固定资产减值", "商誉减值"]),
    ("税费", ["增值税", "企业所得税", "附加税费", "印花税"]),
]


def load_reportpdf(seed: int = 1) -> dict:
    """根据种子生成确定性的月度报表规格（spec）。

    10 个分组共 40 行数据，配合图表后必然跨页，用于检验表头重复与分页合并。
    """
    rng = random.Random(seed)
    rows: list[list] = []
    groups: list[int] = []
    chart_data: list[tuple[str, float]] = []
    for group_index, (category, items) in enumerate(CATEGORIES):
        group_total = 0
        for item_index, item in enumerate(items, start=1):
            row_id = f"R{group_index * 10 + item_index:02d}"
            months = [rng.randint(80, 900) for _ in range(3)]
            total = sum(months)
            group_total += total
            rows.append([row_id, f"{category}-{item}", *months, total])
            groups.append(group_index)
        chart_data.append((category, group_total))

    return {
        "title": f"{2026} 年第 {seed} 期月度经营报表",
        "orientation": "portrait",
        "header": list(HEADER),
        "rows": rows,
        "groups": groups,
        "chart": {"title": "各科目季度合计", "data": chart_data},
        "page_numbers": True,
    }


def _resolve_orientation(orientation: str) -> tuple[float, float]:
    if orientation == "landscape":
        return landscape(A4)
    # 非法值统一回退纵向，保证导出不失败。
    return portrait(A4)


def _coerce_spec(spec: "dict | int") -> dict:
    """入口参数归一化：dict 原样返回，int 视为随机种子生成样例规格。"""
    if isinstance(spec, dict):
        return spec
    return load_reportpdf(int(spec))


def _coerce_source(source: "str | bytes | int"):
    """PDF 来源归一化：路径/字节流原样返回，int 种子走完整管线生成 PDF。"""
    if isinstance(source, (str, bytes, bytearray)):
        return source
    return _render_spec(load_reportpdf(int(source)))


def build_reportpdf(spec: "dict | int", font_path: str | None = None) -> dict:
    """把报表规格构建为可渲染的 flowables 与文档配置（不写文件）。

    传入整数时视为随机种子，自动生成样例规格。
    """
    spec = _coerce_spec(spec)
    regular, bold, embedded = ensure_fonts(font_path)

    title_style = ParagraphStyle(
        "title", fontName=bold, fontSize=16, leading=22, alignment=TA_CENTER,
        spaceAfter=10,
    )
    cell_style = ParagraphStyle(
        "cell", fontName=regular, fontSize=8.5, leading=11,
    )

    header = list(spec.get("header", HEADER))
    raw_rows = spec.get("rows", [])
    labels = spec.get("groups")
    if labels is None:
        labels = list(range(len(raw_rows)))
    labels = merge_widow_groups(labels)

    table_data = [header]
    for row in raw_rows:
        table_data.append([
            Paragraph(str(cell), cell_style) if isinstance(cell, str) else cell
            for cell in row
        ])

    page_w, _ = _resolve_orientation(spec.get("orientation", "portrait"))
    content_w = page_w - 30 * mm
    col_widths = [
        content_w * 0.13, content_w * 0.27,
        content_w * 0.13, content_w * 0.13, content_w * 0.13, content_w * 0.21,
    ]

    group_starts = group_split_positions(labels, header_rows=1)
    table = GroupedLongTable(
        table_data, colWidths=col_widths, repeatRows=1, group_starts=group_starts,
        splitInRow=1,
    )
    table.setStyle([
        ("FONTNAME", (0, 0), (-1, -1), regular),
        ("FONTNAME", (0, 0), (-1, 0), bold),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_HEADER_FG),
        ("GRID", (0, 0), (-1, -1), 0.5, COLOR_GRID),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F6FB")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ])

    flowables = [Paragraph(spec.get("title", "月度报表"), title_style)]
    chart_spec = spec.get("chart")
    if chart_spec and chart_spec.get("data"):
        flowables.append(ChartFlowable(
            chart_spec["data"],
            title=chart_spec.get("title", "图表"),
            font_name=regular,
        ))
        flowables.append(Spacer(1, 8))
    flowables.append(table)

    return {
        "flowables": flowables,
        "pagesize": _resolve_orientation(spec.get("orientation", "portrait")),
        "font_regular": regular,
        "font_bold": bold,
        "font_embedded": embedded,
        "page_numbers": bool(spec.get("page_numbers", True)),
        "title": spec.get("title", "月度报表"),
        "group_labels": labels,
        "row_ids": [str(r[0]) for r in raw_rows],
    }


def _new_temp_path(prefix: str = "report") -> str:
    fd, path = tempfile.mkstemp(prefix=f"{prefix}-", suffix=".pdf")
    os.close(fd)
    return path


def render_reportpdf(built: "dict | int", path: str | None = None,
                     invariant: bool = False) -> str:
    """把 build 产物渲染为 PDF 文件，返回文件路径。

    传入整数时视为随机种子，自动完成 load → build → render。
    """
    if not isinstance(built, dict):
        built = build_reportpdf(load_reportpdf(int(built)))
    path = path or _new_temp_path()
    page_numbers = built.get("page_numbers", True)

    if page_numbers:
        class _Canvas(InvariantNumberedCanvas if invariant else NumberedCanvas):
            footer_font = built["font_regular"]
            force_invariant = invariant
        canvasmaker = _Canvas
    else:
        class _PlainCanvas(canvas.Canvas):
            force_invariant = invariant

            def __init__(self, *args, **kwargs):
                if not kwargs.get("initialFontName"):
                    kwargs["initialFontName"] = built["font_regular"]
                if self.force_invariant:
                    kwargs["invariant"] = True
                super().__init__(*args, **kwargs)
                if self.force_invariant:
                    self._doc._ID = _FIXED_DOC_ID
        canvasmaker = _PlainCanvas

    doc = SimpleDocTemplate(
        path,
        pagesize=built["pagesize"],
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=16 * mm,
        title=built.get("title", "月度报表"),
        invariant=invariant,
    )
    doc.build(built["flowables"], canvasmaker=canvasmaker)
    return path


# ---------------------------------------------------------------------------
# PDF 检查工具
# ---------------------------------------------------------------------------

def _reader(source: str | bytes) -> PdfReader:
    if isinstance(source, (bytes, bytearray)):
        return PdfReader(io.BytesIO(bytes(source)))
    return PdfReader(source)


def _page_texts(source: str | bytes) -> list[str]:
    reader = _reader(source)
    return [_norm_text(page.extract_text() or "") for page in reader.pages]


def _norm_text(text: str) -> str:
    """归一化提取文本：去除 TTF 双字节编码产生的 NUL 与多余空白。"""
    return "".join(text.replace("\x00", "").split())


def _font_objects(source: str | bytes) -> list[dict]:
    """收集所有页引用到的字体对象（去重）。"""
    reader = _reader(source)
    seen: set[int] = set()
    result: list[dict] = []
    for page in reader.pages:
        resources = page.get("/Resources")
        if not resources:
            continue
        fonts = resources.get_object().get("/Font")
        if not fonts:
            continue
        for indirect in fonts.get_object().values():
            obj = indirect.get_object()
            key = id(obj)
            if key in seen:
                continue
            seen.add(key)
            result.append(obj)
    return result


def validate_reportpdf(source: "str | bytes | int") -> dict:
    """结构校验：可打开、页数、字体嵌入、MediaBox、文本可提取。

    传入整数时视为随机种子，自动渲染一份 PDF 再校验。
    """
    source = _coerce_source(source)
    reader = _reader(source)
    page_count = len(reader.pages)
    fonts = _font_objects(source)
    font_reports = []
    for obj in fonts:
        descriptor = obj.get("/FontDescriptor")
        descriptor_obj = descriptor.get_object() if descriptor else None
        font_file = None
        if descriptor_obj:
            font_file = (
                descriptor_obj.get("/FontFile2")
                or descriptor_obj.get("/FontFile")
                or descriptor_obj.get("/FontFile3")
            )
        base_font = str(obj.get("/BaseFont", ""))
        font_reports.append({
            "base_font": base_font,
            "embedded": font_file is not None,
            "subset": "+" in base_font.split("/")[-1][:7],
        })
    mediaboxes = [[float(x) for x in page.mediabox] for page in reader.pages]
    texts = _page_texts(source)
    return {
        "valid": page_count > 0,
        "pages": page_count,
        "fonts": font_reports,
        "all_embedded": all(f["embedded"] for f in font_reports) if font_reports else False,
        "mediaboxes": mediaboxes,
        "extractable_text_chars": sum(len(t) for t in texts),
    }


def metrics_reportpdf(source: "str | bytes | int") -> dict:
    """采集导出质量指标。

    传入整数时视为随机种子，自动渲染一份 PDF 再采集。
    """
    source = _coerce_source(source)
    if isinstance(source, (bytes, bytearray)):
        raw = bytes(source)
    else:
        with open(source, "rb") as handle:
            raw = handle.read()

    reader = _reader(io.BytesIO(raw))
    texts = [page.extract_text() or "" for page in reader.pages]
    drawings_total = 0
    chart_bboxes: list[list[float]] = []
    doc = pymupdf.open(stream=raw, filetype="pdf")
    try:
        for page in doc:
            drawings = page.get_drawings()
            drawings_total += len(drawings)
            rects = [d["rect"] for d in drawings]
            if rects:
                x0 = min(r.x0 for r in rects)
                y0 = min(r.y0 for r in rects)
                x1 = max(r.x1 for r in rects)
                y1 = max(r.y1 for r in rects)
                chart_bboxes.append([x0, y0, x1, y1])
        page_rects = [[page.rect.x0, page.rect.y0, page.rect.x1, page.rect.y1]
                      for page in doc]
    finally:
        doc.close()

    return {
        "pages": len(reader.pages),
        "file_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "text_chars": sum(len(t) for t in texts),
        "drawing_ops": drawings_total,
        "drawing_bboxes": chart_bboxes,
        "page_rects": page_rects,
    }


def audit_reportpdf(spec: "dict | int | None" = None,
                    source: "str | bytes | None" = None) -> dict:
    """对成品 PDF 跑六项修复点的完整审计，每项给出布尔结论与证据。

    只传一个整数时视为随机种子，自动走完整管线后审计。
    """
    if spec is None:
        spec = load_reportpdf(1)
    if isinstance(spec, int):
        seed = spec
        spec = load_reportpdf(seed)
        if source is None:
            source = _render_spec(spec)
    if source is None:
        source = _render_spec(spec)
    source = _coerce_source(source)
    texts = _page_texts(source)
    reader = _reader(source)
    page_count = len(reader.pages)
    header = [str(cell) for cell in spec.get("header", HEADER)]
    row_ids = [str(row[0]) for row in spec.get("rows", [])]
    labels = merge_widow_groups(spec.get("groups", list(range(len(row_ids)))))

    # 1. 表头按页重复
    header_marker = header[0]
    header_pages = sum(1 for text in texts if header_marker in text)
    header_repeat_ok = page_count == 1 or header_pages == page_count

    # 2. 分页按行高合并：同组行不出现在两个页面，且末页不是孤行
    page_of_row: dict[str, int] = {}
    for row_id in row_ids:
        for page_index, text in enumerate(texts):
            if row_id in text:
                page_of_row[row_id] = page_index
                break
    groups_intact = True
    for group_id in set(labels):
        member_pages = {
            page_of_row[rid]
            for rid, label in zip(row_ids, labels)
            if label == group_id and rid in page_of_row
        }
        if len(member_pages) > 1:
            groups_intact = False
            break
    last_page_rows = sum(1 for rid, page in page_of_row.items() if page == page_count - 1)
    widow_ok = len(row_ids) < 2 or last_page_rows >= 2

    # 3. 字体按子集嵌入（标题里混有 ASCII 数字，只校验其中的 CJK 字符）
    font_checks = validate_reportpdf(source)["fonts"]
    font_embed_ok = bool(font_checks) and all(f["embedded"] for f in font_checks)
    font_subset_ok = all(f["subset"] for f in font_checks)
    cjk_chars = [ch for ch in spec.get("title", "") if ord(ch) > 127]
    extracted_text = "".join(texts)
    cjk_roundtrip = all(ch in extracted_text for ch in cjk_chars)

    # 4. 图表按容器缩放：所有矢量元素都在 MediaBox 内
    raw = source if isinstance(source, (bytes, bytearray)) else None
    chart_scale_ok = True
    bbox_evidence = None
    if spec.get("chart"):
        doc = pymupdf.open(stream=raw, filetype="pdf") if raw else pymupdf.open(source)
        try:
            first = doc[0]
            rects = [d["rect"] for d in first.get_drawings()]
            if rects:
                x0 = min(r.x0 for r in rects)
                y0 = min(r.y0 for r in rects)
                x1 = max(r.x1 for r in rects)
                y1 = max(r.y1 for r in rects)
                bbox_evidence = [x0, y0, x1, y1]
                rect = first.rect
                margin = 2
                chart_scale_ok = (
                    x0 >= rect.x0 - margin and y0 >= rect.y0 - margin
                    and x1 <= rect.x1 + margin and y1 <= rect.y1 + margin
                )
        finally:
            doc.close()

    # 5. 方向按参数生效
    mb = reader.pages[0].mediabox
    width, height = float(mb.width), float(mb.height)
    expected_landscape = spec.get("orientation") == "landscape"
    orientation_ok = (width > height) if expected_landscape else (height >= width)

    # 6. 页码按连续编号：第 i 页必须出现在第 i 页的提取文本中（文本已归一化）。
    page_numbers_found = []
    per_page_match = True
    for page_index, text in enumerate(texts, start=1):
        token = f"第{page_index}页"
        if token in text:
            page_numbers_found.append(token)
        else:
            per_page_match = False
    page_number_ok = (
        not spec.get("page_numbers", True)
        or (len(page_numbers_found) == page_count and per_page_match)
    )

    return {
        "header_repeat": {"ok": header_repeat_ok,
                          "evidence": f"{header_pages}/{page_count} 页含表头"},
        "pagination_height": {"ok": groups_intact and widow_ok,
                              "evidence": {"groups_intact": groups_intact,
                                           "last_page_rows": last_page_rows}},
        "font_embed": {"ok": font_embed_ok and font_subset_ok and cjk_roundtrip,
                       "evidence": font_checks},
        "chart_scale": {"ok": chart_scale_ok, "evidence": bbox_evidence},
        "orientation": {"ok": orientation_ok,
                        "evidence": {"width": width, "height": height,
                                     "expected_landscape": expected_landscape}},
        "page_number": {"ok": page_number_ok,
                        "evidence": page_numbers_found},
    }


# ---------------------------------------------------------------------------
# 六个修复点的专项入口
# ---------------------------------------------------------------------------

def _render_spec(spec: dict, invariant: bool = False) -> str:
    return render_reportpdf(build_reportpdf(spec), invariant=invariant)


def rep_header_repeat(seed: int = 1) -> dict:
    """表头必须在每个分页重复出现。"""
    spec = load_reportpdf(seed)
    path = _render_spec(spec)
    texts = _page_texts(path)
    marker = str(spec["header"][0])
    pages_with_header = [i + 1 for i, text in enumerate(texts) if marker in text]
    return {
        "pages": len(texts),
        "pages_with_header": pages_with_header,
        "ok": len(pages_with_header) == len(texts),
        "path": path,
    }


def rep_pagination_height(seed: int = 1) -> dict:
    """按行高分页：组内不跨页，尾部孤行组合并，末页至少两行。"""
    spec = load_reportpdf(seed)
    path = _render_spec(spec)
    audit = audit_reportpdf(spec, path)
    evidence = audit["pagination_height"]["evidence"]
    return {
        "ok": audit["pagination_height"]["ok"],
        "groups_intact": evidence["groups_intact"],
        "last_page_rows": evidence["last_page_rows"],
        "pages": len(_page_texts(path)),
        "path": path,
    }


def rep_font_embed(seed: int = 1) -> dict:
    """中文字体子集嵌入，中英文都能正确显示且文本可提取。"""
    spec = load_reportpdf(seed)
    path = _render_spec(spec)
    validation = validate_reportpdf(path)
    cjk_chars = [ch for ch in spec["title"] if ord(ch) > 127]
    extracted = "".join(_page_texts(path))
    roundtrip = all(ch in extracted for ch in cjk_chars)
    return {
        "ok": validation["all_embedded"] and all(f["subset"] for f in validation["fonts"])
        and roundtrip,
        "fonts": validation["fonts"],
        "cjk_roundtrip": roundtrip,
        "path": path,
    }


def rep_chart_scale(seed: int = 1) -> dict:
    """图表按容器等比缩放，所有元素落在页面 MediaBox 之内。"""
    spec = load_reportpdf(seed)
    path = _render_spec(spec)
    audit = audit_reportpdf(spec, path)
    return {
        "ok": audit["chart_scale"]["ok"],
        "drawing_bbox": audit["chart_scale"]["evidence"],
        "path": path,
    }


def rep_orientation_param(seed: int = 1) -> dict:
    """orientation 参数必须真正改变页面方向。"""
    portrait_spec = load_reportpdf(seed)
    portrait_spec["orientation"] = "portrait"
    landscape_spec = load_reportpdf(seed)
    landscape_spec["orientation"] = "landscape"

    portrait_path = _render_spec(portrait_spec)
    landscape_path = _render_spec(landscape_spec)

    p_box = validate_reportpdf(portrait_path)["mediaboxes"][0]
    l_box = validate_reportpdf(landscape_path)["mediaboxes"][0]
    p_w, p_h = p_box[2] - p_box[0], p_box[3] - p_box[1]
    l_w, l_h = l_box[2] - l_box[0], l_box[3] - l_box[1]
    return {
        "ok": p_h >= p_w and l_w > l_h,
        "portrait": [p_w, p_h],
        "landscape": [l_w, l_h],
        "paths": {"portrait": portrait_path, "landscape": landscape_path},
    }


def rep_page_number(seed: int = 1) -> dict:
    """页脚连续编号 第1页..第N页，N 等于实际页数。"""
    spec = load_reportpdf(seed)
    path = _render_spec(spec)
    page_count = len(_page_texts(path))
    audit = audit_reportpdf(spec, path)
    return {
        "ok": audit["page_number"]["ok"],
        "pages": page_count,
        "page_numbers": audit["page_number"]["evidence"],
        "path": path,
    }


# ---------------------------------------------------------------------------
# 容错、确定性与重放
# ---------------------------------------------------------------------------

def fallback_reportpdf(spec: "dict | int | None" = None) -> dict:
    """异常输入下的降级导出：非法方向、坏字体路径、空数据都不允许失败。

    传入整数时视为随机种子，传入 None 时使用默认样例。
    """
    if isinstance(spec, int):
        spec = load_reportpdf(spec)
    spec = dict(spec or load_reportpdf(1))
    recovered: list[str] = []

    bad_orientation = spec.get("orientation") not in ("portrait", "landscape")
    if bad_orientation:
        recovered.append("invalid_orientation->portrait")
        spec["orientation"] = "portrait"

    # 故意指定一个不存在的字体路径，验证回退链。
    regular, bold, embedded = ensure_fonts(
        preferred_regular="/nonexistent/broken-font.ttf",
    )
    if not embedded or regular == CID_FALLBACK:
        recovered.append("font_fallback_chain")
    else:
        recovered.append("preferred_font_missing->bundled")

    if not spec.get("rows"):
        recovered.append("empty_rows->header_only")
        spec["rows"] = []
        spec["groups"] = []
        spec["chart"] = None

    built = build_reportpdf(spec, font_path="/nonexistent/broken-font.ttf")
    path = render_reportpdf(built)
    validation = validate_reportpdf(path)
    return {
        "ok": validation["valid"],
        "recovered": recovered,
        "pages": validation["pages"],
        "path": path,
    }


def determinism_reportpdf(seed: int = 1) -> dict:
    """同一规格两次渲染必须字节级一致（invariant 模式）。"""
    spec = load_reportpdf(seed)
    path_a = _render_spec(spec, invariant=True)
    path_b = _render_spec(spec, invariant=True)
    with open(path_a, "rb") as handle:
        bytes_a = handle.read()
    with open(path_b, "rb") as handle:
        bytes_b = handle.read()
    hash_a = hashlib.sha256(bytes_a).hexdigest()
    hash_b = hashlib.sha256(bytes_b).hexdigest()
    return {
        "ok": hash_a == hash_b,
        "sha256_a": hash_a,
        "sha256_b": hash_b,
        "paths": [path_a, path_b],
    }


def replay_reportpdf(seed: int = 1) -> dict:
    """完整重放 load → build → render 两轮，产物同哈希、同指标、均通过审计。"""
    runs = []
    for _ in range(2):
        spec = load_reportpdf(seed)
        built = build_reportpdf(spec)
        path = render_reportpdf(built, invariant=True)
        audit = audit_reportpdf(spec, path)
        metrics = metrics_reportpdf(path)
        runs.append({
            "path": path,
            "sha256": metrics["sha256"],
            "metrics": metrics,
            "audit_all_ok": all(item["ok"] for item in audit.values()),
            "audit": audit,
        })
    first, second = runs
    return {
        "ok": (
            first["sha256"] == second["sha256"]
            and first["audit_all_ok"]
            and second["audit_all_ok"]
            and first["metrics"]["pages"] == second["metrics"]["pages"]
        ),
        "runs": runs,
    }
