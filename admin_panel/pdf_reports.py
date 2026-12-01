import io
import os
import textwrap
from datetime import datetime
from xml.sax.saxutils import escape as xml_escape

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    HRFlowable,
    Image,
    KeepTogether,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

# Brand & status palette matching ATOM LMS UI
BRAND_GREEN = colors.HexColor("#008037")
BRAND_GREEN_DARK = colors.HexColor("#005a26")
BRAND_GREEN_LIGHT = colors.HexColor("#f0fdf4")
BRAND_GREEN_BORDER = colors.HexColor("#bbf7d0")
NAVY_DARK = colors.HexColor("#0b2540")
SLATE_900 = colors.HexColor("#0f172a")
SLATE_700 = colors.HexColor("#334155")
SLATE_500 = colors.HexColor("#64748b")
SLATE_200 = colors.HexColor("#e2e8f0")
SLATE_100 = colors.HexColor("#f1f5f9")
SLATE_50 = colors.HexColor("#f8fafc")

PASS_GREEN = colors.HexColor("#10b981")
PASS_GREEN_DARK = colors.HexColor("#065f46")
PASS_BG = colors.HexColor("#ecfdf5")
PASS_BORDER = colors.HexColor("#a7f3d0")

FAIL_RED = colors.HexColor("#ef4444")
FAIL_RED_DARK = colors.HexColor("#991b1b")
FAIL_BG = colors.HexColor("#fef2f2")
FAIL_BORDER = colors.HexColor("#fecaca")

CODE_BG = colors.HexColor("#0f172a")
CODE_HEADER_BG = colors.HexColor("#1e293b")
CODE_TEXT = colors.HexColor("#38bdf8")


def _safe_text(value, default="—"):
    """Normalize text for ReportLab built-in WinAnsi fonts without crashing on emojis."""
    if value is None or value == "":
        return default
    text = str(value)
    # Replace common Unicode punctuation/symbols outside cp1252 cleanly
    replacements = {
        "\u2713": "PASS",
        "\u2714": "PASS",
        "\u2717": "FAIL",
        "\u2718": "FAIL",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2192": "->",
        "\u00a0": " ",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    try:
        text.encode("cp1252")
        return text
    except UnicodeEncodeError:
        return text.encode("cp1252", errors="ignore").decode("cp1252").strip() or default


def _p_text(value, default="—"):
    """XML-escape text and convert newlines to <br/> for ReportLab Paragraph."""
    safe = _safe_text(value, default=default)
    return xml_escape(safe).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def _wrap_code(code_str, width=82):
    """Wrap long code lines so monospace blocks fit cleanly inside A4 margins."""
    safe = _safe_text(code_str, default="")
    lines = safe.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    wrapped_lines = []
    for line in lines:
        expanded = line.expandtabs(4)
        if len(expanded) <= width:
            wrapped_lines.append(expanded)
        else:
            chunks = textwrap.wrap(
                expanded,
                width=width,
                replace_whitespace=False,
                drop_whitespace=False,
                break_long_words=True,
                break_on_hyphens=False,
            )
            wrapped_lines.extend(chunks or [""])
    return "\n".join(wrapped_lines)


class _NumberedCanvas(canvas.Canvas):
    """Canvas that renders Page X of Y and branding footer on every page."""

    def __init__(self, *args, **kwargs):
        self._report_title = kwargs.pop("report_title", "Student Detailed Report")
        self._generated_at = kwargs.pop("generated_at", "")
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count):
        page_width, _ = A4
        margin_x = 14 * mm
        footer_y = 10 * mm

        self.saveState()
        self.setStrokeColor(SLATE_200)
        self.setLineWidth(0.6)
        self.line(margin_x, footer_y + 4 * mm, page_width - margin_x, footer_y + 4 * mm)

        self.setFont("Helvetica-Bold", 8)
        self.setFillColor(BRAND_GREEN)
        self.drawString(margin_x, footer_y, "ATOM LMS")

        self.setFont("Helvetica", 8)
        self.setFillColor(SLATE_500)
        self.drawString(margin_x + 48, footer_y, _safe_text(f"• {self._report_title}", ""))

        right_text = f"Generated: {self._generated_at}   |   Page {self._pageNumber} of {page_count}"
        self.drawRightString(page_width - margin_x, footer_y, _safe_text(right_text, ""))
        self.restoreState()


def _find_logo_path():
    candidates = [
        os.path.join(settings.BASE_DIR, "static", "images", "atom logo.png"),
        os.path.join(settings.BASE_DIR, "static", "images", "atomshaalelogo1.png"),
        os.path.join(settings.BASE_DIR, "static", "images", "logo.png"),
        os.path.join(settings.BASE_DIR, "static", "images", "atomshaalelogo.png"),
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


_LOGO_CACHE = {}


def _get_composited_logo_bytes(logo_path, max_height_mm=10.5, bg_rgb=(255, 255, 255)):
    """Cache composited PNG bytes so bulk ZIP PDF generation doesn't re-process the logo repeatedly."""
    mtime = os.path.getmtime(logo_path)
    cache_key = (logo_path, mtime, max_height_mm, bg_rgb)
    cached = _LOGO_CACHE.get(cache_key)
    if cached is not None:
        return cached

    from PIL import Image as PILImage

    with PILImage.open(logo_path) as im:
        im_rgba = im.convert("RGBA")
        bg = PILImage.new("RGBA", im_rgba.size, bg_rgb + (255,))
        composited = PILImage.alpha_composite(bg, im_rgba).convert("RGB")
        img_buf = io.BytesIO()
        composited.save(img_buf, format="PNG")
        png_bytes = img_buf.getvalue()

        orig_w, orig_h = composited.size
        target_h = max_height_mm * mm
        target_w = target_h * (orig_w / float(orig_h or 1))
        result = (png_bytes, target_w, target_h)
        _LOGO_CACHE[cache_key] = result
        return result


def _build_logo_flowable(logo_path, max_height_mm=10.5, bg_rgb=(255, 255, 255)):
    """
    Load the logo cleanly for ReportLab, compositing RGBA transparency onto the
    strip background color so shadows and edges render without alpha artifacts.
    """
    try:
        png_bytes, target_w, target_h = _get_composited_logo_bytes(logo_path, max_height_mm, bg_rgb)
        return Image(io.BytesIO(png_bytes), width=target_w, height=target_h), target_w
    except Exception:
        fallback_h = max_height_mm * mm
        fallback_w = fallback_h * 2.68
        return Image(logo_path, width=fallback_w, height=fallback_h, kind="proportional", mask="auto"), fallback_w


def generate_student_detail_pdf(detail_data):
    """
    Build a complete multi-page A4 PDF for a Student Detailed Report using ReportLab.
    Expects the dictionary returned by _build_perf_result_detail_data().
    Returns raw PDF bytes.
    """
    buffer = io.BytesIO()
    page_width, page_height = A4
    margin_x = 14 * mm
    usable_width = page_width - (2 * margin_x)

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=margin_x,
        rightMargin=margin_x,
        topMargin=14 * mm,
        bottomMargin=18 * mm,
        title=f"Student Detailed Report - {_safe_text(detail_data.get('student', {}).get('name'), 'Student')}",
        author="ATOM LMS",
    )

    base_styles = getSampleStyleSheet()
    styles = {
        "banner_badge": ParagraphStyle(
            "BannerBadge", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8, textColor=colors.white, leading=10,
        ),
        "banner_title": ParagraphStyle(
            "BannerTitle", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=16, textColor=colors.white, leading=20,
        ),
        "banner_sub": ParagraphStyle(
            "BannerSub", parent=base_styles["Normal"],
            fontName="Helvetica", fontSize=9.5, textColor=colors.HexColor("#dcfce7"), leading=13,
        ),
        "banner_right_lbl": ParagraphStyle(
            "BannerRightLbl", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8, textColor=colors.HexColor("#dcfce7"), alignment=TA_RIGHT,
        ),
        "banner_right_val": ParagraphStyle(
            "BannerRightVal", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=18, textColor=colors.white, alignment=TA_RIGHT, leading=22,
        ),
        "section_heading": ParagraphStyle(
            "SectionHeading", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=11, textColor=NAVY_DARK, spaceBefore=6, spaceAfter=6, leading=14,
        ),
        "kv_label": ParagraphStyle(
            "KVLabel", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8.5, textColor=SLATE_500, leading=11,
        ),
        "kv_value": ParagraphStyle(
            "KVValue", parent=base_styles["Normal"],
            fontName="Helvetica", fontSize=9, textColor=SLATE_900, leading=12,
        ),
        "kpi_label": ParagraphStyle(
            "KPILabel", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=7.5, textColor=SLATE_500, alignment=TA_CENTER, leading=10,
        ),
        "kpi_val": ParagraphStyle(
            "KPIVal", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=13, textColor=NAVY_DARK, alignment=TA_CENTER, leading=16,
        ),
        "q_header": ParagraphStyle(
            "QHeader", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=9.5, textColor=NAVY_DARK, leading=12,
        ),
        "q_score_pass": ParagraphStyle(
            "QScorePass", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8.5, textColor=PASS_GREEN_DARK, alignment=TA_RIGHT, leading=12,
        ),
        "q_score_fail": ParagraphStyle(
            "QScoreFail", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8.5, textColor=FAIL_RED_DARK, alignment=TA_RIGHT, leading=12,
        ),
        "q_text": ParagraphStyle(
            "QText", parent=base_styles["Normal"],
            fontName="Helvetica", fontSize=9, textColor=SLATE_900, leading=13,
        ),
        "q_sublabel": ParagraphStyle(
            "QSublabel", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=7.8, textColor=SLATE_500, leading=10,
        ),
        "q_answer": ParagraphStyle(
            "QAnswer", parent=base_styles["Normal"],
            fontName="Helvetica", fontSize=8.8, textColor=SLATE_700, leading=12.5,
        ),
        "q_correct": ParagraphStyle(
            "QCorrect", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=8.8, textColor=PASS_GREEN_DARK, leading=12.5,
        ),
        "code_header": ParagraphStyle(
            "CodeHeader", parent=base_styles["Normal"],
            fontName="Helvetica-Bold", fontSize=7.8, textColor=colors.HexColor("#cbd5e1"), leading=10,
        ),
        "code_body": ParagraphStyle(
            "CodeBody", parent=base_styles["Code"],
            fontName="Courier", fontSize=7.6, textColor=CODE_TEXT, leading=10.5,
        ),
        "tc_text": ParagraphStyle(
            "TCText", parent=base_styles["Normal"],
            fontName="Helvetica", fontSize=8, textColor=SLATE_700, leading=10.5,
        ),
    }

    story = []
    student = detail_data.get("student") or {}
    test_type = str(detail_data.get("test_type") or "EXAM").upper()
    test_title = detail_data.get("test_title") or "Assessment"
    status_str = str(detail_data.get("status") or "Fail")
    is_pass = status_str.lower() == "pass"

    # 1. Top Institution Strip (ATOM Logo + College Name + Report Label)
    logo_path = _find_logo_path()
    college_para = Paragraph(
        f"<b>{_p_text(student.get('college'), 'ATOM LMS')}</b>",
        ParagraphStyle("TopStrip", parent=base_styles["Normal"], fontName="Helvetica-Bold", fontSize=10, textColor=BRAND_GREEN),
    )
    left_strip = college_para
    if logo_path:
        try:
            logo_img, logo_w = _build_logo_flowable(logo_path, max_height_mm=10.5, bg_rgb=(255, 255, 255))
            left_col_w = logo_w + (4 * mm)
            text_col_w = max(usable_width * 0.58 - left_col_w - (4 * mm), 25 * mm)
            left_strip = Table([[logo_img, college_para]], colWidths=[left_col_w, text_col_w])
            left_strip.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 6),
                ("LEFTPADDING", (1, 0), (1, 0), 6),
                ("LINEBEFORE", (1, 0), (1, 0), 0.75, SLATE_200),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
        except Exception:
            pass

    right_strip = Paragraph(
        "STUDENT DETAILED PERFORMANCE REPORT",
        ParagraphStyle("TopStripR", parent=base_styles["Normal"], fontName="Helvetica-Bold", fontSize=8, textColor=BRAND_GREEN_DARK, alignment=TA_RIGHT),
    )
    strip_table = Table([[left_strip, right_strip]], colWidths=[usable_width * 0.60, usable_width * 0.40])
    strip_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("BOX", (0, 0), (-1, -1), 1.1, BRAND_GREEN),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(strip_table)
    story.append(Spacer(1, 3.5 * mm))

    # 2. Hero Header Banner
    banner_left = [
        Paragraph(f"{_p_text(test_type)}  •  SUBMITTED: {_p_text(detail_data.get('submitted_at'))}", styles["banner_badge"]),
        Spacer(1, 1.5 * mm),
        Paragraph(_p_text(student.get("name"), "Student"), styles["banner_title"]),
        Paragraph(f"Test: <b>{_p_text(test_title)}</b>", styles["banner_sub"]),
    ]
    banner_right = [
        Paragraph("SCORE / RESULT", styles["banner_right_lbl"]),
        Paragraph(f"{_p_text(detail_data.get('percentage'), '0')}%", styles["banner_right_val"]),
        Paragraph(
            f"<b>{_p_text(status_str.upper())}</b>",
            ParagraphStyle(
                "BannerStatus", parent=base_styles["Normal"],
                fontName="Helvetica-Bold", fontSize=9.5,
                textColor=colors.HexColor("#bbf7d0") if is_pass else colors.HexColor("#fecaca"),
                alignment=TA_RIGHT,
            ),
        ),
    ]
    banner_table = Table([[banner_left, banner_right]], colWidths=[usable_width * 0.74, usable_width * 0.26])
    banner_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), BRAND_GREEN),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(banner_table)
    story.append(Spacer(1, 4 * mm))

    # 3. Student Profile Card
    story.append(Paragraph("1. Student Profile &amp; Environment", styles["section_heading"]))

    profile_pairs = [
        ("Full Name", student.get("name")),
        ("USN / ID", student.get("usn")),
        ("Email Address", student.get("email")),
        ("Phone", student.get("phone")),
        ("College", student.get("college")),
        ("Course", student.get("course")),
        ("Year", student.get("year")),
        ("Semester", student.get("semester")),
        ("Section", student.get("section")),
    ]
    if test_type in ("EXAM", "PRE_ASSESSMENT"):
        device_disp = detail_data.get("device_info") or f"{detail_data.get('device_type', '—')} ({detail_data.get('os_name', '—')})"
        profile_pairs.extend([
            ("Device / OS", device_disp),
            ("Browser", detail_data.get("browser_name")),
            ("IP Address", detail_data.get("ip_address")),
        ])

    profile_rows = []
    for i in range(0, len(profile_pairs), 2):
        lbl1, val1 = profile_pairs[i]
        row = [
            Paragraph(_p_text(lbl1), styles["kv_label"]),
            Paragraph(_p_text(val1), styles["kv_value"]),
        ]
        if i + 1 < len(profile_pairs):
            lbl2, val2 = profile_pairs[i + 1]
            row.extend([
                Paragraph(_p_text(lbl2), styles["kv_label"]),
                Paragraph(_p_text(val2), styles["kv_value"]),
            ])
        else:
            row.extend([Paragraph("", styles["kv_label"]), Paragraph("", styles["kv_value"])])
        profile_rows.append(row)

    col_w = [usable_width * 0.16, usable_width * 0.34, usable_width * 0.16, usable_width * 0.34]
    profile_table = Table(profile_rows, colWidths=col_w)
    profile_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, SLATE_50]),
        ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(profile_table)

    # Custom registration fields if any (e.g. Pre-Assessment)
    custom_data = student.get("custom_data") or {}
    if isinstance(custom_data, dict) and custom_data:
        story.append(Spacer(1, 2.5 * mm))
        custom_rows = [[
            Paragraph("Additional Registration Field", styles["kv_label"]),
            Paragraph("Value", styles["kv_label"]),
        ]]
        for k, v in custom_data.items():
            custom_rows.append([
                Paragraph(_p_text(str(k).replace("_", " ").title()), styles["kv_label"]),
                Paragraph(_p_text(v), styles["kv_value"]),
            ])
        custom_table = Table(custom_rows, colWidths=[usable_width * 0.35, usable_width * 0.65])
        custom_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), SLATE_100),
            ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(custom_table)

    story.append(Spacer(1, 4 * mm))

    # 4. Attempt Summary KPI Strip + Details
    story.append(Paragraph("2. Attempt Summary", styles["section_heading"]))

    marks_str = f"{_p_text(detail_data.get('marks_obtained'), '0')} / {_p_text(detail_data.get('total_marks'), '0')}"
    kpi_cells = [
        [
            [Paragraph("MARKS OBTAINED", styles["kpi_label"]), Paragraph(marks_str, styles["kpi_val"])],
            [Paragraph("PERCENTAGE", styles["kpi_label"]), Paragraph(f"{_p_text(detail_data.get('percentage'), '0')}%", styles["kpi_val"])],
            [Paragraph("STATUS", styles["kpi_label"]), Paragraph(
                f"<b>{_p_text(status_str.upper())}</b>",
                ParagraphStyle(
                    "KPIStat", parent=styles["kpi_val"],
                    textColor=PASS_GREEN_DARK if is_pass else FAIL_RED_DARK,
                ),
            )],
            [Paragraph("ATTEMPTED", styles["kpi_label"]), Paragraph(_p_text(detail_data.get("attempted_questions"), "0"), styles["kpi_val"])],
            [Paragraph("CORRECT / WRONG", styles["kpi_label"]), Paragraph(
                f"{_p_text(detail_data.get('correct_answers'), '0')} / {_p_text(detail_data.get('wrong_answers'), '0')}",
                styles["kpi_val"],
            )],
            [Paragraph("TIME SPENT", styles["kpi_label"]), Paragraph(_p_text(detail_data.get("time_taken"), "N/A"), styles["kpi_val"])],
        ]
    ]
    kpi_table = Table(kpi_cells, colWidths=[usable_width / 6.0] * 6)
    kpi_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("BACKGROUND", (2, 0), (2, 0), PASS_BG if is_pass else FAIL_BG),
        ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
        ("INNERGRID", (0, 0), (-1, -1), 0.5, SLATE_200),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(kpi_table)

    meta_pairs = [
        ("Passing Marks", detail_data.get("passing_marks", "0")),
        ("Submitted At", detail_data.get("submitted_at")),
    ]
    if test_type in ("EXAM", "PRE_ASSESSMENT"):
        meta_pairs.extend([
            ("Tab Switches", detail_data.get("tab_switch_count", 0)),
            ("Submission Mode", detail_data.get("submission_mode", "—")),
        ])

    meta_rows = []
    for i in range(0, len(meta_pairs), 2):
        lbl1, val1 = meta_pairs[i]
        row = [Paragraph(_p_text(lbl1), styles["kv_label"]), Paragraph(_p_text(val1), styles["kv_value"])]
        if i + 1 < len(meta_pairs):
            lbl2, val2 = meta_pairs[i + 1]
            row.extend([Paragraph(_p_text(lbl2), styles["kv_label"]), Paragraph(_p_text(val2), styles["kv_value"])])
        else:
            row.extend([Paragraph("", styles["kv_label"]), Paragraph("", styles["kv_value"])])
        meta_rows.append(row)

    meta_table = Table(meta_rows, colWidths=col_w)
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(Spacer(1, 2 * mm))
    story.append(meta_table)
    story.append(Spacer(1, 5 * mm))

    # 5. Question-by-Question Detailing
    breakdown = detail_data.get("question_wise_breakdown") or []
    story.append(Paragraph(f"3. Question-by-Question Detailing ({len(breakdown)} Questions)", styles["section_heading"]))

    if not breakdown:
        empty_box = Table(
            [[Paragraph("No question details stored in the database for this attempt.", styles["q_answer"])]],
            colWidths=[usable_width],
        )
        empty_box.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
            ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(empty_box)
    else:
        for idx, q in enumerate(breakdown, start=1):
            q_correct = bool(q.get("correct"))
            q_type = str(q.get("type") or "N/A")
            marks_awarded = q.get("marks_awarded", 0)
            q_max_marks = q.get("max_marks")
            score_label = f"{marks_awarded} / {q_max_marks} Marks" if q_max_marks is not None else f"{marks_awarded} Marks"
            verdict_str = q.get("verdict") or ("Correct" if q_correct else "Incorrect")
            accent_color = PASS_GREEN if q_correct else FAIL_RED

            card_rows = []
            # Header row
            card_rows.append([
                Paragraph(f"Question {idx}  <font color='#64748b'>({_p_text(q_type)})</font>", styles["q_header"]),
                Paragraph(
                    f"{_p_text(verdict_str)}  |  {_p_text(score_label)}",
                    styles["q_score_pass"] if q_correct else styles["q_score_fail"],
                ),
            ])

            # Question text row (spanning 2 columns)
            card_rows.append([
                Paragraph(_p_text(q.get("question_text"), "Question text not available"), styles["q_text"]),
                "",
            ])

            # Student response
            parsed_code = q.get("parsed_code")
            if parsed_code and isinstance(parsed_code, dict):
                lang = _p_text(parsed_code.get("language") or "code")
                wrapped_code = _wrap_code(parsed_code.get("code") or "")
                code_tbl = Table(
                    [
                        [Paragraph(f"STUDENT CODE ({lang.upper()})", styles["code_header"])],
                        [Preformatted(wrapped_code or "// No code submitted", styles["code_body"])],
                    ],
                    colWidths=[usable_width - 20],
                )
                code_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (0, 0), CODE_HEADER_BG),
                    ("BACKGROUND", (0, 1), (0, 1), CODE_BG),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (0, 0), 4),
                    ("BOTTOMPADDING", (0, 0), (0, 0), 4),
                    ("TOPPADDING", (0, 1), (0, 1), 6),
                    ("BOTTOMPADDING", (0, 1), (0, 1), 6),
                ]))
                card_rows.append([[Paragraph("STUDENT RESPONSE", styles["q_sublabel"]), Spacer(1, 1.2 * mm), code_tbl], ""])
            else:
                ans_text = q.get("student_answer") or "— (No Answer)"
                card_rows.append([
                    [
                        Paragraph("STUDENT RESPONSE", styles["q_sublabel"]),
                        Paragraph(_p_text(ans_text), styles["q_answer"]),
                    ],
                    "",
                ])

            # Correct Answer / Criteria
            card_rows.append([
                [
                    Paragraph("CORRECT ANSWER / CRITERIA", styles["q_sublabel"]),
                    Paragraph(_p_text(q.get("correct_answer"), "—"), styles["q_correct"]),
                ],
                "",
            ])

            # Coding test cases summary & breakdown
            if q_type.upper() == "CODE":
                passed_tc = q.get("passed", 0)
                total_tc = q.get("total", 0)
                tc_flowables = [
                    Paragraph(
                        f"<b>Verdict:</b> {_p_text(q.get('verdict'), 'Completed')}    "
                        f"<b>Test Cases:</b> {passed_tc} / {total_tc} Passed",
                        styles["tc_text"],
                    )
                ]
                test_results = q.get("test_results") or []
                if isinstance(test_results, list) and test_results:
                    tc_rows = []
                    for tc_idx, tc in enumerate(test_results, start=1):
                        if not isinstance(tc, dict):
                            continue
                        tc_passed = (tc.get("status") == "pass") or (tc.get("passed") is True)
                        tc_status_txt = tc.get("status") or ("Passed" if tc_passed else "Failed")
                        tc_rows.append([
                            Paragraph(f"<b>Test Case #{tc_idx}:</b> {_p_text(tc_status_txt)}", styles["tc_text"]),
                            Paragraph(
                                "<b>PASSED</b>" if tc_passed else "<b>FAILED</b>",
                                ParagraphStyle(
                                    f"TCBadge{idx}_{tc_idx}", parent=styles["tc_text"],
                                    textColor=PASS_GREEN_DARK if tc_passed else FAIL_RED_DARK,
                                    alignment=TA_RIGHT,
                                ),
                            ),
                        ])
                    if tc_rows:
                        tc_table = Table(tc_rows, colWidths=[(usable_width - 24) * 0.78, (usable_width - 24) * 0.22])
                        tc_styles = [
                            ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
                            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
                            ("LEFTPADDING", (0, 0), (-1, -1), 6),
                            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                            ("TOPPADDING", (0, 0), (-1, -1), 3),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                        ]
                        for r_i, tc in enumerate([t for t in test_results if isinstance(t, dict)]):
                            r_pass = (tc.get("status") == "pass") or (tc.get("passed") is True)
                            tc_styles.append(("BACKGROUND", (0, r_i), (-1, r_i), PASS_BG if r_pass else FAIL_BG))
                        tc_table.setStyle(TableStyle(tc_styles))
                        tc_flowables.append(Spacer(1, 1.5 * mm))
                        tc_flowables.append(tc_table)
                card_rows.append([tc_flowables, ""])

            q_table = Table(card_rows, colWidths=[usable_width * 0.65, usable_width * 0.35])
            q_style = [
                ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                ("BACKGROUND", (0, 0), (-1, 0), SLATE_50),
                ("BACKGROUND", (0, 1), (-1, 1), SLATE_50),
                ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
                ("LINEBEFORE", (0, 0), (0, -1), 3.5, accent_color),
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, SLATE_200),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 9),
                ("RIGHTPADDING", (0, 0), (-1, -1), 9),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
            # Span rows 1..end across both columns
            for r_i in range(1, len(card_rows)):
                q_style.append(("SPAN", (0, r_i), (1, r_i)))
            q_table.setStyle(TableStyle(q_style))

            # Keep shorter cards together so they don't split awkwardly across pages;
            # large coding questions with long code/test cases can flow cleanly if > 1 page.
            if parsed_code and len(str(parsed_code.get("code") or "")) > 1200:
                story.append(q_table)
            else:
                story.append(KeepTogether([q_table]))
            story.append(Spacer(1, 3 * mm))

    generated_at = datetime.now().strftime("%d %b %Y %I:%M %p")
    doc.build(
        story,
        canvasmaker=lambda *args, **kwargs: _NumberedCanvas(
            *args,
            report_title=f"Student Detailed Report • {test_title}",
            generated_at=generated_at,
            **kwargs,
        ),
    )
    return buffer.getvalue()
