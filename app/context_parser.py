from __future__ import annotations

"""会前背景资料与专有名词多格式解析器（v2.1.1）。

支持格式：
- 文档 / 文本：.txt、.md、.docx（含正文、表格、内嵌图片扫描）
- 演示文稿：.pptx（含标题、文本框、表格、备注、内嵌图片扫描）
- 表格：.xlsx（含公式原文与安全求值 + 关键公式清单）、.csv
- PDF：.pdf（文本提取 + 内嵌图片扫描 + 低文本扫描页 150 DPI 整页渲染识别）
- 独立图片：.png、.jpg、.jpeg、.webp、.bmp

旧格式声明：
- .doc / .ppt / .xls 请先在 Office / WPS 中「另存为」.docx / .pptx / .xlsx 再导入，
  以确保公式原文与内嵌图片能够完整、可靠地解析。

三大保留 API 接口视觉/文本解析说明：
- Google Gemini：原生支持（gemini-helium + types.Part.from_bytes），单 Key 完整支持。
- 阿里云百炼 Qwen：原生支持（qwen3-vl-plus + qwen-plus，兼容模式 image_url Base64，直连免代理），单 Key 完整支持。
- 字节跳动 豆包：语音 Key（openspeech）与火山方舟 Ark 密钥独立；先尝试方舟视觉模型，
  若返回 HTTP 401/403/404 则自动回退至已填的 Gemini 或阿里云百炼 Key；
  无备选 Key 时仍保留本地抽取的文本/表格/公式，并对图片部分给出清晰中文提醒。
"""

import base64
import csv
import hashlib
import io
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from app.config import AppConfig

CONTEXT_MAX_CHARS = 8000
CONTEXT_REALTIME_OPTIMAL_CHARS = 5000

LEGACY_OFFICE_FORMATS: dict[str, str] = {
    ".doc": ".docx",
    ".ppt": ".pptx",
    ".xls": ".xlsx",
}
IMAGE_EXTENSIONS: set[str] = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SUPPORTED_EXTENSIONS: set[str] = {
    ".txt",
    ".md",
    ".csv",
    ".xlsx",
    ".docx",
    ".pptx",
    ".pdf",
} | IMAGE_EXTENSIONS

MAX_PDF_PAGES = 20
MAX_IMAGES_PER_FILE = 12
MAX_IMAGE_EDGE = 1600
MIN_IMAGE_DIM = 48
MIN_IMAGE_BYTES = 1500
MAX_XLSX_ROWS = 500
MAX_XLSX_COLS = 40
MAX_FORMULAS_SUMMARY = 60
VISION_BATCH_SIZE = 4


class LegacyOfficeFormatError(ValueError):
    """用户导入旧版 Office 二进制格式（.doc / .ppt / .xls）时抛出的友好提示异常。"""

    def __init__(self, ext: str, target_ext: str):
        self.ext = ext
        self.target_ext = target_ext
        reason_map = {
            ".xls": "旧版 .xls 二进制格式无法可靠读取 Excel 公式原文，也容易丢失现代函数元数据",
            ".doc": "旧版 .doc 二进制格式无法可靠扫描内嵌图片与复杂版式",
            ".ppt": "旧版 .ppt 二进制格式无法可靠扫描内嵌图片、备注与表格版式",
        }
        reason = reason_map.get(ext, f"旧版 {ext} 二进制格式不支持直接解析")
        super().__init__(
            f"暂不支持直接导入旧版格式「{ext}」。\n"
            f"原因：{reason}。\n"
            f"解决方法：请先用 Microsoft Office 或 WPS 打开该文件，选择「文件 → 另存为」为新版「{target_ext}」格式后再导入，即可完整保留公式与高清内嵌图片。"
        )


@dataclass
class ExtractedImage:
    label: str
    data: bytes
    mime_type: str = "image/jpeg"


@dataclass
class ContextParseResult:
    text: str
    suggested_glossary: str = ""
    source_format: str = ""
    char_count: int = 0
    over_limit: bool = False
    llm_used: bool = False
    llm_provider: str = ""
    images_found: int = 0
    images_parsed: int = 0
    formulas_found: int = 0
    warnings: list[str] = field(default_factory=list)


def _read_text_with_fallback(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def _normalize_image_bytes(raw: bytes, *, skip_small: bool = True) -> tuple[bytes, str] | None:
    """将任意支持的图片格式归一化为 RGB JPEG，兼容三大 API 视觉接口。"""
    if not raw:
        return None
    if skip_small and len(raw) < MIN_IMAGE_BYTES:
        return None
    try:
        from PIL import Image, ImageOps
    except Exception as exc:
        raise RuntimeError(
            "缺少 Pillow 组件，无法处理图片。请重新运行 start.bat 安装依赖或执行 pip install Pillow。"
        ) from exc

    try:
        with Image.open(io.BytesIO(raw)) as img:
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            if skip_small and (w < MIN_IMAGE_DIM or h < MIN_IMAGE_DIM):
                return None
            if max(w, h) > MAX_IMAGE_EDGE:
                scale = MAX_IMAGE_EDGE / float(max(w, h))
                nw = max(1, int(round(w * scale)))
                nh = max(1, int(round(h * scale)))
                resampling = getattr(Image, "Resampling", Image).LANCZOS
                img = img.resize((nw, nh), resampling)
            if img.mode in ("RGBA", "LA", "PA") or (
                img.mode == "P" and "transparency" in img.info
            ):
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85, optimize=True)
            return buf.getvalue(), "image/jpeg"
    except Exception:
        return None


def _table_to_markdown(rows: list[list[str]]) -> str:
    clean_rows = [[(c or "").replace("\r", " ").replace("\n", " ").strip() for c in r] for r in rows]
    clean_rows = [r for r in clean_rows if any(r)]
    if not clean_rows:
        return ""
    max_cols = max(len(r) for r in clean_rows)
    padded = [r + [""] * (max_cols - len(r)) for r in clean_rows]
    lines = ["| " + " | ".join(padded[0]) + " |"]
    lines.append("| " + " | ".join(["---"] * max_cols) + " |")
    for r in padded[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _extract_csv(path: Path) -> tuple[str, list[str]]:
    raw = _read_text_with_fallback(path)
    warnings: list[str] = []
    reader = csv.reader(io.StringIO(raw))
    rows: list[list[str]] = []
    truncated = False
    for idx, row in enumerate(reader):
        if idx >= MAX_XLSX_ROWS:
            truncated = True
            break
        rows.append(row[:MAX_XLSX_COLS])
    if truncated:
        warnings.append(f"CSV 行数较多，仅抽取前 {MAX_XLSX_ROWS} 行。")
    md = _table_to_markdown(rows)
    return (f"### CSV 表格（{path.name}）\n{md}" if md else ""), warnings


# ---------------------------------------------------------------------------
# 安全无 eval() 的轻量 Excel 公式求值器
# ---------------------------------------------------------------------------

_COL_RE = re.compile(r"^[A-Za-z]+$")
_CELL_REF_RE = re.compile(
    r"(?:(?:'([^']+)'|([A-Za-z0-9_\u4e00-\u9fff]+))!)?\$?([A-Za-z]+)\$?(\d+)"
)
_RANGE_REF_RE = re.compile(
    r"(?:(?:'([^']+)'|([A-Za-z0-9_\u4e00-\u9fff]+))!)?\$?([A-Za-z]+)\$?(\d+):\$?([A-Za-z]+)\$?(\d+)"
)


def _col_to_index(col: str) -> int:
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def _index_to_col(idx: int) -> str:
    out = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _to_number(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s:
        return None
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return None
    try:
        return float(s)
    except ValueError:
        return None


def _fmt_number(val: Any) -> str:
    if isinstance(val, float):
        if val.is_integer():
            return str(int(val))
        return f"{val:.4f}".rstrip("0").rstrip(".")
    return str(val)


def _split_top_level_args(expr: str) -> list[str]:
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == '"':
            if in_str and i + 1 < len(expr) and expr[i + 1] == '"':
                cur.append('""')
                i += 2
                continue
            in_str = not in_str
            cur.append(ch)
        elif not in_str:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "," and depth == 0:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    if cur or args:
        args.append("".join(cur).strip())
    return args


def _eval_excel_formula(
    formula: str,
    sheet_name: str,
    wb_formulas: Any,
    wb_values: Any,
    *,
    _depth: int = 0,
    _visiting: set[tuple[str, int, int]] | None = None,
) -> Any:
    """安全的递归下降 Excel 公式求值器（严禁使用 eval）。"""
    if _depth > 10:
        return None
    if _visiting is None:
        _visiting = set()
    expr = formula.strip()
    if expr.startswith("="):
        expr = expr[1:].strip()
    if not expr:
        return None

    def get_cell(sn: str, col_s: str, row_s: str) -> Any:
        target = sn if sn in wb_formulas.sheetnames else sheet_name
        ws_f = wb_formulas[target]
        ws_v = wb_values[target]
        ci = _col_to_index(col_s)
        ri = int(row_s)
        key = (target, ri, ci)
        if key in _visiting:
            return None
        cached = ws_v.cell(ri, ci).value
        if cached is not None:
            return cached
        raw = ws_f.cell(ri, ci).value
        if isinstance(raw, str) and raw.startswith("="):
            _visiting.add(key)
            try:
                return _eval_excel_formula(
                    raw, target, wb_formulas, wb_values, _depth=_depth + 1, _visiting=_visiting
                )
            finally:
                _visiting.discard(key)
        return raw

    def get_range(sn: str, c1: str, r1: str, c2: str, r2: str) -> list[Any]:
        target = sn if sn in wb_formulas.sheetnames else sheet_name
        ci1, ci2 = _col_to_index(c1), _col_to_index(c2)
        ri1, ri2 = int(r1), int(r2)
        if ci1 > ci2:
            ci1, ci2 = ci2, ci1
        if ri1 > ri2:
            ri1, ri2 = ri2, ri1
        if (ri2 - ri1 + 1) * (ci2 - ci1 + 1) > 2000:
            return []
        vals: list[Any] = []
        for rr in range(ri1, ri2 + 1):
            for cc in range(ci1, ci2 + 1):
                vals.append(get_cell(target, _index_to_col(cc), str(rr)))
        return vals

    def eval_list(arg_str: str) -> list[Any]:
        items: list[Any] = []
        for part in _split_top_level_args(arg_str):
            if not part:
                continue
            rm = _RANGE_REF_RE.fullmatch(part)
            if rm:
                sn = rm.group(1) or rm.group(2) or sheet_name
                items.extend(get_range(sn, rm.group(3), rm.group(4), rm.group(5), rm.group(6)))
            else:
                items.append(eval_expr(part))
        return items

    def eval_func(fname: str, arg_str: str) -> Any:
        fn = fname.upper()
        if fn == "SUM":
            nums = [n for x in eval_list(arg_str) if (n := _to_number(x)) is not None]
            return sum(nums)
        if fn in ("AVERAGE", "AVG"):
            nums = [n for x in eval_list(arg_str) if (n := _to_number(x)) is not None]
            return (sum(nums) / len(nums)) if nums else None
        if fn == "MIN":
            nums = [n for x in eval_list(arg_str) if (n := _to_number(x)) is not None]
            return min(nums) if nums else None
        if fn == "MAX":
            nums = [n for x in eval_list(arg_str) if (n := _to_number(x)) is not None]
            return max(nums) if nums else None
        if fn == "COUNT":
            return sum(1 for x in eval_list(arg_str) if _to_number(x) is not None)
        if fn == "COUNTA":
            return sum(1 for x in eval_list(arg_str) if x is not None and str(x).strip() != "")
        if fn == "ABS":
            args = _split_top_level_args(arg_str)
            if len(args) != 1:
                return None
            n = _to_number(eval_expr(args[0]))
            return abs(n) if n is not None else None
        if fn == "ROUND":
            args = _split_top_level_args(arg_str)
            if not (1 <= len(args) <= 2):
                return None
            n = _to_number(eval_expr(args[0]))
            if n is None:
                return None
            nd = int(_to_number(eval_expr(args[1])) or 0) if len(args) == 2 else 0
            return round(n, nd)
        if fn == "IF":
            args = _split_top_level_args(arg_str)
            if len(args) < 2:
                return None
            cond = eval_expr(args[0])
            truthy = bool(cond) if isinstance(cond, bool) else (_to_number(cond) not in (None, 0.0))
            if truthy:
                return eval_expr(args[1])
            return eval_expr(args[2]) if len(args) >= 3 else False
        return None

    def eval_expr(s: str) -> Any:
        s = s.strip()
        if not s:
            return None
        # 去除最外层成对括号
        while s.startswith("(") and s.endswith(")"):
            depth = 0
            wraps = True
            in_q = False
            for idx, ch in enumerate(s):
                if ch == '"':
                    in_q = not in_q
                elif not in_q:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0 and idx < len(s) - 1:
                            wraps = False
                            break
            if wraps and depth == 0:
                s = s[1:-1].strip()
            else:
                break
        if not s:
            return None

        # 字符串字面量
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            inner = s[1:-1]
            # 确认中间没有未转义引号
            if '"' not in inner.replace('""', ""):
                return inner.replace('""', '"')

        # 布尔字面量
        if s.upper() == "TRUE":
            return True
        if s.upper() == "FALSE":
            return False

        # 比较运算符（最低优先级）
        for op in ("<>", "<=", ">=", "=", "<", ">"):
            depth = 0
            in_q = False
            i = 0
            while i <= len(s) - len(op):
                ch = s[i]
                if ch == '"':
                    in_q = not in_q
                elif not in_q:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                    elif depth == 0 and s[i : i + len(op)] == op:
                        left_s, right_s = s[:i].strip(), s[i + len(op) :].strip()
                        if left_s and right_s and left_s[-1] not in "<>=" and right_s[0] not in "<>=":
                            lv, rv = eval_expr(left_s), eval_expr(right_s)
                            ln, rn = _to_number(lv), _to_number(rv)
                            if ln is not None and rn is not None:
                                lv, rv = ln, rn
                            elif isinstance(lv, str) and isinstance(rv, str):
                                lv, rv = lv.lower(), rv.lower()
                            try:
                                if op == "=":
                                    return lv == rv
                                if op == "<>":
                                    return lv != rv
                                if op == "<":
                                    return lv < rv  # type: ignore[operator]
                                if op == ">":
                                    return lv > rv  # type: ignore[operator]
                                if op == "<=":
                                    return lv <= rv  # type: ignore[operator]
                                if op == ">=":
                                    return lv >= rv  # type: ignore[operator]
                            except TypeError:
                                return False
                i += 1

        # 加减（从右向左扫以保证左结合）
        depth = 0
        in_q = False
        for i in range(len(s) - 1, 0, -1):
            ch = s[i]
            if ch == '"':
                in_q = not in_q
            elif not in_q:
                if ch == ")":
                    depth += 1
                elif ch == "(":
                    depth -= 1
                elif depth == 0 and ch in "+-":
                    prev = s[:i].rstrip()
                    if not prev or prev[-1] in "+-*/^,(<>=&":
                        continue
                    ln = _to_number(eval_expr(s[:i]))
                    rn = _to_number(eval_expr(s[i + 1 :]))
                    if ln is None or rn is None:
                        return None
                    return (ln + rn) if ch == "+" else (ln - rn)

        # 乘除（从右向左扫）
        depth = 0
        in_q = False
        for i in range(len(s) - 1, 0, -1):
            ch = s[i]
            if ch == '"':
                in_q = not in_q
            elif not in_q:
                if ch == ")":
                    depth += 1
                elif ch == "(":
                    depth -= 1
                elif depth == 0 and ch in "*/":
                    ln = _to_number(eval_expr(s[:i]))
                    rn = _to_number(eval_expr(s[i + 1 :]))
                    if ln is None or rn is None:
                        return None
                    if ch == "/":
                        return None if rn == 0 else (ln / rn)
                    return ln * rn

        # 一元正负号
        if s[0] in "+-":
            n = _to_number(eval_expr(s[1:]))
            if n is None:
                return None
            return -n if s[0] == "-" else n

        # 百分比后缀
        if s.endswith("%"):
            n = _to_number(eval_expr(s[:-1]))
            return (n / 100.0) if n is not None else None

        # 函数调用
        fm = re.fullmatch(r"([A-Za-z][A-Za-z0-9_.]*)\((.*)\)", s, re.DOTALL)
        if fm:
            return eval_func(fm.group(1), fm.group(2))

        # 单元格引用
        cm = _CELL_REF_RE.fullmatch(s)
        if cm:
            sn = cm.group(1) or cm.group(2) or sheet_name
            return get_cell(sn, cm.group(3), cm.group(4))

        # 纯数字
        return _to_number(s)

    return eval_expr(expr)


def _extract_xlsx(path: Path) -> tuple[str, int, list[str]]:
    try:
        import openpyxl
    except Exception as exc:
        raise RuntimeError(
            "缺少 openpyxl 组件，无法读取 Excel 文件。请重新运行 start.bat 安装依赖或执行 pip install openpyxl。"
        ) from exc

    wb_f = openpyxl.load_workbook(str(path), data_only=False)
    wb_v = openpyxl.load_workbook(str(path), data_only=True)
    sections: list[str] = []
    warnings: list[str] = []
    total_formulas = 0

    try:
        for sname in wb_f.sheetnames:
            ws_f = wb_f[sname]
            ws_v = wb_v[sname]
            max_r = min(ws_f.max_row or 0, MAX_XLSX_ROWS)
            max_c = min(ws_f.max_column or 0, MAX_XLSX_COLS)
            if (ws_f.max_row or 0) > MAX_XLSX_ROWS or (ws_f.max_column or 0) > MAX_XLSX_COLS:
                warnings.append(
                    f"工作表「{sname}」尺寸较大，仅抽取前 {MAX_XLSX_ROWS} 行 × {MAX_XLSX_COLS} 列。"
                )
            rows: list[list[str]] = []
            sheet_formulas: list[str] = []
            for r in range(1, max_r + 1):
                row_vals: list[str] = []
                for c in range(1, max_c + 1):
                    fval = ws_f.cell(r, c).value
                    vval = ws_v.cell(r, c).value
                    if isinstance(fval, str) and fval.startswith("="):
                        total_formulas += 1
                        coord = f"{_index_to_col(c)}{r}"
                        if vval is not None:
                            disp = f"{_fmt_number(vval)} [公式: {fval}]"
                            if len(sheet_formulas) < MAX_FORMULAS_SUMMARY:
                                sheet_formulas.append(f"- {coord}: {fval} => {_fmt_number(vval)}")
                        else:
                            computed = _eval_excel_formula(fval, sname, wb_f, wb_v)
                            if computed is not None:
                                disp = f"{_fmt_number(computed)}(自动计算) [公式: {fval}]"
                                if len(sheet_formulas) < MAX_FORMULAS_SUMMARY:
                                    sheet_formulas.append(
                                        f"- {coord}: {fval} => {_fmt_number(computed)}（自动计算）"
                                    )
                            else:
                                disp = f"[公式: {fval}（未缓存计算结果）]"
                                if len(sheet_formulas) < MAX_FORMULAS_SUMMARY:
                                    sheet_formulas.append(f"- {coord}: {fval}（未缓存计算结果）")
                        row_vals.append(disp)
                    elif fval is None:
                        row_vals.append("")
                    else:
                        row_vals.append(_fmt_number(fval))
                if any(cell.strip() for cell in row_vals):
                    rows.append(row_vals)
            if not rows and not sheet_formulas:
                continue
            part = [f"### 工作表：{sname}"]
            if rows:
                part.append(_table_to_markdown(rows))
            if sheet_formulas:
                part.append("【关键公式清单】\n" + "\n".join(sheet_formulas))
            sections.append("\n\n".join(part))
    finally:
        wb_f.close()
        wb_v.close()

    return "\n\n".join(sections), total_formulas, warnings


def _extract_docx(path: Path) -> tuple[str, list[ExtractedImage], list[str]]:
    from docx import Document
    from docx.oxml.ns import qn

    doc = Document(str(path))
    parts: list[str] = []
    warnings: list[str] = []

    for para in doc.paragraphs:
        t = para.text.strip()
        if t:
            parts.append(t)
    for table in doc.tables:
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        md = _table_to_markdown(rows)
        if md:
            parts.append(md)

    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()
    img_skipped_limit = 0

    def add_raw_image(raw: bytes, label: str) -> None:
        nonlocal img_skipped_limit
        if len(images) >= MAX_IMAGES_PER_FILE:
            img_skipped_limit += 1
            return
        norm = _normalize_image_bytes(raw, skip_small=True)
        if norm is None:
            return
        data, mime = norm
        h = hashlib.sha1(data).hexdigest()
        if h in seen_hashes:
            return
        seen_hashes.add(h)
        images.append(ExtractedImage(label=label, data=data, mime_type=mime))

    # 1. 按文档 XML 引用顺序扫描内嵌图片（a:blip 与旧版 v:imagedata）
    seen_rids: set[str] = set()
    rel_map = doc.part.rels
    body_el = doc.element.body
    if body_el is not None:
        for blip in body_el.iter(qn("a:blip")):
            rid = blip.get(qn("r:embed")) or blip.get(qn("r:link"))
            if rid and rid not in seen_rids and rid in rel_map:
                seen_rids.add(rid)
                try:
                    tp = rel_map[rid].target_part
                    ct = str(getattr(tp, "content_type", "") or "").lower()
                    if ct.startswith("image/"):
                        add_raw_image(tp.blob, f"Word 内嵌图片 {len(images) + 1}")
                except Exception:
                    continue
        v_imagedata = "{urn:schemas-microsoft-com:vml}imagedata"
        r_id_attr = qn("r:id")
        for vimg in body_el.iter(v_imagedata):
            rid = vimg.get(r_id_attr)
            if rid and rid not in seen_rids and rid in rel_map:
                seen_rids.add(rid)
                try:
                    tp = rel_map[rid].target_part
                    ct = str(getattr(tp, "content_type", "") or "").lower()
                    if ct.startswith("image/"):
                        add_raw_image(tp.blob, f"Word 内嵌图片 {len(images) + 1}")
                except Exception:
                    continue

    # 2. 兜底扫描 doc.part.related_parts（如页眉/页脚/未走 body XML 的图片）
    for rel in rel_map.values():
        if rel.rId in seen_rids:
            continue
        try:
            tp = rel.target_part
            ct = str(getattr(tp, "content_type", "") or "").lower()
            if ct.startswith("image/"):
                add_raw_image(tp.blob, f"Word 图片 {len(images) + 1}")
        except Exception:
            continue

    if img_skipped_limit > 0:
        warnings.append(f"Word 中图片较多，仅扫描前 {MAX_IMAGES_PER_FILE} 张有效图片。")

    return "\n\n".join(parts), images, warnings


def _extract_pptx(path: Path) -> tuple[str, list[ExtractedImage], list[str]]:
    try:
        from pptx import Presentation
    except Exception as exc:
        raise RuntimeError(
            "缺少 python-pptx 组件，无法读取 PPT 文件。请重新运行 start.bat 安装依赖或执行 pip install python-pptx。"
        ) from exc

    prs = Presentation(str(path))
    slides_text: list[str] = []
    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()
    warnings: list[str] = []
    img_skipped_limit = 0

    def walk_shapes(shapes: Any, slide_idx: int, lines: list[str]) -> None:
        nonlocal img_skipped_limit
        for shape in shapes:
            if getattr(shape, "has_text_frame", False):
                t = (shape.text_frame.text or "").strip()
                if t:
                    lines.append(t)
            if getattr(shape, "has_table", False):
                rows = [[c.text.strip() for c in r.cells] for r in shape.table.rows]
                md = _table_to_markdown(rows)
                if md:
                    lines.append(md)
            if getattr(shape, "shape_type", None) == 13:  # MSO_SHAPE_TYPE.PICTURE
                try:
                    raw = shape.image.blob
                    if len(images) >= MAX_IMAGES_PER_FILE:
                        img_skipped_limit += 1
                    else:
                        norm = _normalize_image_bytes(raw, skip_small=True)
                        if norm is not None:
                            data, mime = norm
                            h = hashlib.sha1(data).hexdigest()
                            if h not in seen_hashes:
                                seen_hashes.add(h)
                                images.append(
                                    ExtractedImage(
                                        label=f"PPT 第 {slide_idx} 页图片 {len(images) + 1}",
                                        data=data,
                                        mime_type=mime,
                                    )
                                )
                except Exception:
                    pass
            # 递归处理组合图形（GroupShape）
            if hasattr(shape, "shapes"):
                try:
                    walk_shapes(shape.shapes, slide_idx, lines)
                except Exception:
                    pass

    for idx, slide in enumerate(prs.slides, start=1):
        lines: list[str] = []
        walk_shapes(slide.shapes, idx, lines)
        try:
            notes_slide = slide.notes_slide
            if notes_slide and notes_slide.notes_text_frame:
                nt = (notes_slide.notes_text_frame.text or "").strip()
                if nt:
                    lines.append(f"演讲者备注：{nt}")
        except Exception:
            pass
        if lines:
            slides_text.append(f"### 第 {idx} 页\n" + "\n".join(lines))

    if img_skipped_limit > 0:
        warnings.append(f"PPT 中图片较多，仅扫描前 {MAX_IMAGES_PER_FILE} 张有效图片。")

    return "\n\n".join(slides_text), images, warnings


def _extract_pdf(path: Path) -> tuple[str, list[ExtractedImage], list[str]]:
    try:
        import pymupdf
    except Exception as exc:
        raise RuntimeError(
            "缺少 pymupdf 组件，无法读取 PDF 文件。请重新运行 start.bat 安装依赖或执行 pip install pymupdf。"
        ) from exc

    doc = pymupdf.open(str(path))
    pages_text: list[str] = []
    images: list[ExtractedImage] = []
    seen_xrefs: set[int] = set()
    seen_hashes: set[str] = set()
    warnings: list[str] = []
    img_skipped_limit = 0

    try:
        total_pages = len(doc)
        if total_pages > MAX_PDF_PAGES:
            warnings.append(f"PDF 共 {total_pages} 页，仅解析前 {MAX_PDF_PAGES} 页。")
        for pno in range(min(total_pages, MAX_PDF_PAGES)):
            page = doc[pno]
            txt = (page.get_text("text") or "").strip()
            page_imgs = page.get_images(full=True)
            has_drawings = False
            if len(txt) < 40 and not page_imgs:
                try:
                    has_drawings = bool(page.get_drawings())
                except Exception:
                    has_drawings = False

            if len(txt) < 40 and (page_imgs or has_drawings):
                # 扫描页或纯图页：按 150 DPI 整页渲染交视觉大模型识别
                if len(images) >= MAX_IMAGES_PER_FILE:
                    img_skipped_limit += 1
                else:
                    pix = page.get_pixmap(dpi=150)
                    norm = _normalize_image_bytes(pix.tobytes("png"), skip_small=False)
                    if norm is not None:
                        data, mime = norm
                        h = hashlib.sha1(data).hexdigest()
                        if h not in seen_hashes:
                            seen_hashes.add(h)
                            images.append(
                                ExtractedImage(
                                    label=f"PDF 第 {pno + 1} 页（扫描/图片页）",
                                    data=data,
                                    mime_type=mime,
                                )
                            )
                if txt:
                    pages_text.append(f"### PDF 第 {pno + 1} 页\n{txt}")
                else:
                    pages_text.append(f"### PDF 第 {pno + 1} 页\n（扫描或纯图页，待视觉识别）")
            else:
                if txt:
                    pages_text.append(f"### PDF 第 {pno + 1} 页\n{txt}")
                # 同时扫描并抽取页面中的内嵌图片
                for img_info in page_imgs:
                    xref = img_info[0]
                    if xref in seen_xrefs:
                        continue
                    seen_xrefs.add(xref)
                    if len(images) >= MAX_IMAGES_PER_FILE:
                        img_skipped_limit += 1
                        continue
                    try:
                        extracted = doc.extract_image(xref)
                        raw = extracted.get("image") if isinstance(extracted, dict) else None
                        if not raw:
                            continue
                        norm = _normalize_image_bytes(raw, skip_small=True)
                        if norm is None:
                            continue
                        data, mime = norm
                        h = hashlib.sha1(data).hexdigest()
                        if h in seen_hashes:
                            continue
                        seen_hashes.add(h)
                        images.append(
                            ExtractedImage(
                                label=f"PDF 第 {pno + 1} 页图片 {len(images) + 1}",
                                data=data,
                                mime_type=mime,
                            )
                        )
                    except Exception:
                        continue
    finally:
        doc.close()

    if img_skipped_limit > 0:
        warnings.append(f"PDF 中待识别图片/扫描页较多，仅处理前 {MAX_IMAGES_PER_FILE} 张。")

    return "\n\n".join(pages_text), images, warnings


def _extract_single_image(path: Path) -> list[ExtractedImage]:
    raw = path.read_bytes()
    norm = _normalize_image_bytes(raw, skip_small=False)
    if norm is None:
        raise ValueError(f"无法读取图片文件：{path.name}（可能已损坏或格式不受支持）")
    data, mime = norm
    return [ExtractedImage(label=f"图片 {path.name}", data=data, mime_type=mime)]


# ---------------------------------------------------------------------------
# 三大 API 视觉识别与文本提炼
# ---------------------------------------------------------------------------


def _call_gemini_vision(api_key: str, model: str, images: list[ExtractedImage], prompt: str) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    contents: list[Any] = [prompt]
    for img in images:
        contents.append(types.Part.from_bytes(data=img.data, mime_type=img.mime_type))
    resp = client.models.generate_content(model=model, contents=contents)
    return (getattr(resp, "text", None) or "").strip()


def _resolve_qwen_vision_model(model: str | None) -> str:
    """将已下线的旧 Qwen 视觉型号（qwen-vl-plus / qwen-vl-max）自动升级为在线 qwen3-vl-plus。"""
    m = (model or "").strip()
    if not m or m.lower() in ("qwen-vl-plus", "qwen-vl-max"):
        return "qwen3-vl-plus"
    return m


def _call_openai_compat_vision(
    api_key: str,
    base_url: str,
    model: str,
    images: list[ExtractedImage],
    prompt: str,
    *,
    bypass_proxy: bool = True,
) -> str:
    url = f"{base_url.rstrip('/')}/chat/completions"
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img in images:
        b64 = base64.b64encode(img.data).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{img.mime_type};base64,{b64}"},
            }
        )
    body = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if bypass_proxy
        else urllib.request.build_opener()
    )
    try:
        with opener.open(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            err_detail = exc.read().decode("utf-8", errors="ignore").strip()[:260]
        except Exception:
            err_detail = ""
        if err_detail:
            raise urllib.error.HTTPError(
                exc.url, exc.code, f"{exc.reason} ({err_detail})", exc.hdrs, None
            ) from exc
        raise
    return (
        data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    )


def _call_vision_llm(
    cfg: "AppConfig",
    images: list[ExtractedImage],
    prompt: str,
) -> tuple[str, str, list[str]]:
    """按当前平台调用视觉大模型识别图片，豆包 Ark 401/403/404 自动回退 Gemini/Qwen。"""
    from app.config import DEFAULT_PROVIDER_META, normalize_provider

    prov = normalize_provider(cfg.provider)
    warnings: list[str] = []
    used_provider = prov
    chunks: list[str] = []

    def _run_batch(batch: list[ExtractedImage]) -> tuple[str, str]:
        batch_labels = "、".join(im.label for im in batch)
        batch_prompt = f"{prompt}\n\n本批图片依次为：{batch_labels}。"
        if prov == "gemini":
            if not cfg.gemini_api_key:
                raise ValueError("缺少 GEMINI_API_KEY，无法调用 Gemini 视觉模型识别图片。")
            gm_model = str(
                (cfg.providers.get("gemini") or {}).get("vision_model")
                or DEFAULT_PROVIDER_META["gemini"].get("vision_model")
                or "gemini-helium"
            )
            return _call_gemini_vision(cfg.gemini_api_key, gm_model, batch, batch_prompt), "gemini"

        if prov == "qwen":
            if not cfg.dashscope_api_key:
                raise ValueError("缺少 DASHSCOPE_API_KEY，无法调用阿里云百炼视觉模型识别图片。")
            qw_cfg = dict(DEFAULT_PROVIDER_META["qwen"])
            qw_cfg.update(dict(cfg.providers.get("qwen") or {}))
            qw_model = _resolve_qwen_vision_model(str(qw_cfg.get("vision_model") or ""))
            return (
                _call_openai_compat_vision(
                    cfg.dashscope_api_key,
                    "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    qw_model,
                    batch,
                    batch_prompt,
                    bypass_proxy=bool(qw_cfg.get("bypass_proxy", True)),
                ),
                "qwen",
            )

        if prov == "doubao":
            if not cfg.volc_api_key:
                raise ValueError("缺少 VOLC_API_KEY，无法调用豆包/方舟视觉模型。")
            db_cfg = dict(DEFAULT_PROVIDER_META["doubao"])
            db_cfg.update(dict(cfg.providers.get("doubao") or {}))
            db_model = str(db_cfg.get("vision_model") or "doubao-1-5-vision-pro-32k-250115")
            base_url = str(db_cfg.get("chat_base_url") or "https://ark.cn-beijing.volces.com/api/v3")
            try:
                return (
                    _call_openai_compat_vision(
                        cfg.volc_api_key,
                        base_url,
                        db_model,
                        batch,
                        batch_prompt,
                        bypass_proxy=bool(db_cfg.get("bypass_proxy", True)),
                    ),
                    "doubao",
                )
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403, 404):
                    if cfg.gemini_api_key:
                        gm_model = str(
                            (cfg.providers.get("gemini") or {}).get("vision_model")
                            or DEFAULT_PROVIDER_META["gemini"].get("vision_model")
                            or "gemini-helium"
                        )
                        msg = f"豆包语音 Key 与火山方舟视觉接口相互独立（HTTP {exc.code}），已自动回退使用 Gemini 视觉模型识别图片。"
                        if msg not in warnings:
                            warnings.append(msg)
                        return _call_gemini_vision(cfg.gemini_api_key, gm_model, batch, batch_prompt), "gemini"
                    if cfg.dashscope_api_key:
                        qw_cfg = dict(DEFAULT_PROVIDER_META["qwen"])
                        qw_cfg.update(dict(cfg.providers.get("qwen") or {}))
                        qw_model = _resolve_qwen_vision_model(str(qw_cfg.get("vision_model") or ""))
                        msg = f"豆包语音 Key 与火山方舟视觉接口相互独立（HTTP {exc.code}），已自动回退使用阿里云百炼 {qw_model} 识别图片。"
                        if msg not in warnings:
                            warnings.append(msg)
                        return (
                            _call_openai_compat_vision(
                                cfg.dashscope_api_key,
                                "https://dashscope.aliyuncs.com/compatible-mode/v1",
                                qw_model,
                                batch,
                                batch_prompt,
                                bypass_proxy=bool(qw_cfg.get("bypass_proxy", True)),
                            ),
                            "qwen",
                        )
                    raise ValueError(
                        f"豆包语音 Key（openspeech）与火山方舟（Ark）视觉理解接口相互独立，不能混用（HTTP {exc.code}）。"
                        "如需识别图片或扫描 Word/PDF 中的图片，请在「模型与密钥」同时填写 Google Gemini 或阿里云百炼 Key（程序会自动用于视觉识别）。"
                    ) from exc
                raise

        raise ValueError(f"当前平台 {prov} 不支持视觉识别。")

    for start in range(0, len(images), VISION_BATCH_SIZE):
        batch = images[start : start + VISION_BATCH_SIZE]
        txt, who = _run_batch(batch)
        used_provider = who
        if txt:
            chunks.append(txt)

    return "\n\n".join(chunks).strip(), used_provider, warnings


_GLOSSARY_LINE_RE = re.compile(r"【建议术语】\s*[:：]?\s*(.+)$", re.MULTILINE)


def _refine_with_text_llm(
    cfg: "AppConfig",
    raw_text: str,
    source_name: str,
    *,
    target_chars: int = CONTEXT_REALTIME_OPTIMAL_CHARS,
) -> tuple[str, str, str]:
    """用大模型将文档/公式/图片识别内容提炼为高密度背景摘要并抽取建议术语。"""
    from app.summary import _call_provider_text_llm

    trimmed = raw_text.strip()
    if len(trimmed) > 24000:
        trimmed = trimmed[:24000] + "\n…（原始资料过长，已选取前 24000 字供提炼）"

    prompt = (
        f"你是会议助手的会前资料解析专家。请将下方从「{source_name}」提取的原始内容"
        f"（可能含正文、表格、Excel 公式及图片 OCR/视觉识别结果）解析整理为适合会中 AI 同事快速参考的高密度中文背景资料。\n"
        "要求：\n"
        "1. 保留所有关键事实、数据、指标口径、时间节点、结论与风险，不要编造未出现的事实；\n"
        "2. 若含有 Excel 公式，请清晰保留关键计算逻辑与结果（例如“毛利率 = (营收-成本)/营收 = 32%”）；\n"
        "3. 若含有图片/图表/流程图识别结果，合并提炼为要点，标注关键文字与数字；\n"
        f"4. 结构清晰（分条列点），目标控制在 {target_chars} 字以内，信息密度高、去除寒暄和冗余页脚；\n"
        "5. 在输出最末尾另起一行，严格按如下格式列出文档中出现的专有名词/缩写/产品名/人名（逗号分隔，最多 25 个；没有则写无）：\n"
        "【建议术语】术语1, 术语2, 术语3\n\n"
        f"【原始资料】\n{trimmed}"
    )
    out, meta = _call_provider_text_llm(cfg, prompt, empty_placeholder="")
    used_provider = str(meta.get("provider") or cfg.provider)
    suggested_glossary = ""
    m = _GLOSSARY_LINE_RE.search(out)
    if m:
        raw_g = m.group(1).strip()
        if raw_g and raw_g not in ("无", "暂无", "None", "none"):
            suggested_glossary = raw_g
        out = (out[: m.start()] + out[m.end() :]).strip()
    return out.strip(), suggested_glossary, used_provider


def parse_context_file(
    path: str | Path,
    *,
    cfg: Optional["AppConfig"] = None,
    use_llm: bool = True,
    max_chars: int = CONTEXT_MAX_CHARS,
) -> ContextParseResult:
    """统一解析多格式会议背景资料，返回结构化结果（绝不静默截断）。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"未找到文件：{p}")

    ext = p.suffix.lower()
    if ext in LEGACY_OFFICE_FORMATS:
        raise LegacyOfficeFormatError(ext, LEGACY_OFFICE_FORMATS[ext])
    if ext not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"暂不支持的文件格式「{ext or '(无后缀)'}」。\n"
            "支持格式：.pptx、.xlsx、.csv、.docx、.pdf、.txt、.md、.png、.jpg/.jpeg、.webp、.bmp。"
        )

    warnings: list[str] = []
    images: list[ExtractedImage] = []
    raw_text = ""
    formulas_found = 0
    is_pure_image = ext in IMAGE_EXTENSIONS

    if ext in (".txt", ".md"):
        raw_text = _read_text_with_fallback(p).strip()
    elif ext == ".csv":
        raw_text, w = _extract_csv(p)
        warnings.extend(w)
    elif ext == ".xlsx":
        raw_text, formulas_found, w = _extract_xlsx(p)
        warnings.extend(w)
    elif ext == ".docx":
        raw_text, images, w = _extract_docx(p)
        warnings.extend(w)
    elif ext == ".pptx":
        raw_text, images, w = _extract_pptx(p)
        warnings.extend(w)
    elif ext == ".pdf":
        raw_text, images, w = _extract_pdf(p)
        warnings.extend(w)
    elif is_pure_image:
        images = _extract_single_image(p)

    images_found = len(images)
    images_parsed = 0
    llm_used = False
    llm_provider = ""
    suggested_glossary = ""

    # 1. 图片视觉识别
    vision_text = ""
    if images:
        if use_llm and cfg is not None:
            vision_prompt = (
                "请仔细识别并提取以下图片中的所有关键信息，供会议助手作会前背景参考：\n"
                "1. 完整提取图片中的重要文字（OCR）；\n"
                "2. 如果是表格、柱状图、折线图、饼图，请提取标题、指标、关键数值与趋势；\n"
                "3. 如果是架构图、流程图、思维导图，请提取节点与流转关系；\n"
                "4. 使用简体中文输出，按每张图片标签分段，不要编造看不清的内容。"
            )
            try:
                vision_text, v_prov, v_warn = _call_vision_llm(cfg, images, vision_prompt)
                warnings.extend(v_warn)
                if vision_text:
                    images_parsed = len(images)
                    llm_used = True
                    llm_provider = v_prov
            except Exception as exc:
                if is_pure_image:
                    raise
                warnings.append(
                    f"检测到 {images_found} 张内嵌图片，但视觉识别未完成（已保留正文）：{exc}"
                )
        elif not use_llm:
            warnings.append(f"离线模式未调用视觉模型，检测到 {images_found} 张图片待识别。")

    combined_parts = [part for part in (raw_text.strip(),) if part]
    if vision_text:
        combined_parts.append(f"### 图片与扫描内容识别\n{vision_text}")
    elif images_found > 0 and not is_pure_image and not raw_text.strip():
        combined_parts.append("（检测到图片/扫描页，但未完成视觉识别）")
    combined_raw = "\n\n".join(combined_parts).strip()

    # 2. 大模型结构化解析与术语抽取
    final_text = combined_raw
    if use_llm and cfg is not None and combined_raw:
        try:
            target = min(CONTEXT_REALTIME_OPTIMAL_CHARS, max_chars) if max_chars > 0 else CONTEXT_REALTIME_OPTIMAL_CHARS
            refined, glossary, t_prov = _refine_with_text_llm(
                cfg, combined_raw, p.name, target_chars=target
            )
            if refined:
                final_text = refined
                llm_used = True
                llm_provider = t_prov or llm_provider
            if glossary:
                suggested_glossary = glossary
        except Exception as exc:
            if is_pure_image and vision_text:
                warnings.append(f"图片已识别，但结构化整理跳过（保留识别原文）：{exc}")
            elif not is_pure_image:
                warnings.append(f"未调用大模型整理（已保留本地抽取内容）：{exc}")

    char_count = len(final_text)
    over_limit = (max_chars > 0) and (char_count > max_chars)
    return ContextParseResult(
        text=final_text,
        suggested_glossary=suggested_glossary,
        source_format=ext,
        char_count=char_count,
        over_limit=over_limit,
        llm_used=llm_used,
        llm_provider=llm_provider,
        images_found=images_found,
        images_parsed=images_parsed,
        formulas_found=formulas_found,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 多文件背景块标记与精准增删（v2.2.1）
# ---------------------------------------------------------------------------

FILE_BLOCK_START_FMT = "===== 【文件：{name}】 ====="
FILE_BLOCK_END_FMT = "===== 【文件结束：{name}】 ====="


def format_file_block(file_name: str, content: str) -> str:
    """将单个文件的解析文本包裹在清晰可识别的起止标记内。"""
    clean_name = (file_name or "").strip()
    clean_body = (content or "").strip()
    start = FILE_BLOCK_START_FMT.format(name=clean_name)
    end = FILE_BLOCK_END_FMT.format(name=clean_name)
    return f"{start}\n{clean_body}\n{end}"


def remove_file_from_background(
    bg_text: str,
    file_name: str,
    fallback_content: str = "",
) -> str:
    """从背景文本框内容中精准移除指定文件块，保留其他文件与手写备注。"""
    text = bg_text or ""
    clean_name = (file_name or "").strip()
    if clean_name:
        pat = re.compile(
            re.escape(FILE_BLOCK_START_FMT.format(name=clean_name))
            + r".*?"
            + re.escape(FILE_BLOCK_END_FMT.format(name=clean_name)),
            re.DOTALL,
        )
        new_text, count = pat.subn("", text)
        if count > 0:
            text = new_text
        elif fallback_content.strip() and fallback_content.strip() in text:
            text = text.replace(fallback_content.strip(), "", 1)
    elif fallback_content.strip() and fallback_content.strip() in text:
        text = text.replace(fallback_content.strip(), "", 1)
    # 规整多余空行
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def append_file_to_background(existing_bg: str, file_name: str, content: str) -> str:
    """追加或更新同名文件块，保持各文件归属清晰可单独删除。"""
    base = remove_file_from_background(existing_bg, file_name)
    block = format_file_block(file_name, content)
    if not base:
        return block
    return f"{base}\n\n{block}"
