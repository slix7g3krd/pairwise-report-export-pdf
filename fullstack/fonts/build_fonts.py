#!/usr/bin/env python3
"""构建随包分发的中文字体子集（开发期工具，非运行时依赖）。

背景：reportlab 自带的 TTF 动态子集化把 cmap 写成 format 6（256 项、按
Unicode 低字节索引），CJK 码位会相互碰撞，导致部分汉字（如「年/月/报/表」）
在 PDF 里显示为方块。这里改用 fontTools 预子集化，生成标准 cmap format 4，
再交给 reportlab 嵌入，从根本上消除碰撞。

用法：
    python fullstack/fonts/build_fonts.py [--source /path/NotoSansSC-VF.ttf]

输出：
    fullstack/fonts/ReportCN-Regular.ttf
    fullstack/fonts/ReportCN-Bold.ttf
"""

from __future__ import annotations

import argparse
import io
import os
import sys

from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

HERE = os.path.dirname(os.path.abspath(__file__))

# 报表运行时实际需要的 CJK 字符集合（load_reportpdf 的标题/表头/科目/图表/页脚）。
# 同时保留常见标点与全角字符，方便后续小幅扩展文案而无需重建字体。
CJK_REPERTOIRE = (
    "一三专业主二产人件价企会估保债值兑入公共准减出分利券力办加务助印原发可号"
    "各合名员咨售商固图场坏基增处备外存季定审客展工差市年广府度待律得息成户所"
    "手技投折护报担招捐损授推支收政料旅旧月服期本术权材汇法流渠物理用申益目研"
    "科称税第管红约经续维编置耗股花营薪融行补表誉计许设评试询请财账货费资赠跌"
    "软违道酬金银销附页验"
)
# ASCII 可打印字符 + 常用全角/中文标点。
ASCII_REPERTOIRE = "".join(chr(c) for c in range(0x20, 0x7F))
PUNCT_REPERTOIRE = "　、。，；：？！…—·（）《》【】“”‘’％/+-"

WEIGHTS = {
    "ReportCN-Regular.ttf": 400,
    "ReportCN-Bold.ttf": 700,
}

# 字重对应的名称表（family / subfamily / PostScript 名）。
WEIGHT_NAMES = {
    400: ("ReportCN", "Regular", "ReportCN-Regular"),
    700: ("ReportCN", "Bold", "ReportCN-Bold"),
}


def _rewrite_names(font: TTFont, weight: float) -> None:
    """把可变字体实例残留的名称表改写为 ReportCN 静态字族名称。"""
    family, subfamily, postscript = WEIGHT_NAMES[weight]
    table = font["name"]
    # nameID: 1 family, 2 subfamily, 4 full, 6 postscript, 16 typo family,
    # 17 typo subfamily。
    mapping = {1: family, 2: subfamily, 4: f"{family} {subfamily}",
               6: postscript, 16: family, 17: subfamily}
    for name_id, value in mapping.items():
        table.setName(value, name_id, 3, 1, 0x409)  # Windows / English
        table.setName(value, name_id, 1, 0, 0)      # Mac / English
    if "OS/2" in font:
        font["OS/2"].usWeightClass = int(weight)
    if "fvar" in font:
        # 静态化后移除可变轴相关表，避免被当作可变字体。
        for tag in ("fvar", "gvar", "STAT", "avar", "MVAR", "HVAR", "VVAR"):
            if tag in font:
                del font[tag]


def build(source: str, out_name: str, weight: float) -> str:
    font = TTFont(source, fontNumber=0, recalcBBoxes=False)
    if "fvar" in font:
        instantiateVariableFont(font, {"wght": weight}, inplace=True)

    options = Options()
    options.layout_features = ["*"]
    options.notdef_outline = True
    options.recalc_bounds = True
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    options.drop_tables += ["DSIG"]

    subsetter = Subsetter(options=options)
    subsetter.populate(text=CJK_REPERTOIRE + ASCII_REPERTOIRE + PUNCT_REPERTOIRE)
    subsetter.subset(font)
    _rewrite_names(font, weight)

    out_path = os.path.join(HERE, out_name)
    buf = io.BytesIO()
    font.save(buf)
    with open(out_path, "wb") as handle:
        handle.write(buf.getvalue())
    return out_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        default="/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf",
        help="可变字体源文件（含 wght 轴）",
    )
    args = parser.parse_args()
    if not os.path.exists(args.source):
        print(f"源字体不存在: {args.source}", file=sys.stderr)
        return 1

    for out_name, weight in WEIGHTS.items():
        path = build(args.source, out_name, weight)
        print(f"wrote {path} ({os.path.getsize(path) // 1024} KB, weight={weight})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
