import re
from docx import Document
from openpyxl import load_workbook
from .config import safe_data_path
from .schemas import DocBlock, DocIR, DocTable, SheetPatch, TablePatch

XML_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

def xml_text(text):
    return XML_INVALID.sub("", text)

class TemplateBoundsError(ValueError):
    pass

def excel_value(value, sheet, coordinate):
    if not isinstance(value, str):
        return value
    cleaned = xml_text(value)
    if len(cleaned) > 32767:
        raise TemplateBoundsError(f"{sheet}!{coordinate} 超出单元格上限 32767 字符，原始长度 {len(value)}，清洗后 {len(cleaned)}")
    return cleaned

def validate_bounds(root,ir):
    from openpyxl.utils.cell import coordinate_to_tuple
    source = safe_data_path(root,ir.template_path)
    if not source.is_relative_to(root/"inbox") or ir.kind!="template_"+source.suffix.lower()[1:]:
        raise ValueError("无效的模板附件")
    if ir.kind=="template_xlsx":
        book = load_workbook(source,read_only=True)
        try:
            sheets = [sheet.title for sheet in book.worksheets]
            for patch in ir.patches:
                row,col = coordinate_to_tuple(patch.cell.upper())
                if patch.sheet not in sheets or row>1048576 or col>16384:
                    raise TemplateBoundsError(f"无效位置 {patch.sheet}!{patch.cell}。合法工作表 {sheets}，范围 A1:XFD1048576。")
        finally:
            book.close()
    elif ir.table_cells:
        tables = Document(source).tables
        for patch in ir.table_cells:
            if patch.table>=len(tables):
                raise TemplateBoundsError(f"模板有 {len(tables)} 个表格，table 从 0 开始。")
            rows = tables[patch.table].rows
            if patch.row>=len(rows):
                raise TemplateBoundsError(f"table={patch.table} 有 {len(rows)} 行，row 从 0 开始。")
            width = len(rows[patch.row].cells)
            if patch.col>=width:
                raise TemplateBoundsError(f"table={patch.table} row={patch.row} 有 {width} 列，col 从 0 开始。")

def validate_source(ir, messages, previous):
    import json
    allowed = {a["rel_path"] for msg in messages for a in json.loads(msg["attachments_json"])}
    if previous.get("template_path"):
        allowed.add(previous["template_path"])
    if ir.template_path not in allowed:
        raise ValueError("模板必须来自本任务附件")
    if previous.get("template_path") != ir.template_path or previous.get("kind") != ir.kind:
        return
    if ir.kind=="template_docx":
        ir.replacements = {**previous.get("replacements",{}),**ir.replacements}
        field,keys = "table_cells",("table","row","col")
    else:
        field,keys = "patches",("sheet","cell")
    items = {tuple(item[k] for k in keys):item for item in previous.get(field,[])}
    for patch in getattr(ir,field):
        item = patch.model_dump()
        items[tuple(item[k] for k in keys)] = item
    patch_type = TablePatch if field=="table_cells" else SheetPatch
    setattr(ir,field,[patch_type.model_validate(item) for item in items.values()])

def template_paragraphs(doc):
    from docx.parts.hdrftr import HeaderPart, FooterPart
    from docx.text.paragraph import Paragraph
    parts = [doc.part,*(part for part in doc.part.related_parts.values() if isinstance(part,(HeaderPart,FooterPart)))]
    for part in parts:
        for node in part.element.xpath(".//w:p"):
            yield Paragraph(node,doc)

def replace_runs(p,values):
    if not values:
        return
    from docx.text.hyperlink import Hyperlink
    runs = [run for item in p.iter_inner_content() for run in (item.runs if isinstance(item,Hyperlink) else [item])]
    text = "".join(run.text for run in runs)
    offsets = []
    for i,run in enumerate(runs):
        offsets.extend([(i,j) for j in range(len(run.text))])
    pattern = "|".join(re.escape(k) for k in sorted(filter(None,values),key=len,reverse=True))
    if not pattern:
        return
    for match in reversed(list(re.finditer(pattern,text))):
        start,a = offsets[match.start()]
        end,b = offsets[match.end()-1]
        tail = runs[end].text[b+1:]
        runs[start].text = runs[start].text[:a]+xml_text(values[match[0]])+(tail if start==end else "")
        if start!=end:
            for run in runs[start+1:end]:
                run.text = ""
            runs[end].text = tail

def fill_template(root,ir,path,preview):
    source = safe_data_path(root,ir.template_path)
    if not source.is_relative_to(root/"inbox") or source.suffix.lower()!=path.suffix:
        raise ValueError("无效的模板附件")
    blocks, warning = [], ""
    if ir.kind=="template_xlsx":
        book = load_workbook(source,rich_text=True)
        try:
            for patch in ir.patches:
                sheet = book[patch.sheet]
                cell = sheet[patch.cell.upper()]
                for region in sheet.merged_cells.ranges:
                    if cell.coordinate in region:
                        cell = sheet.cell(region.min_row,region.min_col)
                        break
                if cell.data_type!="f":
                    cell.value = excel_value(patch.value, sheet.title, cell.coordinate)
                    if isinstance(patch.value,str):
                        cell.data_type = "s"
            for sheet in book:
                if sheet._charts or sheet._images:
                    warning = "原模板含图表或图片，请核对成品中的显示效果。"
                if preview:
                    blocks.append(DocBlock(kind="heading",text=sheet.title))
                    rows = [[str(v) if v is not None else "" for v in row] for row in sheet.values]
                    if rows:
                        blocks.append(DocTable(headers=rows[0],rows=rows[1:]))
            book.save(path)
        finally:
            book.close()
    else:
        doc = Document(source)
        for paragraph in template_paragraphs(doc):
            replace_runs(paragraph,ir.replacements)
        for patch in ir.table_cells:
            cell = doc.tables[patch.table].rows[patch.row].cells[patch.col]
            p = cell.paragraphs[0]
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.text = ""
            (p.runs or [p.add_run()])[0].text = xml_text(patch.value)
        doc.save(path)
        if preview:
            from docx.table import Table
            for item in doc.iter_inner_content():
                if isinstance(item,Table):
                    rows = [[""]*r.grid_cols_before+[c.text for c in r.cells]+[""]*r.grid_cols_after for r in item.rows]
                    if rows and rows[0]:
                        blocks.append(DocTable(headers=rows[0],rows=rows[1:]))
                else:
                    blocks.append(DocBlock(kind="paragraph",text=item.text))
    return DocIR(title=ir.title,blocks=blocks), warning
