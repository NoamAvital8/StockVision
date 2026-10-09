"""Append the October 2026 API-key and self-chat report update exactly once."""

from __future__ import annotations

import argparse
import io
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


MARKER = "Appendix D. 9 October 2026 API and self-chat update"
NAVY = HexColor("#17324D")
BLUE = HexColor("#2F75B5")
PALE_BLUE = HexColor("#EDF3F8")
PALE_GREEN = HexColor("#E8F3EC")


def _appendix(page_size: tuple[float, float]) -> bytes:
    buffer = io.BytesIO()
    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "Body",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13.5,
        textColor=NAVY,
        spaceAfter=8,
        alignment=TA_LEFT,
    )
    heading = ParagraphStyle(
        "Heading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        textColor=BLUE,
        spaceBefore=8,
        spaceAfter=8,
    )
    title = ParagraphStyle(
        "Title",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=19,
        leading=24,
        textColor=BLUE,
        spaceAfter=14,
    )
    small = ParagraphStyle("Small", parent=body, fontSize=8.2, leading=11)
    table_cell = ParagraphStyle(
        "TableCell", parent=small, fontSize=8.0, leading=10.2, textColor=NAVY
    )
    table_first = ParagraphStyle(
        "TableFirst", parent=table_cell, fontName="Helvetica-Bold"
    )
    table_header = ParagraphStyle(
        "TableHeader",
        parent=table_first,
        textColor=HexColor("#FFFFFF"),
    )
    document = SimpleDocTemplate(
        buffer,
        pagesize=page_size,
        leftMargin=0.72 * inch,
        rightMargin=0.72 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=MARKER,
        author="StockVision project team",
    )
    story = [
        Paragraph(MARKER, title),
        Paragraph(
            "This appendix is part of the final report and supersedes earlier test-count "
            "summaries where they differ. It documents the repository and deployed-site "
            "feature added after the 1 September report baseline.",
            body,
        ),
        Paragraph("D.1 Implemented behavior", heading),
        Paragraph(
            "Each verified account can create exactly one active API key from the account "
            "page. The complete key is shown only in the creation response; StockVision "
            "stores a SHA-256 digest and a short display prefix. Creating another key rotates "
            "the credential, and revocation invalidates it immediately.",
            body,
        ),
        Paragraph(
            "POST /api/v1/messages accepts a Bearer key and a JSON object containing an exact "
            "recipient username, a 1-2,000 character text message and a caller-generated UUID "
            "idempotency key. It sends to another verified user or to the key owner. An exact "
            "retry returns the original message; UUID reuse for different content is rejected.",
            body,
        ),
        Paragraph(
            "Self-chat is a first-class private conversation. Self-messages are immediately "
            "read and create no Push notification. The owner can permanently delete one or "
            "all self-messages. Temporary mode applies only to messages created after it is "
            "enabled; those rows expire seven days after creation. Earlier messages remain "
            "permanent. Expired content is hidden at the exact deadline and physically purged, "
            "including media, by a five-minute production cleanup cycle.",
            body,
        ),
        Paragraph("D.2 API contract", heading),
    ]
    raw_table_data = [
        ["Input / response", "Defined behavior"],
        ["Authorization", "Authorization: Bearer sv_live_... over HTTPS"],
        ["JSON fields", "recipient, message, idempotency_key; unknown fields rejected"],
        ["201 / 200", "Created message / exact idempotent retry"],
        ["400 / 401 / 404", "Invalid body / invalid key / unavailable recipient"],
        ["409 / 415 / 429 / 503", "UUID conflict / wrong media type / quota / temporary outage"],
    ]
    table_data = [
        [
            Paragraph(str(value), table_header if row_index == 0 else (table_first if column_index == 0 else table_cell))
            for column_index, value in enumerate(row)
        ]
        for row_index, row in enumerate(raw_table_data)
    ]
    table = Table(table_data, colWidths=[1.55 * inch, page_size[0] - 3.0 * inch])
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), HexColor("#FFFFFF")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (0, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, 1), (0, -1), PALE_BLUE),
                ("GRID", (0, 0), (-1, -1), 0.4, HexColor("#B7C7D6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.2),
                ("LEADING", (0, 0), (-1, -1), 10.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.extend(
        [
            table,
            PageBreak(),
            Paragraph("D.3 Security, retention and risk assessment", title),
            Paragraph(
                "API keys have at least 256 bits of random material and are never recoverable "
                "from the database. Bearer requests are text-only, reject extra JSON fields, "
                "use per-key and per-IP rate limits, and share the durable 200 successful sends "
                "per account per rolling 24-hour quota with browser chat. Account deletion "
                "cascades to the API-key row.",
                body,
            ),
            Paragraph(
                "Deleting a self-message removes its body and attachment reference immediately. "
                "A content-free sender/timestamp quota row may remain for no more than the active "
                "24-hour window so deletion cannot reset abuse limits. Ordinary two-user messages "
                "cannot be deleted through self-chat endpoints. Expired media is denied before "
                "serving even if a cleanup attempt is temporarily delayed.",
                body,
            ),
            Paragraph(
                "Residual risks are bearer-key theft, automated message abuse and temporary "
                "cleanup delay during database outage. Controls are once-only display, digest-only "
                "storage, HTTPS, immediate rotation/revocation, bounded validation, idempotency, "
                "rate and durable quotas, no API attachments, exact-time read filtering, sanitized "
                "errors and periodic retry. Users must keep keys outside source control and rotate "
                "a key after suspected disclosure.",
                body,
            ),
            Paragraph("D.4 Verification evidence", heading),
            Paragraph(
                "The final deterministic local regression completed with 865 passed, 8 skipped, "
                "0 warnings and 0 failures in 290.20 seconds from 873 collected cases. The eight "
                "skips are environment-specific PostgreSQL or live-provider cases and are not "
                "represented as local passes.",
                body,
            ),
        ]
    )
    raw_evidence = [
            ["Test scope", "Evidence"],
            ["Key lifecycle", "Single active row, digest-only storage, once-only reveal, rotation, revocation and last-use update"],
            ["Message API", "Bearer authentication, other-user and self sends, case-insensitive exact lookup, idempotent retry and controlled 4xx/5xx paths"],
            ["Self-chat", "No unread/Push side effect, existing-message retention, seven-day expiry, individual delete and clear-all authorization"],
            ["Migration / CI", "Legacy SQLite rows survive in-place upgrade; CI checks the new PostgreSQL table, columns, constraints and three-service startup"],
        ]
    evidence_data = [
        [
            Paragraph(str(value), table_header if row_index == 0 else (table_first if column_index == 0 else table_cell))
            for column_index, value in enumerate(row)
        ]
        for row_index, row in enumerate(raw_evidence)
    ]
    evidence = Table(
        evidence_data,
        colWidths=[1.55 * inch, page_size[0] - 3.0 * inch],
    )
    evidence.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), HexColor("#FFFFFF")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (0, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, 1), (0, -1), PALE_GREEN),
                ("GRID", (0, 0), (-1, -1), 0.4, HexColor("#B7C7D6")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.0),
                ("LEADING", (0, 0), (-1, -1), 10.2),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.extend(
        [
            evidence,
            Spacer(1, 12),
            Paragraph(
                "Runtime dependencies did not change: secure token generation and hashing use "
                "Python's standard library, while persistence, limits and chat delivery reuse "
                "the project's existing Flask, SQLAlchemy and Flask-Limiter stack.",
                small,
            ),
        ]
    )
    document.build(story)
    return buffer.getvalue()


def update_report(path: Path) -> bool:
    reader = PdfReader(path)
    marker_index = next(
        (
            index
            for index, page in enumerate(reader.pages)
            if MARKER in (page.extract_text() or "")
        ),
        None,
    )
    first = reader.pages[0]
    page_size = (float(first.mediabox.width), float(first.mediabox.height))
    appendix = PdfReader(io.BytesIO(_appendix(page_size)))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    if marker_index is not None:
        for index in range(len(writer.pages) - 1, marker_index - 1, -1):
            writer.remove_page(index)
    for page in appendix.pages:
        writer.add_page(page)
    temporary = path.with_suffix(".pdf.tmp")
    with temporary.open("wb") as stream:
        writer.write(stream)
    temporary.replace(path)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    arguments = parser.parse_args()
    changed = update_report(arguments.path.expanduser().resolve())
    print("updated" if changed else "already current")


if __name__ == "__main__":
    main()
