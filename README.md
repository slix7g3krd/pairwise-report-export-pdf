# pairwise-report-export-pdf

## 领域

应用开发

## 主题

报表导出 PDF 分页

## 说明

月度报表导出 PDF，覆盖六个修复点（均有专项入口与 `audit_reportpdf` 统一审计）：

| 修复点 | 入口 | 实现方式 |
| --- | --- | --- |
| 表头按页重复 | `rep_header_repeat` | `GroupedLongTable(repeatRows=1)`，分页自动重绘表头 |
| 分页按行高合并 | `rep_pagination_height` | 只在分组边界分页，组内不跨页；`merge_widow_groups` 合并尾部孤行组 |
| 字体按子集嵌入 | `rep_font_embed` | fontTools 预子集化 TTF（cmap format 4），reportlab 子集嵌入，含回退链 |
| 图表按容器缩放 | `rep_chart_scale` | `ChartFlowable.wrap` 取容器尺寸，`draw` 等比缩放，元素不超出 MediaBox |
| 方向按参数生效 | `rep_orientation_param` | `orientation` 选择 A4 纵向/横向，写入页面 MediaBox |
| 页码按连续编号 | `rep_page_number` | `NumberedCanvas` 保存时统一绘制“第 X 页 / 共 Y 页” |

另有管线函数 `load_reportpdf / build_reportpdf / render_reportpdf /
validate_reportpdf / metrics_reportpdf / audit_reportpdf`，以及工程化能力
`fallback_reportpdf`（异常降级）、`determinism_reportpdf`（字节级确定性）、
`replay_reportpdf`（全链路重放）。

## 中文字体

`fullstack/fonts/` 内的 `ReportCN-Regular.ttf`、`ReportCN-Bold.ttf` 是用
`build_fonts.py` 从 Noto Sans SC 可变字体实例化并预子集化生成的静态字体（约 110KB/个）。

> 为什么需要预子集化：reportlab 的 TTF 动态子集把 cmap 写成 format 6（256 项、
> 按 Unicode 低字节索引），CJK 码位相互碰撞，会让「年/月/报/表」等字显示成方块。
> fontTools 生成标准 cmap format 4 后再交给 reportlab 嵌入即可规避。

字体找不到时按「显式路径 → 随包字体 → 系统 CJK 字体 → CID（STSong-Light）」回退，
CID 兜底只保证中文可见、不嵌入，审计会如实标记 `embedded=False`。

## 目录

- `fullstack/__init__.py`
- `fullstack/reportpdf.py`：15 个入口函数的完整实现
- `fullstack/fonts/`：随包子集字体与字体构建脚本 `build_fonts.py`
- `tests/test_reportpdf.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`
- `pytest.ini`：限定测试收集范围到 `tests/`

## 运行

```bash
pip install -r requirements.txt
python -m pytest -q
```

初始状态：15 个用例全部失败；实现后 15 个用例全部通过。
