from __future__ import annotations

import io
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    KeepTogether,
    ListFlowable,
    ListItem,
    LongTable,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from .models import Meeting


INK = "#17151F"
PRIMARY = "#6D4AFF"
PRIMARY_DARK = "#5938E8"
LINE = "#D9D6DF"
TABLE_HEADER = "#EEEAFE"
WARNING_BG = "#FFF4D6"
WARNING_BORDER = "#D89018"

TYPE_LABELS = {
    "work_planning": "Рабочая планёрка",
    "interview": "Собеседование",
    "universal": "Универсальная встреча",
}
SOURCE_LABELS = {"text": "Текст", "document": "Документ", "audio": "Аудио", "video": "Видео"}
STATUS_LABELS = {
    "result_ready": "Результат готов",
    "analyzing": "Идёт анализ",
    "processing_error": "Ошибка обработки",
}
ACTION_STATUS_LABELS = {
    "not_started": "Не начато",
    "in_progress": "В работе",
    "done": "Выполнено",
    "cancelled": "Отменено",
}

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def safe_export_filename(title: str, meeting_date: date | None, extension: str) -> str:
    """Return a bounded ASCII filename without accepting path components."""
    normalized = unicodedata.normalize("NFKC", title or "").lower().translate(_TRANSLIT)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    slug = slug[:64].rstrip("-")
    base = "result-vstrechi"
    if meeting_date:
        base += f"_{meeting_date.isoformat()}"
    if slug:
        base += f"_{slug}"
    return f"{base[:96].rstrip('-_')}.{extension.lower()}"


def build_pdf(meeting: Meeting, result: dict[str, Any], include_source: bool = False) -> bytes:
    regular, bold = _register_pdf_fonts()
    stream = io.BytesIO()
    generated_at = datetime.now().astimezone()
    doc = _FooterDocTemplate(
        stream,
        pagesize=A4,
        rightMargin=19 * mm,
        leftMargin=19 * mm,
        topMargin=18 * mm,
        bottomMargin=20 * mm,
        generated_at=generated_at,
        regular_font=regular,
    )
    styles = _pdf_styles(regular, bold)
    story: list[Any] = []

    story.append(Paragraph("AI-секретарь встреч", styles["brand"]))
    story.append(Paragraph(_escape(_text(result.get("title"), meeting.title)), styles["title"]))
    story.append(Spacer(1, 3 * mm))
    metadata = _metadata_rows(meeting, result)
    meta_table = Table(
        [[Paragraph(f"<b>{_escape(label)}</b>", styles["meta"]), Paragraph(_escape(value), styles["meta"])] for label, value in metadata],
        colWidths=[43 * mm, 111 * mm],
        hAlign="LEFT",
    )
    meta_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor(INK)),
    ]))
    story.extend([meta_table, Spacer(1, 4 * mm)])

    warnings = _collect_warnings(result)
    if warnings:
        warning_items = "<br/>".join(f"• {_escape(item)}" for item in warnings)
        warning = Table([[Paragraph(f"<b>Обратите внимание</b><br/>{warning_items}", styles["warning"]) ]], colWidths=[154 * mm])
        warning.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(WARNING_BG)),
            ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor(WARNING_BORDER)),
            ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        story.extend([warning, Spacer(1, 4 * mm)])

    _pdf_text_section(story, "Краткое содержание", _text(result.get("summary"), "Краткое содержание не сформировано"), styles)
    _pdf_list_section(story, "Решения", _strings(result.get("decisions")), styles, numbered=True,
                      empty="В материалах встречи решения не найдены")
    _pdf_actions(story, _list_of_dicts(result.get("action_items")), styles)
    _pdf_list_section(story, "Темы встречи", _strings(result.get("topics")), styles)
    _pdf_type_details(story, result, styles)
    _pdf_list_section(story, "Открытые вопросы", _strings(result.get("open_questions")), styles)
    _pdf_list_section(story, "Следующие шаги", _strings(result.get("next_steps")), styles, numbered=True)
    story.extend([Spacer(1, 5 * mm), Paragraph(_verification_note(meeting), styles["note"])])

    if include_source:
        story.append(PageBreak())
        story.append(Paragraph("Исходный текст встречи", styles["h1"]))
        if meeting.original_filename:
            story.append(Paragraph(f"Исходный файл: {_escape(meeting.original_filename)}", styles["note"]))
        story.append(Spacer(1, 3 * mm))
        for paragraph in _paragraphs(meeting.edited_text or meeting.original_text):
            story.append(Paragraph(_pdf_markup(paragraph), styles["body"]))
            story.append(Spacer(1, 2 * mm))

    doc.build(story)
    return stream.getvalue()


def build_docx(meeting: Meeting, result: dict[str, Any], include_source: bool = False) -> bytes:
    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.9)
    section.left_margin = Cm(1.9)
    section.right_margin = Cm(1.9)
    _configure_docx_styles(document)
    _add_docx_footer(section)

    brand = document.add_paragraph(style="Subtitle")
    brand.add_run("AI-секретарь встреч").bold = True
    document.add_heading(_text(result.get("title"), meeting.title), level=0)
    metadata = document.add_table(rows=0, cols=2)
    metadata.alignment = WD_TABLE_ALIGNMENT.LEFT
    metadata.autofit = False
    for label, value in _metadata_rows(meeting, result):
        cells = metadata.add_row().cells
        cells[0].width = Cm(4.3)
        cells[1].width = Cm(11.2)
        cells[0].paragraphs[0].add_run(label).bold = True
        cells[1].text = value
        for cell in cells:
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            _set_cell_margins(cell, top=55, start=45, bottom=55, end=45)
    document.add_paragraph()

    warnings = _collect_warnings(result)
    if warnings:
        warning_table = document.add_table(rows=1, cols=1)
        cell = warning_table.cell(0, 0)
        _shade_cell(cell, "FFF4D6")
        _set_cell_border(cell, color="D89018", size="8")
        paragraph = cell.paragraphs[0]
        paragraph.add_run("Обратите внимание").bold = True
        for item in warnings:
            p = cell.add_paragraph(item, style="List Bullet")
            p.paragraph_format.space_after = Pt(2)
        document.add_paragraph()

    _docx_text_section(document, "Краткое содержание", _text(result.get("summary"), "Краткое содержание не сформировано"))
    _docx_list_section(document, "Решения", _strings(result.get("decisions")), numbered=True,
                       empty="В материалах встречи решения не найдены")
    _docx_actions(document, _list_of_dicts(result.get("action_items")))
    _docx_list_section(document, "Темы встречи", _strings(result.get("topics")))
    _docx_type_details(document, result)
    _docx_list_section(document, "Открытые вопросы", _strings(result.get("open_questions")))
    _docx_list_section(document, "Следующие шаги", _strings(result.get("next_steps")), numbered=True)
    note = document.add_paragraph(_verification_note(meeting))
    note.style = document.styles["Caption"]

    if include_source:
        document.add_page_break()
        document.add_heading("Исходный текст встречи", level=1)
        if meeting.original_filename:
            p = document.add_paragraph(style="Caption")
            p.add_run("Исходный файл: ").bold = True
            p.add_run(meeting.original_filename)
        for text in _paragraphs(meeting.edited_text or meeting.original_text):
            document.add_paragraph(text)

    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue()


def _metadata_rows(meeting: Meeting, result: dict[str, Any]) -> list[tuple[str, str]]:
    meeting_type = _text(result.get("meeting_type"), meeting.confirmed_type or meeting.detected_type or meeting.selected_type)
    rows = [
        ("Тип встречи", TYPE_LABELS.get(meeting_type, "Универсальная встреча")),
    ]
    raw_date = result.get("meeting_date") or meeting.meeting_date
    if raw_date:
        rows.append(("Дата встречи", _format_date(raw_date)))
    participants = _strings(result.get("participants"))
    if participants:
        rows.append(("Участники", ", ".join(participants)))
    rows.append(("Источник", SOURCE_LABELS.get(meeting.source_type, meeting.source_type)))
    if meeting.original_filename:
        rows.append(("Исходный файл", meeting.original_filename))
    rows.extend([
        ("Создана", _format_datetime(meeting.created_at)),
        ("Результат изменён", _format_datetime(meeting.result.manually_edited_at or meeting.result.analyzed_at)),
        ("Статус", STATUS_LABELS.get(meeting.status, "Результат готов")),
    ])
    return rows


def _collect_warnings(result: dict[str, Any]) -> list[str]:
    warnings = list(_strings(result.get("warnings")))
    items = _list_of_dicts(result.get("action_items"))
    missing_assignees = sum(not _specified(item.get("assignee")) for item in items)
    missing_deadlines = sum(not _specified(item.get("deadline")) for item in items)
    needs_review = sum(bool(item.get("needs_review")) for item in items)
    if missing_assignees:
        warnings.append(f"Без ответственного: {missing_assignees} поручений.")
    if missing_deadlines:
        warnings.append(f"Без срока: {missing_deadlines} поручений.")
    if needs_review:
        warnings.append(f"Требуют проверки: {needs_review} поручений.")
    return list(dict.fromkeys(warnings))


def _pdf_actions(story: list[Any], items: list[dict[str, Any]], styles: dict[str, ParagraphStyle]) -> None:
    story.append(Paragraph("Поручения", styles["h1"]))
    if not items:
        story.extend([Paragraph("В материалах встречи поручения не найдены", styles["empty"]), Spacer(1, 4 * mm)])
        return
    header = [Paragraph(f"<b>{value}</b>", styles["table_head"]) for value in ("№", "Поручение", "Ответственный", "Срок", "Статус")]
    data: list[list[Any]] = [header]
    for index, item in enumerate(items, start=1):
        task = _escape(_text(item.get("text"), "Поручение требует уточнения"))
        notes = []
        if item.get("needs_review"):
            notes.append("Требует проверки")
        fragment = _text(item.get("source_fragment"))
        if fragment:
            notes.append(f"Источник: {fragment}")
        if notes:
            task += "<br/><font size='7.5' color='#7A6231'>" + "<br/>".join(_escape(note) for note in notes) + "</font>"
        data.append([
            Paragraph(str(index), styles["table"]),
            Paragraph(task, styles["table"]),
            Paragraph(_escape(_display_value(item.get("assignee"))), styles["table"]),
            Paragraph(_escape(_display_value(item.get("deadline"))), styles["table"]),
            Paragraph(_escape(ACTION_STATUS_LABELS.get(_text(item.get("status")), "Не начато")), styles["table"]),
        ])
    table = LongTable(data, colWidths=[9 * mm, 67 * mm, 30 * mm, 24 * mm, 28 * mm], repeatRows=1, splitByRow=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(TABLE_HEADER)),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor(INK)),
        ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor(LINE)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAF9FC")]),
    ]))
    story.extend([table, Spacer(1, 5 * mm)])


def _pdf_type_details(story: list[Any], result: dict[str, Any], styles: dict[str, ParagraphStyle]) -> None:
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    meeting_type = result.get("meeting_type")
    if meeting_type == "work_planning":
        fields = [
            ("Проблемы и риски", ("problems_risks", "risks")),
            ("Важные условия", ("important_conditions", "launch_conditions", "conditions")),
            ("Контрольные проверки", ("control_deadlines", "checkpoints")),
            ("Следующая встреча", ("next_meeting_mention", "next_meeting")),
        ]
    elif meeting_type == "interview":
        fields = [
            ("Вакансия", ("vacancy",)), ("Кандидат", ("candidate_name",)),
            ("Опыт", ("experience",)), ("Навыки", ("skills",)),
            ("Подтверждённые сильные стороны", ("evidenced_strengths",)),
            ("Спорные моменты", ("concerns",)), ("Зарплатные ожидания", ("salary_expectations",)),
            ("Возможная дата выхода", ("possible_start_date",)),
            ("Вопросы кандидата", ("candidate_questions",)), ("Договорённости", ("agreements",)),
        ]
    else:
        return
    for title, keys in fields:
        value = _first_detail(details, keys)
        if isinstance(value, list):
            _pdf_list_section(story, title, _strings(value), styles)
        elif _text(value):
            _pdf_text_section(story, title, _text(value), styles)


def _pdf_text_section(story: list[Any], title: str, value: str, styles: dict[str, ParagraphStyle]) -> None:
    content = [Paragraph(title, styles["h1"])]
    for paragraph in _paragraphs(value):
        content.extend([Paragraph(_pdf_markup(paragraph), styles["body"]), Spacer(1, 1.5 * mm)])
    story.extend(content + [Spacer(1, 2 * mm)])


def _pdf_list_section(story: list[Any], title: str, items: list[str], styles: dict[str, ParagraphStyle],
                      numbered: bool = False, empty: str | None = None) -> None:
    if not items and not empty:
        return
    section: list[Any] = [Paragraph(title, styles["h1"])]
    if not items:
        section.append(Paragraph(_escape(empty or ""), styles["empty"]))
    else:
        flow = [ListItem(Paragraph(_pdf_markup(item), styles["body"]), leftIndent=4 * mm) for item in items]
        list_options = {"bulletType": "1", "start": "1"} if numbered else {"bulletType": "bullet", "bulletChar": "•"}
        section.append(ListFlowable(flow, leftIndent=6 * mm, bulletFontName=styles["body"].fontName, **list_options))
    section.append(Spacer(1, 4 * mm))
    story.append(KeepTogether(section))


def _docx_actions(document: Document, items: list[dict[str, Any]]) -> None:
    document.add_heading("Поручения", level=1)
    if not items:
        document.add_paragraph("В материалах встречи поручения не найдены", style="Intense Quote")
        return
    table = document.add_table(rows=1, cols=5)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False
    widths = (Cm(0.8), Cm(6.3), Cm(3.7), Cm(2.4), Cm(2.8))
    labels = ("№", "Поручение", "Ответственный", "Срок", "Статус")
    for cell, label, width in zip(table.rows[0].cells, labels, widths):
        cell.width = width
        cell.text = label
        _shade_cell(cell, "EEEAFE")
        _set_cell_border(cell)
        cell.paragraphs[0].runs[0].bold = True
    _repeat_table_header(table.rows[0])
    _prevent_row_split(table.rows[0])
    for index, item in enumerate(items, start=1):
        row = table.add_row()
        _prevent_row_split(row)
        values = (
            str(index),
            _text(item.get("text"), "Поручение требует уточнения"),
            _display_value(item.get("assignee")),
            _display_value(item.get("deadline")),
            ACTION_STATUS_LABELS.get(_text(item.get("status")), "Не начато"),
        )
        for cell, value, width in zip(row.cells, values, widths):
            cell.width = width
            cell.text = value
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            _set_cell_border(cell)
            _set_cell_margins(cell, top=70, start=70, bottom=70, end=70)
        task_cell = row.cells[1]
        if item.get("needs_review"):
            run = task_cell.add_paragraph().add_run("Требует проверки")
            run.bold = True
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor(122, 98, 49)
        fragment = _text(item.get("source_fragment"))
        if fragment:
            run = task_cell.add_paragraph(f"Источник: {fragment}").runs[0]
            run.italic = True
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor(90, 86, 99)


def _docx_type_details(document: Document, result: dict[str, Any]) -> None:
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    if result.get("meeting_type") == "work_planning":
        fields = [
            ("Проблемы и риски", ("problems_risks", "risks")),
            ("Важные условия", ("important_conditions", "launch_conditions", "conditions")),
            ("Контрольные проверки", ("control_deadlines", "checkpoints")),
            ("Следующая встреча", ("next_meeting_mention", "next_meeting")),
        ]
    elif result.get("meeting_type") == "interview":
        fields = [
            ("Вакансия", ("vacancy",)), ("Кандидат", ("candidate_name",)),
            ("Опыт", ("experience",)), ("Навыки", ("skills",)),
            ("Подтверждённые сильные стороны", ("evidenced_strengths",)),
            ("Спорные моменты", ("concerns",)), ("Зарплатные ожидания", ("salary_expectations",)),
            ("Возможная дата выхода", ("possible_start_date",)),
            ("Вопросы кандидата", ("candidate_questions",)), ("Договорённости", ("agreements",)),
        ]
    else:
        return
    for title, keys in fields:
        value = _first_detail(details, keys)
        if isinstance(value, list):
            _docx_list_section(document, title, _strings(value))
        elif _text(value):
            _docx_text_section(document, title, _text(value))


def _docx_text_section(document: Document, title: str, value: str) -> None:
    document.add_heading(title, level=1)
    for paragraph in _paragraphs(value):
        document.add_paragraph(paragraph)


def _docx_list_section(document: Document, title: str, items: list[str], numbered: bool = False,
                       empty: str | None = None) -> None:
    if not items and not empty:
        return
    document.add_heading(title, level=1)
    if not items:
        document.add_paragraph(empty or "", style="Intense Quote")
        return
    if numbered:
        for index, item in enumerate(items, start=1):
            paragraph = document.add_paragraph()
            paragraph.paragraph_format.left_indent = Cm(0.7)
            paragraph.paragraph_format.first_line_indent = Cm(-0.7)
            paragraph.add_run(f"{index}.  ").bold = True
            paragraph.add_run(item)
    else:
        for item in items:
            document.add_paragraph(item, style="List Bullet")


def _configure_docx_styles(document: Document) -> None:
    normal = document.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor(23, 21, 31)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.12
    title = document.styles["Title"]
    title.font.name = "Arial"
    title.font.size = Pt(24)
    title.font.bold = True
    title.font.color.rgb = RGBColor(23, 21, 31)
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
    title_p_pr = title._element.get_or_add_pPr()
    title_border = title_p_pr.find(qn("w:pBdr"))
    if title_border is not None:
        title_p_pr.remove(title_border)
    for name, size in (("Heading 1", 15), ("Heading 2", 12)):
        style = document.styles[name]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor(89, 56, 232)
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Arial")
        style.paragraph_format.space_before = Pt(12)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.keep_with_next = True
    document.styles["Subtitle"].font.color.rgb = RGBColor(109, 74, 255)


def _add_docx_footer(section: WD_SECTION) -> None:
    footer = section.footer
    table = footer.add_table(rows=1, cols=2, width=Cm(17.2))
    table.autofit = False
    left, right = table.rows[0].cells
    left.width = Cm(12.8)
    right.width = Cm(4.4)
    left.paragraphs[0].add_run(f"Сформировано: {datetime.now().astimezone():%d.%m.%Y}")
    right_p = right.paragraphs[0]
    right_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    right_p.add_run("Страница ")
    _add_field(right_p, "PAGE")
    for cell in (left, right):
        for run in cell.paragraphs[0].runs:
            run.font.name = "Arial"
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor(92, 88, 102)


def _add_field(paragraph, instruction: str) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend((begin, instr, separate, text, end))


def _register_pdf_fonts() -> tuple[str, str]:
    regular_name = "MeetingArial"
    bold_name = "MeetingArialBold"
    if regular_name not in pdfmetrics.getRegisteredFontNames():
        vendor = Path(__file__).resolve().parents[1] / "vendor" / "fonts"
        candidates = [
            (vendor / "DejaVuSans.ttf", vendor / "DejaVuSans-Bold.ttf"),
            (Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
            (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        ]
        pair = next(((regular, bold) for regular, bold in candidates if regular.is_file() and bold.is_file()), None)
        if not pair:
            raise RuntimeError("Не найден шрифт с поддержкой русского языка для PDF")
        pdfmetrics.registerFont(TTFont(regular_name, str(pair[0])))
        pdfmetrics.registerFont(TTFont(bold_name, str(pair[1])))
        pdfmetrics.registerFontFamily(regular_name, normal=regular_name, bold=bold_name, italic=regular_name, boldItalic=bold_name)
    return regular_name, bold_name


def _pdf_styles(regular: str, bold: str) -> dict[str, ParagraphStyle]:
    sample = getSampleStyleSheet()
    return {
        "brand": ParagraphStyle("Brand", parent=sample["Normal"], fontName=bold, fontSize=9, leading=12, textColor=colors.HexColor(PRIMARY), spaceAfter=4),
        "title": ParagraphStyle("TitleRu", parent=sample["Title"], fontName=bold, fontSize=22, leading=27, textColor=colors.HexColor(INK), alignment=TA_LEFT, spaceAfter=4),
        "h1": ParagraphStyle("HeadingRu", parent=sample["Heading1"], fontName=bold, fontSize=14, leading=18, textColor=colors.HexColor(PRIMARY_DARK), spaceBefore=8, spaceAfter=7, keepWithNext=True),
        "body": ParagraphStyle("BodyRu", parent=sample["BodyText"], fontName=regular, fontSize=9.5, leading=14, textColor=colors.HexColor(INK), spaceAfter=3),
        "meta": ParagraphStyle("MetaRu", parent=sample["BodyText"], fontName=regular, fontSize=8.5, leading=11, textColor=colors.HexColor(INK)),
        "warning": ParagraphStyle("WarningRu", parent=sample["BodyText"], fontName=regular, fontSize=9, leading=13, textColor=colors.HexColor(INK)),
        "empty": ParagraphStyle("EmptyRu", parent=sample["BodyText"], fontName=regular, fontSize=9, leading=13, textColor=colors.HexColor("#5C5866"), leftIndent=4 * mm),
        "table": ParagraphStyle("TableRu", parent=sample["BodyText"], fontName=regular, fontSize=7.8, leading=10, textColor=colors.HexColor(INK)),
        "table_head": ParagraphStyle("TableHeadRu", parent=sample["BodyText"], fontName=bold, fontSize=7.6, leading=9.5, textColor=colors.HexColor(INK), alignment=TA_LEFT),
        "note": ParagraphStyle("NoteRu", parent=sample["BodyText"], fontName=regular, fontSize=8, leading=11, textColor=colors.HexColor("#5C5866")),
    }


class _FooterDocTemplate(BaseDocTemplate):
    def __init__(self, *args, generated_at: datetime, regular_font: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.generated_at = generated_at
        self.regular_font = regular_font
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="normal")
        self.addPageTemplates(PageTemplate(id="meeting", frames=frame, onPage=self._draw_footer))

    def _draw_footer(self, canvas, doc):
        canvas.saveState()
        canvas.setFont(self.regular_font, 8)
        canvas.setFillColor(colors.HexColor("#5C5866"))
        canvas.drawString(self.leftMargin, 10 * mm, f"Сформировано: {self.generated_at:%d.%m.%Y}")
        canvas.drawRightString(A4[0] - self.rightMargin, 10 * mm, f"Страница {doc.page}")
        canvas.restoreState()


def _set_cell_border(cell, color: str = "D9D6DF", size: str = "4") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = borders.find(qn(f"w:{edge}"))
        if element is None:
            element = OxmlElement(f"w:{edge}")
            borders.append(element)
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), size)
        element.set(qn("w:color"), color)


def _set_cell_margins(cell, **kwargs: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    margins = tc_pr.first_child_found_in("w:tcMar")
    if margins is None:
        margins = OxmlElement("w:tcMar")
        tc_pr.append(margins)
    for key, value in kwargs.items():
        node = margins.find(qn(f"w:{key}"))
        if node is None:
            node = OxmlElement(f"w:{key}")
            margins.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def _shade_cell(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = tc_pr.find(qn("w:shd"))
    if shading is None:
        shading = OxmlElement("w:shd")
        tc_pr.append(shading)
    shading.set(qn("w:fill"), fill)


def _repeat_table_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    tr_pr.append(header)


def _prevent_row_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    cant_split.set(qn("w:val"), "true")
    tr_pr.append(cant_split)


def _verification_note(meeting: Meeting) -> str:
    if meeting.result and meeting.result.manually_edited_at:
        return "Подготовлено с помощью AI и проверено пользователем."
    return "Подготовлено с помощью AI. Рекомендуется проверить сведения перед использованием."


def _first_detail(details: dict[str, Any], keys: Iterable[str]) -> Any:
    for key in keys:
        value = details.get(key)
        if isinstance(value, list) and value:
            return value
        if _text(value):
            return value
    return None


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for text in (_text(item).strip() for item in value) if text]


def _list_of_dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _specified(value: Any) -> bool:
    return _text(value).lower() not in {"", "не указан", "не указана", "не указано", "unknown", "none"}


def _display_value(value: Any) -> str:
    return _text(value) if _specified(value) else "Не указан"


def _paragraphs(value: Any) -> list[str]:
    text = _text(value)
    if not text:
        return [""]
    parts = [part.strip() for part in re.split(r"\r?\n\s*\r?\n", text) if part.strip()]
    return parts or [text]


def _format_date(value: Any) -> str:
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").strftime("%d.%m.%Y")
    except ValueError:
        return _text(value)


def _format_datetime(value: datetime | None) -> str:
    if not value:
        return "Не указана"
    if value.tzinfo is None:
        value = value.astimezone()
    return value.astimezone().strftime("%d.%m.%Y %H:%M")


def _escape(value: Any) -> str:
    return _text(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _pdf_markup(value: Any) -> str:
    return _escape(value).replace("\r\n", "<br/>").replace("\n", "<br/>")
