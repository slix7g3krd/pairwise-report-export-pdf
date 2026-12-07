# pairwise-report-export-pdf

## 领域

应用开发

## 主题

报表导出 PDF 分页

## 说明

表头按页重复、字体按嵌入、方向按参数。

## 目录

- `fullstack/__init__.py`
- `fullstack/reportpdf.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_reportpdf.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
