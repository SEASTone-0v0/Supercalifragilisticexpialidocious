import hashlib
import html
import os
import re
from contextlib import contextmanager
from datetime import date
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf as fitz
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor
from fpdf import FPDF, FontFace
from lxml import html as html_parser
from markdown_it import MarkdownIt
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import safe_data_path
from .schemas import DocBlock, DocIR, DocTable

BLUE = "1E3A5F"
FONT = Path(__file__).with_name("assets") / "fonts/NotoSansSC-Regular-GB.ttf"

def blocks(ir):
    if isinstance(ir, DocIR):
        yield from ir.blocks
    else:
        for tab in ir.tabs:
            yield DocBlock(kind="heading", text=tab.name)
            rows = [["" if v is None else str(v) for v in row] for row in tab.rows]
            yield DocTable(headers=[c.name for c in tab.columns], rows=rows)

def docx_file(path, ir, cfg):
    doc = Document()
    default = "Microsoft YaHei" if os.name == "nt" else "Noto Sans SC"
    family = cfg.get("render", {}).get("font_family", default)
    def font(obj):
        obj.font.name = family
        fonts = obj._element.get_or_add_rPr().rFonts
        for key in ("asciiTheme","hAnsiTheme","eastAsiaTheme"):
            fonts.attrib.pop(qn("w:"+key),None)
        fonts.set(qn("w:eastAsia"), family)
    for style in doc.styles:
        if hasattr(style, "font"):
            font(style)
            if style.name.startswith(("Title","Heading")):
                style.font.color.rgb = RGBColor.from_string(BLUE)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.35
    def paragraph(text, style=None, bold=False):
        p = doc.add_paragraph(style=style)
        run = p.add_run(text)
        if bold:
            run.bold = True
        font(run)
        return p
    paragraph(ir.title, "Title")
    for b in blocks(ir):
        if b.kind == "table":
            table = doc.add_table(rows=0, cols=len(b.headers))
            for i, row in enumerate([b.headers, *b.rows]):
                record = table.add_row()
                if not i:
                    record._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, text in zip(record.cells, row, strict=True):
                    run = cell.paragraphs[0].add_run(text)
                    font(run)
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), BLUE if not i else ("EAF0F6" if i%2 else "FFFFFF"))
                    cell._tc.get_or_add_tcPr().append(shade)
                    if not i:
                        run.font.color.rgb = RGBColor.from_string("FFFFFF")
        elif b.kind == "list":
            for item in b.items:
                paragraph(item, "List Bullet")
        else:
            p = paragraph(b.text, f"Heading {b.level}" if b.kind == "heading" else None, b.bold)
            if b.kind == "callout":
                shade = OxmlElement("w:shd")
                shade.set(qn("w:fill"), "E4EEF8")
                p._p.get_or_add_pPr().append(shade)
    doc.save(path)

def xlsx_file(path, ir):
    book = Workbook()
    book.remove(book.active)
    for tab in ir.tabs:
        sheet = book.create_sheet(re.sub(r"[\\/*?:\[\]]", "_", tab.name)[:31] or "Sheet")
        sheet.append([c.name for c in tab.columns])
        for row in tab.rows:
            sheet.append(row)
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for i, column in enumerate(tab.columns, 1):
            letter = get_column_letter(i)
            width = 0
            for cell, in sheet.iter_rows(min_col=i, max_col=i, max_row=len(tab.rows)+1):
                val = cell.value
                if isinstance(val, str):
                    cell.data_type = "s"  # Only our summary row may contain formulas.
                width = max(width, *(len(s.encode("gbk","replace")) for s in str(val or ("0" if val == 0 else "")).split("\n")))
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                if cell.row == 1:
                    cell.fill = PatternFill("solid", fgColor=BLUE)
                    cell.font = Font(color="FFFFFF", bold=True)
                elif column.type == "money":
                    cell.number_format = "#,##0.00"
            sheet.column_dimensions[letter].width = min(55, max(8, width*1.25+4))
            if column.name in tab.sum_columns:
                last = len(tab.rows)+1
                total = sheet.cell(last+1, i, f"=SUM({letter}2:{letter}{last})" if last>1 else "=SUM(0)")
                total.number_format = sheet.cell(2,i).number_format
    book.save(path)

class BusinessPDF(FPDF):
    def header(self):
        self.set_fill_color("#"+BLUE)
        self.rect(0,0,self.w,4,style="F")

    def footer(self):
        self.set_y(-14)
        self.set_font("Report", size=9)
        self.cell(0, 8, f"第 {self.page_no()} / {{nb}} 页", align="C")

def pdf_file(path, ir, cfg):
    pdf = BusinessPDF()
    win = Path(os.getenv("WINDIR", "/nonexistent")) / "Fonts"
    choices = [cfg.get("render",{}).get("font_path"), win/"msyh.ttc", win/"simsun.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", FONT]
    font = next(path for path in choices if path and Path(path).is_file())
    pdf.add_font("Report", fname=font)
    pdf.set_font("Report", size=11)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    for b in [DocBlock(kind="heading", text=ir.title), *blocks(ir)]:
        if b.kind == "table":
            with pdf.table(headings_style=FontFace(color="#FFFFFF", fill_color="#"+BLUE),
                           padding=1, line_height=5, wrapmode="CHAR", text_align="LEFT") as table:
                for row in [b.headers, *b.rows]:
                    table.row(row)
        else:
            heading = b.kind == "heading"
            if heading:
                pdf.start_section(b.text, strict=False)
            pdf.set_font("Report", size=15 if heading else 11)
            pdf.set_text_color("#"+BLUE if heading else "#252C36")
            for line in (["• "+s for s in b.items] if b.kind == "list" else [b.text]):
                pdf.multi_cell(0, 8, line, new_x="LMARGIN", new_y="NEXT", wrapmode="CHAR")
    pdf.output(path)

def markup(ir, fmt):
    def escaped(text):
        return re.sub(r"([^\w\s\u0080-\U0010ffff])", r"\\\1", text).replace("\n", " ")
    lines = ["# "+escaped(ir.title)]
    for b in blocks(ir):
        if b.kind == "table":
            def row(values):
                return "| "+" | ".join(map(escaped, values))+" |"
            lines.append("\n".join([row(b.headers), "|"+":---|"*len(b.headers), *(row(r) for r in b.rows)]))
        elif b.kind == "list":
            lines.append("\n".join("- "+escaped(s) for s in b.items))
        else:
            prefix = "#"*min(6,b.level+1)+" " if b.kind == "heading" else "> " if b.kind == "callout" else ""
            lines.append(prefix+escaped(b.text))
    md = "\n\n".join(lines)+"\n"
    if fmt == "md":
        return md
    body = MarkdownIt("commonmark", {"html":False}).enable("table").disable("autolink").render(md)
    return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><title>'+html.escape(ir.title)+'</title><style>'
            'body{font:16px/1.65 sans-serif;max-width:64rem;margin:auto;padding:3vw;color:#202c39}'
            'h1,h2,h3,th{color:#1e3a5f}table{width:100%;border-collapse:collapse}td,th{padding:.5em;'
            'border:1px solid #cbd5df;overflow-wrap:anywhere}tr:nth-child(even),blockquote{background:#edf3f8}'
            '@media print{tr,blockquote{break-inside:avoid}h1,h2,h3{break-after:avoid}thead{display:table-header-group}}'
            '</style><main>'+body+'</main></html>')

def verify(path, fmt):
    if not path.stat().st_size:
        raise ValueError("空文件")
    if fmt == "docx":
        Document(path)
    elif fmt == "xlsx":
        load_workbook(path, read_only=True).close()
    elif fmt == "pdf":
        with fitz.open(path) as pdf:
            if not len(pdf) or not pdf[0].get_text().strip():
                raise ValueError("空 PDF")
    elif fmt == "html":
        html_parser.parse(str(path))
    elif not MarkdownIt().parse(path.read_text("utf-8")):
        raise ValueError("空 Markdown")

@dataclass
class Publication:
    folder: Path
    target: Path
    retained: bool = False

    def __call__(self):
        if self.target.exists():
            raise FileExistsError(self.target)
        os.replace(self.folder, self.target)

@contextmanager
def stage(cfg, ir, task, ver, day: date):
    root = cfg["data_dir"]
    artifacts = safe_data_path(root, "artifacts")
    target = safe_data_path(root, f"artifacts/T{task:03d}/v{ver}")
    target.parent.mkdir(parents=True, exist_ok=True)
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", ir.title).strip()[:48] or "文件"
    files = []
    temp = TemporaryDirectory(dir=artifacts, prefix=".tmp_", delete=False)
    folder = Path(temp.name)
    publication = Publication(folder, target)
    try:
        for fmt in dict.fromkeys(ir.formats):
            name = f"{day:%Y%m%d}_{title}_T{task:03d}_v{ver}.{fmt}"
            path = safe_data_path(root, Path(folder)/name)
            if fmt in ("docx","pdf"):
                renderer = docx_file if fmt == "docx" else pdf_file
                renderer(path,ir,cfg)
            elif fmt == "xlsx":
                xlsx_file(path, ir)
            else:
                path.write_text(markup(ir,fmt), "utf-8")
            with path.open("rb+") as stream:
                os.fsync(stream.fileno())
                verify(path, fmt)
                sha = hashlib.file_digest(stream,"sha256").hexdigest()
            files.append(dict(name=name, fmt=fmt, rel_path=(target/name).relative_to(root).as_posix(),
                              sha256=sha, bytes=path.stat().st_size))
        yield files, publication
    finally:
        if not publication.retained:
            temp.cleanup()
