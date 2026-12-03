import hashlib, html, os, re
from contextlib import contextmanager
from datetime import date
from dataclasses import dataclass
from itertools import chain, zip_longest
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

from .exporter import markdown
from .config import ASSETS, safe_data_path
from .schemas import DocBlock, DocIR, DocTable
from .templates import excel_value, fill_template, xml_text

BLUE = "1E3A5F"
FONT = ASSETS / "fonts/NotoSansSC-Regular-GB.ttf"

def blocks(ir):
    if isinstance(ir, DocIR):
        yield from ir.blocks
    else:
        for tab in ir.tabs:
            yield DocBlock(kind="heading", text=tab.name)
            yield DocTable(headers=[c.name for c in tab.columns],rows=[["" if v is None else str(v) for v in row] for row in tab.rows])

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
    def element(tag, **attrs):
        node = OxmlElement("w:"+tag)
        for key,value in attrs.items():
            node.set(qn("w:"+key),value)
        return node
    for style in doc.styles:
        if hasattr(style, "font"):
            font(style)
            if style.name.startswith(("Title","Heading")):
                style.font.color.rgb = RGBColor.from_string(BLUE)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.35
    def paragraph(text, style=None, bold=False):
        p = doc.add_paragraph(style=style)
        run = p.add_run(xml_text(text))
        run.bold = True if bold else None
        font(run)
        return p
    paragraph(ir.title, "Title")
    for b in blocks(ir):
        if b.kind == "table":
            table = doc.add_table(rows=0, cols=len(b.headers))
            table.style = "Table Grid"
            for i, row in enumerate([b.headers, *b.rows]):
                record = table.add_row()
                record._tr.get_or_add_trPr().append(element("cantSplit"))
                if not i:
                    record._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
                for cell, text in zip(record.cells, row, strict=True):
                    run = cell.paragraphs[0].add_run(xml_text(text))
                    font(run)
                    fill = BLUE if not i else ("EAF0F6" if i%2 else "FFFFFF")
                    cell._tc.get_or_add_tcPr().append(element("shd",fill=fill))
                    if not i:
                        run.bold = True
                        run.font.color.rgb = RGBColor.from_string("FFFFFF")
        elif b.kind == "list":
            for item in b.items:
                paragraph(item, "List Bullet", b.bold)
        else:
            p = paragraph(b.text, f"Heading {b.level}" if b.kind == "heading" else None, b.bold)
            if b.kind == "callout":
                border = element("pBdr")
                border.append(element("left",val="single",sz="18",color=BLUE,space="6"))
                p._p.get_or_add_pPr().extend([border,element("shd",fill="E4EEF8")])
    doc.save(path)

def xlsx_file(path, ir):
    book = Workbook()
    book.remove(book.active)
    for tab in ir.tabs:
        sheet = book.create_sheet(re.sub(r"[\\/*?:\[\]]", "_", xml_text(tab.name))[:31] or "Sheet")
        rows = chain(([c.name for c in tab.columns],), tab.rows)
        for index, row in enumerate(rows, 1):
            sheet.append([excel_value(value, sheet.title, f"{get_column_letter(col)}{index}")
                          for col, value in enumerate(row, 1)])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for i, column in enumerate(tab.columns, 1):
            letter = get_column_letter(i)
            width = 0
            for cell, in sheet.iter_rows(min_col=i, max_col=i, max_row=len(tab.rows)+1):
                val = cell.value
                if isinstance(val, str):
                    cell.data_type = "s"  # Only our summary row may contain formulas.
                if isinstance(val,(int,float)) and column.type == "money":
                    val = f"{val:,.2f}"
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
                total.number_format = "#,##0.00" if column.type == "money" else "#,##0.##"
                amount = sum(row[i-1] or 0 for row in tab.rows)
                sheet.column_dimensions[letter].width = max(sheet.column_dimensions[letter].width,len(f"{amount:,.2f}")+5)
        if tab.sum_columns:
            totals = sheet[sheet.max_row]
            label = next((cell for cell in totals if cell.value is None),None)
            (label if label is not None else sheet.cell(sheet.max_row,len(tab.columns)+1)).value = "合计"
            for cell in sheet[sheet.max_row]:
                cell.font, cell.fill = Font(bold=True), PatternFill("solid",fgColor="E4EEF8")
    book.save(path)

class BusinessPDF(FPDF):
    def header(self):
        self.set_fill_color("#"+BLUE)
        self.rect(0,0,self.w,4,style="F")

    def footer(self):
        self.set_text_color("#252C36")
        self.set_y(-14)
        self.set_font("Report", size=9)
        self.cell(0, 8, f"第 {self.page_no()} / {{nb}} 页", align="C")

def pdf_table_rows(pdf, row, line_height, padding, limit):
    width = pdf.epw / len(row)
    chunks, height = [], 1
    for text in row:
        text = xml_text(text)
        lines = pdf.multi_cell(width, line_height, text, padding=padding,
                               wrapmode="CHAR", dry_run=True, output="LINES")
        height = max(height, min(len(lines), limit))
        chunks.append([text] if len(lines) <= limit else
                      ["\n".join(lines[i:i+limit]) for i in range(0, len(lines), limit)])
    return zip_longest(*chunks, fillvalue=""), height

def pdf_file(path, ir, cfg):
    wide = any(b.kind=="table" and len(b.headers)>6 for b in blocks(ir))
    pdf = BusinessPDF(orientation="L" if wide else "P")
    win = Path(os.getenv("WINDIR", "/nonexistent")) / "Fonts"
    choices = [cfg.get("render",{}).get("font_path"), win/"msyh.ttc", win/"simsun.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", FONT]
    font = next(path for path in choices if path and Path(path).is_file())
    pdf.add_font("Report", fname=font)
    pdf.set_font("Report", size=11)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    line_height, padding = 5, 1
    page_lines = int((pdf.eph - 4 * padding) / line_height) - 1
    for b in [DocBlock(kind="heading", text=ir.title), *blocks(ir)]:
        if b.kind == "table":
            for start in range(0,len(b.headers),12):
                with pdf.table(headings_style=FontFace(color="#FFFFFF", fill_color="#"+BLUE),
                               padding=padding, line_height=line_height, wrapmode="CHAR", text_align="LEFT") as table:
                    header, height = pdf_table_rows(pdf, b.headers[start:start+12], line_height, padding, page_lines-1)
                    for part in header:
                        table.row(part)
                    for row in b.rows:
                        parts, _ = pdf_table_rows(pdf, row[start:start+12], line_height, padding, page_lines-height)
                        for part in parts:
                            table.row(part)
        else:
            heading = b.kind == "heading"
            if heading:
                pdf.start_section(xml_text(b.text), level=max(0,b.level-1), strict=False)
            pdf.set_font("Report", size=15 if heading else 11)
            pdf.set_text_color("#"+BLUE if heading else "#252C36")
            for line in (["• "+s for s in b.items] if b.kind == "list" else [b.text]):
                pdf.multi_cell(0, 8, xml_text(line), new_x="LMARGIN", new_y="NEXT", wrapmode="CHAR")
    pdf.output(path)

def markup(ir, fmt):
    lines = ["# "+markdown(ir.title)]
    for b in blocks(ir):
        if b.kind == "table":
            def row(values):
                return "| "+" | ".join(map(markdown, values))+" |"
            lines.append("\n".join([row(b.headers), "|"+":---|"*len(b.headers), *(row(r) for r in b.rows)]))
        elif b.kind == "list":
            lines.append("\n".join("- "+("**"+markdown(s)+"**" if b.bold else markdown(s)) for s in b.items))
        else:
            prefix = "#"*min(6,b.level+1)+" " if b.kind == "heading" else "> " if b.kind == "callout" else ""
            value = markdown(b.text)
            if b.kind == "paragraph":
                # markdown() already escapes * and encodes >. Escape the ordered-list delimiter, not its digit.
                if re.match(r"^( {4}| {0,3}\t)", value):
                    value = f"&#{ord(value[0])};" + value[1:]
                value = re.sub(r"^( {0,3})(#{1,6}(?=\s|$)|[-+](?=\s|$)|-{3,}(?=\s*$)|~{3,})", r"\1\\\2", value)
                value = re.sub(r"^( {0,3}[0-9]{1,9})([.)])(?=\s|$)", r"\1\\\2", value)
            lines.append(prefix + ("**"+value+"**" if b.bold else value))
    md = "\n\n".join(lines)+"\n"
    if fmt == "md":
        return md
    body = MarkdownIt("commonmark", {"html":False}).enable("table").disable("autolink").render(md)
    from string import Template
    return Template((ASSETS/"report.html").read_text("utf-8")).substitute(title=html.escape(ir.title),body=body)


def pptx_file(path, ir, cfg, day):
    from pptx import Presentation
    from pptx.dml.color import RGBColor as Color
    from pptx.util import Inches, Pt
    from pptx.oxml.xmlchemy import OxmlElement as Node
    deck = Presentation()
    deck.slide_width,deck.slide_height = Inches(13.333), Inches(7.5)
    family = cfg.get("render",{}).get("font_family","Microsoft YaHei")
    def paint(fill,color):
        fill.solid()
        fill.fore_color.rgb = Color.from_string(color)
    def write(frame,text,size,color):
        frame.word_wrap = True
        frame.text = xml_text(text)
        for para in frame.paragraphs:
            for run in para.runs:
                run.font.name,run.font.size,run.font.color.rgb = family,Pt(size),Color.from_string(color)
                ea = Node("a:ea")
                ea.set("typeface",family)
                run._r.get_or_add_rPr().append(ea)
    def box(slide,x,y,w,h,text,size,color,background=None):
        shape = slide.shapes.add_textbox(*(Inches(v) for v in (x,y,w,h)))
        if background:
            paint(shape.fill,background)
        write(shape.text_frame,text,size,color)
    def page(title):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        box(slide,0,0,13.333,1,title,30,"FFFFFF",BLUE)
        return slide
    cover = deck.slides.add_slide(deck.slide_layouts[6])
    paint(cover.background.fill,BLUE)
    box(cover,.8,2,11.8,1.6,ir.title,42,"FFFFFF")
    box(cover,.8,4,11,.8,f"商务汇报   ·   {day:%Y-%m-%d}",22,"CEE0EF")
    heading, pending_heading = ir.title, False
    for b in blocks(ir):
        if b.kind=="heading":
            if pending_heading:
                page(heading)
            heading,pending_heading = b.text,True
            continue
        pending_heading = False
        if b.kind=="table":
            for col in range(0,len(b.headers),6):
                for start in range(0,max(1,len(b.rows)),8):
                    rows = [b.headers,*b.rows[start:start+8]]
                    width = min(6,len(b.headers)-col)
                    table = page(heading).shapes.add_table(len(rows),width,Inches(.5),Inches(1.35),
                                Inches(12.3),Inches(.54*len(rows))).table
                    for r,values in enumerate(rows):
                        for c,value in enumerate(values[col:col+width]):
                            cell = table.cell(r,c)
                            paint(cell.fill,BLUE if not r else "EBF1F6")
                            write(cell.text_frame,value,16,"FFFFFF" if not r else BLUE)
        else:
            lines = ["• "+s for s in b.items] if b.kind=="list" else [b.text]
            import textwrap
            wrapped = [part for line in lines for paragraph in line.splitlines()
                       for part in textwrap.wrap(paragraph,width=34) or [""]]
            for i in range(0,len(wrapped),8):
                box(page(heading),.7,1.4,12,5.5,"\n".join(wrapped[i:i+8]),24,BLUE,"E4EEF8" if b.kind=="callout" else None)
    if pending_heading:
        page(heading)
    deck.save(path)

def verify(path, fmt):
    if not path.stat().st_size:
        raise ValueError("空文件")
    if fmt == "docx":
        Document(path)
    elif fmt == "xlsx":
        load_workbook(path, read_only=True).close()
    elif fmt == "pptx":
        from pptx import Presentation
        if not len(Presentation(path).slides):
            raise ValueError("空幻灯片")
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
        template = ir.kind.startswith("template_")
        native = ir.kind.removeprefix("template_")
        formats = [native,*ir.formats] if template else ir.formats
        preview, warning = ir, ""
        for fmt in dict.fromkeys(formats):
            name = f"{day:%Y%m%d}_{title}_T{task:03d}_v{ver}.{fmt}"
            path = safe_data_path(root, Path(folder)/name)
            if template and fmt==native:
                preview,warning = fill_template(root,ir,path,"pdf" in formats)
            elif fmt=="pptx":
                pptx_file(path,ir,cfg,day)
            elif fmt in ("docx","pdf"):
                renderer = docx_file if fmt == "docx" else pdf_file
                renderer(path,preview,cfg)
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
        if warning:
            files[0]['warning'] = warning
        yield files, publication
    finally:
        if not publication.retained:
            temp.cleanup()
