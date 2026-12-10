"""Premium, multi-page PDF builder for customer quotations.

Reused by the reports router (download) and the quotations router (email
attachment). Keeps the visual design consistent across every channel.
"""
from __future__ import annotations

import base64
import io
import logging
from pathlib import Path

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from ..assets.images import LOGO_PNG_B64
from ..config import BASE_DIR
from ..models import Quotation
from .gcs import get_stamp_bytes

logger = logging.getLogger(__name__)


def _b64_image_reader(b64_string: str) -> ImageReader:
    """Create a ReportLab ImageReader from a base64-encoded PNG."""
    return ImageReader(io.BytesIO(base64.b64decode(b64_string)))


def _asset_path(rel_path: str) -> Path | None:
    """Resolve a public asset. Backend-bundled assets are checked first so the
    PDF builder works even when frontend/dist is missing or in a different
    location in the deployed container."""
    module_dir = Path(__file__).resolve().parent
    candidates = [
        # Backend-bundled copy (most reliable in production).
        module_dir / "assets" / rel_path,
        module_dir / "assets" / Path(rel_path).name,
        # Frontend build / public folders (local dev and full-stack builds).
        BASE_DIR / "frontend" / "dist" / rel_path,
        BASE_DIR / "frontend" / "public" / rel_path,
        BASE_DIR / "frontend" / "dist" / "assets" / Path(rel_path).name,
        BASE_DIR / "frontend" / "public" / "assets" / Path(rel_path).name,
    ]
    for p in candidates:
        if p.exists():
            logger.info("PDF asset resolved: %s -> %s", rel_path, p)
            return p
    logger.warning("PDF asset not found: %s (tried: %s)", rel_path, [str(c) for c in candidates])
    return None


def _indian_number(value, decimals: int = 2) -> str:
    """Group digits the Indian way (1,44,200.00) instead of 144,200.00."""
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "0.00" if decimals else "0"
    negative = n < 0
    s = f"{abs(n):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        whole = ",".join(groups + [last3])
    out = whole + (("." + frac) if decimals else "")
    return ("-" if negative else "") + out


def _fmt_num(v) -> str:
    """Format a numeric value with two decimals (Indian grouping); blank for None."""
    if v is None or v == "":
        return ""
    try:
        return _indian_number(v, 2)
    except (TypeError, ValueError):
        return str(v)


def _money(v) -> str:
    """Money cell: always two decimals, Indian grouping."""
    return _indian_number(v, 2)


def _fmt_qty(v) -> str:
    """Quantity cell: keep two decimals only when they are meaningful."""
    s = _fmt_num(v)
    return s[:-3] if s.endswith(".00") else s


def _fmt_tax(v) -> str:
    """Display the tax percentage the user entered on the line (original PDF
    format, e.g. 18 -> '18.00%'); blank when not set. Display-only value."""
    if v is None or v == "":
        return ""
    try:
        return f"{float(v):.2f}%"
    except (TypeError, ValueError):
        return str(v)


def _esc(v) -> str:
    """Escape text for ReportLab Paragraph markup."""
    return (str(v or "")).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _line_tax_amount(line) -> float:
    """Item-wise tax amount derived from the line's own stored tax rate.

    No tax rate is hardcoded: the value comes from QuotationLine.tax_percent.
    The line amount is the existing pre-tax amount (qty x price, post-discount).
    """
    try:
        rate = float(line.tax_percent) if line.tax_percent is not None else 0.0
    except (TypeError, ValueError):
        rate = 0.0
    try:
        amount = float(line.amount or 0)
    except (TypeError, ValueError):
        amount = 0.0
    return round(amount * rate / 100.0, 2)


def _default_company_values(q: Quotation) -> dict:
    """Return company details, falling back to known Kalika defaults only when
    the quotation itself does not contain an override."""
    return {
        "name": q.company_name or "KALIKA ENTERPRISES",
        "address": q.company_address or "Plot No. M-59, MIDC, AHMEDNAGAR",
        "website": q.company_website or "www.kalikaindia.com",
        "phone": q.company_phone or "+91 9405536016",
        "email": q.contact_email or "info@kalikaindia.com",
    }


def _header_footer(canvas, doc, company: dict, q: Quotation):
    """Draw a compact corporate header on every page and a subtle footer."""
    canvas.saveState()
    width, height = landscape(A4)  # A4 landscape (297 x 210 mm)

    # Logo: prefer embedded base64 asset so it works in any deployment.
    try:
        canvas.drawImage(
            _b64_image_reader(LOGO_PNG_B64), 16 * mm, height - 26 * mm,
            width=30 * mm, height=14 * mm, preserveAspectRatio=True, mask="auto",
        )
    except Exception as exc:
        logger.warning("Failed to draw embedded logo: %s", exc)
        logo_path = _asset_path("Kalika_logo.png")
        if logo_path:
            try:
                canvas.drawImage(
                    str(logo_path), 16 * mm, height - 26 * mm,
                    width=30 * mm, height=14 * mm, preserveAspectRatio=True, mask="auto",
                )
            except Exception as exc2:
                logger.warning("Failed to draw logo in PDF header: %s", exc2)

    # Company info block
    canvas.setFont("Helvetica-Bold", 12)
    canvas.setFillColor(colors.HexColor("#1e3a8a"))
    canvas.drawRightString(width - 16 * mm, height - 16 * mm, company["name"])

    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#475569"))
    y = height - 20.5 * mm
    for line in [
        company["address"],
        f"Phone: {company['phone']}  |  Email: {company['email']}  |  Web: {company['website']}",
    ]:
        canvas.drawRightString(width - 16 * mm, y, line)
        y -= 4 * mm

    # Decorative accent line
    canvas.setStrokeColor(colors.HexColor("#f59e0b"))
    canvas.setLineWidth(1)
    canvas.line(16 * mm, height - 30 * mm, width - 16 * mm, height - 30 * mm)

    # Footer
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#64748b"))
    canvas.drawCentredString(
        width / 2, 12 * mm,
        f"Quotation {q.quotation_no} Rev. {q.revision}  |  {company['name']}",
    )
    canvas.drawRightString(width - 16 * mm, 12 * mm, f"Page {doc.page}")

    canvas.restoreState()


def build_quotation_pdf_bytes(q: Quotation, include_tax: bool = True) -> bytes:
    """Generate a professional, print-ready, multi-page A4 landscape quotation PDF.

    The original 9 line-item columns are kept in BOTH modes:
    #, Description, HSN, Qty, UOM, Price (INR), Lead Time, Amount, Tax.
    The Tax column always displays the tax percentage stored on the line
    (exactly the rate the user entered) - it is display-only, not a computed
    amount.

    include_tax=True (default): additionally show a tax summary (Tax Amount)
    and the grand total including tax, calculated from each line's own
    tax_percent.
    include_tax=False: show the Tax column as-is but perform no tax
    calculation / no tax summary; the subtotal is the final total.

    No tax rate is hardcoded and stored quotation totals are never modified.
    """
    buf = io.BytesIO()
    page = landscape(A4)
    usable_width = page[0] - 32 * mm  # 16 mm margins on each side
    doc = SimpleDocTemplate(
        buf,
        pagesize=page,
        rightMargin=16 * mm,
        leftMargin=16 * mm,
        topMargin=32 * mm,
        bottomMargin=16 * mm,
    )

    styles = getSampleStyleSheet()
    style_title = ParagraphStyle(
        "QuotationTitle", parent=styles["Heading1"], fontSize=18,
        textColor=colors.HexColor("#1e3a8a"), spaceAfter=6,
        alignment=1, leading=22, fontName="Helvetica-Bold",
    )
    style_heading = ParagraphStyle(
        "SectionHeading", parent=styles["Heading3"], fontName="Helvetica-Bold",
        fontSize=10.5, textColor=colors.HexColor("#1e3a8a"), spaceAfter=3, spaceBefore=2,
    )
    style_normal = ParagraphStyle(
        "QuotationNormal", parent=styles["Normal"], fontSize=9.5,
        leading=13, textColor=colors.HexColor("#334155"),
    )
    style_small = ParagraphStyle(
        "QuotationSmall", parent=styles["Normal"], fontSize=8,
        leading=11, textColor=colors.HexColor("#475569"),
    )
    style_wrap = ParagraphStyle(
        "WrapCell", parent=styles["Normal"], fontSize=8, leading=10.5,
        splitLongWords=1, textColor=colors.HexColor("#1e293b"),
    )
    style_sign = ParagraphStyle(
        "Signatory", parent=styles["Normal"], fontSize=9,
        leading=12, alignment=1, textColor=colors.HexColor("#1e293b"),
    )
    style_sign_small = ParagraphStyle(
        "SignatorySmall", parent=styles["Normal"], fontSize=8,
        leading=10, alignment=1, textColor=colors.HexColor("#475569"),
    )

    company = _default_company_values(q)
    story = []

    # Document title
    story.append(Paragraph("QUOTATION", style_title))

    # Metadata grid (balanced across the landscape width)
    meta_data = [
        ["Quote No.", f"{q.quotation_no}  (Rev. {q.revision})", "Quote Date", str(q.quote_date or "—")],
        ["Valid Until", str(q.valid_until or "—"), "Customer ID", str(q.customer_id or "—")],
        ["Approved By", q.approved_by or "—", "Contact Email", company["email"]],
    ]
    meta_table = Table(meta_data, colWidths=[30 * mm, 102.5 * mm, 30 * mm, 102.5 * mm])
    meta_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#f1f5f9")),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#334155")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 6))

    # Customer block
    story.append(Paragraph("Billed To", style_heading))
    customer_lines = [
        f"<b>{_esc(q.customer_name or '—')}</b>",
        _esc(q.customer_address or ""),
        f"Contact: {_esc(q.customer_contact or '—')}",
        f"Email: {_esc(q.customer_email or '—')}",
    ]
    if q.customer_gstin:
        customer_lines.append(f"GSTIN: {_esc(q.customer_gstin)}")
    story.append(Paragraph("<br/>".join(filter(None, customer_lines)), style_normal))
    story.append(Spacer(1, 8))

    # ---- Line items ----------------------------------------------------
    story.append(Paragraph("Line Items", style_heading))

    # Original column layout is identical in both PDF options. The Tax column
    # is kept and always shows the user-entered tax percentage (display-only).
    headers = ["#", "Description", "HSN", "Qty", "UOM", "Price (INR)", "Lead Time", "Amount", "Tax"]
    col_widths = [10 * mm, 78 * mm, 20 * mm, 16 * mm, 16 * mm, 32 * mm, 24 * mm, 34 * mm, 35 * mm]
    right_cols = {3, 5, 7}
    center_cols = {0, 2, 4, 6, 8}

    rows = []
    subtotal = 0.0
    tax_total = 0.0
    for idx, ln in enumerate(q.lines, start=1):
        amount = float(ln.amount or 0)
        line_tax = _line_tax_amount(ln)
        subtotal += amount
        tax_total += line_tax
        rows.append([
            str(idx),
            Paragraph(_esc(ln.description or "—").replace("\n", "<br/>"), style_wrap),
            ln.hsn_code or "—",
            _fmt_qty(ln.quantity),
            ln.uom or "—",
            _money(ln.price),
            ln.lead_time or "—",
            _money(amount),
            _fmt_tax(ln.tax_percent),
        ])

    subtotal = round(subtotal, 2)
    tax_total = round(tax_total, 2)
    grand_total = round(subtotal + tax_total, 2)

    if rows:
        line_table = Table([headers] + rows, repeatRows=1, splitByRow=1, colWidths=col_widths)
        ts = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, 0), 8.5),
            ("FONTSIZE", (0, 1), (-1, -1), 8),
            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
            ("TEXTCOLOR", (0, 1), (-1, -1), colors.HexColor("#1e293b")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (1, 0), (1, -1), "LEFT"),
            ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#94a3b8")),
            ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#1e3a8a")),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ]
        for c in right_cols:
            ts.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
        for c in center_cols:
            ts.append(("ALIGN", (c, 0), (c, -1), "CENTER"))
        line_table.setStyle(TableStyle(ts))
        story.append(line_table)
    else:
        story.append(Paragraph("No line items.", style_normal))

    # ---- Summary tables ------------------------------------------------
    # With tax: two separate tables (Subtotal; Tax Amount + Total with Tax).
    # Without tax: tax is NOT calculated, so only one table showing the
    # subtotal as the final total. The Tax column above stays in both cases.
    story.append(Spacer(1, 8))
    label_w, value_w = 55 * mm, 40 * mm
    summary_x = usable_width - (label_w + value_w)

    def _summary_table(data, bold_last=False, highlight_last=False):
        t = Table(data, colWidths=[label_w, value_w])
        st = [
            ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#334155")),
            ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f8fafc")),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]
        if bold_last:
            st.append(("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"))
        if highlight_last:
            st += [
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#1e3a8a")),
                ("TEXTCOLOR", (0, -1), (-1, -1), colors.white),
                ("FONTSIZE", (0, -1), (-1, -1), 9.5),
            ]
        t.setStyle(TableStyle(st))
        wrapper = Table([["", t]], colWidths=[summary_x, label_w + value_w])
        wrapper.setStyle(TableStyle([
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        return wrapper

    if include_tax:
        # Table 1: Subtotal
        story.append(_summary_table([["Subtotal", _money(subtotal)]]))
        # Table 2: Tax Amount + Total Amount with Tax
        story.append(Spacer(1, 4))
        story.append(_summary_table([
            ["Tax Amount", _money(tax_total)],
            ["Total Amount with Tax", _money(grand_total)],
        ], bold_last=True, highlight_last=True))
    else:
        # No tax summary; subtotal is presented as the final total.
        story.append(_summary_table([
            ["Subtotal", _money(subtotal)],
            ["Total Amount", _money(subtotal)],
        ], bold_last=True, highlight_last=True))

    # ---- Closing block: terms on the left, signatory stamp on the right ----
    # Keeping these side by side (and grouped with the contact note) avoids a
    # nearly-empty trailing page on long multi-page quotations.
    stamp_img = None
    stamp_bytes = get_stamp_bytes()
    if stamp_bytes:
        try:
            with PILImage.open(io.BytesIO(stamp_bytes)) as probe:
                img_w, img_h = probe.size
            # Fixed width, aspect-preserving height (never stretch the stamp).
            stamp_w = 22 * mm
            stamp_img = Image(io.BytesIO(stamp_bytes), width=stamp_w,
                              height=stamp_w * img_h / img_w)
        except Exception as exc:
            logger.warning("Failed to load company stamp for PDF: %s", exc)

    signatory_inner = Table(
        [
            [stamp_img or ""],
            [Paragraph("<b>Authorized Signatory</b>", style_sign)],
            [Paragraph(f"For {_esc(company['name'])}", style_sign_small)],
        ],
        colWidths=[48 * mm],
    )
    signatory_inner.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))

    sign_col_w = 52 * mm
    terms_col_w = usable_width - sign_col_w - 8 * mm
    if q.terms:
        terms_inner = Table(
            [
                [Paragraph(_esc("Terms & Conditions"), style_heading)],
                [Paragraph(_esc(q.terms).replace("\n", "<br/>"), style_small)],
            ],
            colWidths=[terms_col_w],
        )
        terms_inner.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        left_cell = terms_inner
    else:
        left_cell = ""

    closing_table = Table(
        [[left_cell, signatory_inner]],
        colWidths=[usable_width - sign_col_w, sign_col_w],
    )
    closing_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "CENTER"),
        ("LEFTPADDING", (0, 0), (0, 0), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    contact_note = Paragraph(
        f"If you have any questions about this price quote, please contact {_esc(company['email'])}",
        style_small,
    )
    story.append(Spacer(1, 6))
    story.append(KeepTogether([closing_table, Spacer(1, 2), contact_note]))

    doc.build(
        story,
        onFirstPage=lambda c, d: _header_footer(c, d, company, q),
        onLaterPages=lambda c, d: _header_footer(c, d, company, q),
    )
    pdf = buf.getvalue()
    buf.close()
    return pdf
