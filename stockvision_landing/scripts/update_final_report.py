"""Create a review copy of the StockVision final report with current evidence."""

from __future__ import annotations

import argparse
import hashlib
from io import BytesIO
from pathlib import Path
from pathlib import PurePosixPath
import re
import tempfile
import zipfile
from xml.etree import ElementTree

from docx import Document
from docx.document import Document as DocumentType
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.text.paragraph import Paragraph


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "docs" / "StockVision_Final_Project_Report.docx"
DEFAULT_OUTPUT = ROOT / "docs" / "StockVision_Final_Project_Report_Updated.docx"
NAVY = "17324D"
PALE_BLUE = "EDF3F8"
PALE_GREEN = "E8F3EC"
WORD_NAMESPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
RELATIONSHIP_NAMESPACE = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPE_NAMESPACE = "http://schemas.openxmlformats.org/package/2006/content-types"


def _is_comment_metadata_part(part_name: str) -> bool:
    """Return whether a DOCX package part stores Word comment metadata.

    :param part_name: ZIP member name using forward-slash OOXML paths.
    :return: ``True`` for classic, modern-threaded, or author comment parts.
    """
    if not part_name.startswith("word/"):
        return False
    filename = PurePosixPath(part_name).name.lower()
    return filename.startswith(("comments", "people", "persons"))


def _paragraph_comment_anchors(
    part_name: str,
    root: ElementTree.Element,
) -> tuple[tuple[str, str, str, str, int], ...]:
    """Describe comment anchors by ID, local text context, and character offset.

    The signature is independent of paragraph numbering, so inserting unrelated
    report paragraphs does not look like a moved comment.  It still detects a
    removed or relocated start, end, or reference marker within its paragraph.

    :param part_name: OOXML story-part path containing the parsed XML root.
    :param root: Parsed XML element for a document, header, footer, or note part.
    :return: Ordered semantic signatures for every comment marker in the part.
    """
    paragraph_tag = f"{{{WORD_NAMESPACE}}}p"
    text_tags = {
        f"{{{WORD_NAMESPACE}}}t",
        f"{{{WORD_NAMESPACE}}}delText",
        f"{{{WORD_NAMESPACE}}}instrText",
    }
    marker_names = {
        f"{{{WORD_NAMESPACE}}}commentRangeStart": "start",
        f"{{{WORD_NAMESPACE}}}commentRangeEnd": "end",
        f"{{{WORD_NAMESPACE}}}commentReference": "reference",
    }
    id_attribute = f"{{{WORD_NAMESPACE}}}id"
    signatures: list[tuple[str, str, str, str, int]] = []
    for paragraph in root.iter(paragraph_tag):
        paragraph_text = "".join(
            node.text or "" for node in paragraph.iter() if node.tag in text_tags
        )
        context_hash = hashlib.sha256(paragraph_text.encode("utf-8")).hexdigest()
        offset = 0
        for node in paragraph.iter():
            marker_name = marker_names.get(node.tag)
            if marker_name is not None:
                signatures.append(
                    (
                        part_name,
                        node.get(id_attribute, ""),
                        marker_name,
                        context_hash,
                        offset,
                    )
                )
            if node.tag in text_tags:
                offset += len(node.text or "")
    return tuple(signatures)


def capture_comment_package_state(document_path: Path) -> dict[str, object]:
    """Capture an exact and semantic snapshot of all Word comment plumbing.

    Comment bodies and modern metadata parts are hashed byte-for-byte.  Story
    anchors, main-document relationships, and content-type overrides are also
    recorded so a saved report cannot silently orphan otherwise intact comments.

    :param document_path: Existing DOCX whose comments must be preserved.
    :return: Comparable mapping of part hashes, anchors, relationships, and types.
    :raises ValueError: If a comment-bearing XML package part is malformed.
    """
    with zipfile.ZipFile(document_path) as package:
        names = set(package.namelist())
        metadata_hashes = {
            name: hashlib.sha256(package.read(name)).hexdigest()
            for name in sorted(names)
            if _is_comment_metadata_part(name)
        }
        anchors: list[tuple[str, str, str, str, int]] = []
        for name in sorted(names):
            if (
                not name.startswith("word/")
                or not name.endswith(".xml")
                or _is_comment_metadata_part(name)
            ):
                continue
            try:
                root = ElementTree.fromstring(package.read(name))
            except ElementTree.ParseError as error:
                raise ValueError(f"Malformed Word XML part: {name}") from error
            anchors.extend(_paragraph_comment_anchors(name, root))

        relationships: list[tuple[str, str, str]] = []
        relationship_name = "word/_rels/document.xml.rels"
        if relationship_name in names:
            root = ElementTree.fromstring(package.read(relationship_name))
            relationship_tag = f"{{{RELATIONSHIP_NAMESPACE}}}Relationship"
            for node in root.iter(relationship_tag):
                relationship_type = node.get("Type", "")
                target = node.get("Target", "")
                if "comment" in relationship_type.lower() or _is_comment_metadata_part(
                    f"word/{target.lstrip('/')}"
                ):
                    relationships.append(
                        (node.get("Id", ""), relationship_type, target)
                    )

        content_types: list[tuple[str, str]] = []
        content_types_name = "[Content_Types].xml"
        if content_types_name in names:
            root = ElementTree.fromstring(package.read(content_types_name))
            override_tag = f"{{{CONTENT_TYPE_NAMESPACE}}}Override"
            for node in root.iter(override_tag):
                part_name = node.get("PartName", "")
                content_type = node.get("ContentType", "")
                if (
                    "comment" in part_name.lower()
                    or "people" in part_name.lower()
                    or "person" in part_name.lower()
                ):
                    content_types.append((part_name, content_type))

    return {
        "metadata_hashes": metadata_hashes,
        "anchors": tuple(anchors),
        "relationships": tuple(sorted(relationships)),
        "content_types": tuple(sorted(content_types)),
    }


def verify_comments_preserved(source: Path, output: Path) -> None:
    """Fail unless an updated report preserves every source Word comment.

    :param source: Original commented report used as the editing source.
    :param output: Newly saved report whose package is checked.
    :return: Nothing after exact metadata and semantic anchor checks pass.
    :raises ValueError: If any comment body, metadata part, anchor, relationship,
        or content-type declaration differs after the edit.
    """
    source_state = capture_comment_package_state(source)
    output_state = capture_comment_package_state(output)
    mismatches = [
        name
        for name in source_state
        if source_state[name] != output_state[name]
    ]
    if mismatches:
        raise ValueError(
            "Word comments were not preserved in: " + ", ".join(mismatches)
        )


def restore_comment_metadata_parts(source: Path, output: Path) -> None:
    """Restore every source comment metadata part byte-for-byte after editing.

    ``python-docx`` can reserialize comment-container XML even when it retains all
    comments.  Rebuilding the small DOCX ZIP with the untouched source parts
    preserves reviewer text, authors, dates, threaded IDs, and resolved-state
    metadata exactly while retaining the edited document body from ``output``.

    :param source: Original report containing the authoritative reviewer data.
    :param output: Newly saved report whose comment metadata is restored in place.
    :return: Nothing after rebuilding the output package in memory.
    :raises ValueError: If the source has comment anchors but no comment metadata.
    """
    with zipfile.ZipFile(source) as source_package:
        source_parts = {
            info.filename: (info, source_package.read(info.filename))
            for info in source_package.infolist()
            if _is_comment_metadata_part(info.filename)
        }
        source_anchor_count = len(
            capture_comment_package_state(source)["anchors"]
        )
        if source_anchor_count and not source_parts:
            raise ValueError("The source report has comment anchors without metadata.")

    with zipfile.ZipFile(output) as output_package:
        output_entries = [
            (info, output_package.read(info.filename))
            for info in output_package.infolist()
        ]

    restored_names: set[str] = set()
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as rebuilt_package:
        for info, data in output_entries:
            if _is_comment_metadata_part(info.filename):
                source_entry = source_parts.get(info.filename)
                if source_entry is None:
                    continue
                source_info, source_data = source_entry
                rebuilt_package.writestr(source_info, source_data)
                restored_names.add(info.filename)
            else:
                rebuilt_package.writestr(info, data)
        for name in sorted(source_parts.keys() - restored_names):
            source_info, source_data = source_parts[name]
            rebuilt_package.writestr(source_info, source_data)
    output.write_bytes(buffer.getvalue())


def parse_arguments() -> argparse.Namespace:
    """Parse report paths and the verified pytest result.

    :return: Validated command-line namespace used to build the review copy.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--passed", type=int, required=True)
    parser.add_argument("--skipped", type=int, required=True)
    parser.add_argument("--warnings", type=int, required=True)
    parser.add_argument("--seconds", type=float, required=True)
    arguments = parser.parse_args()
    for field_name in ("passed", "skipped", "warnings"):
        if getattr(arguments, field_name) < 0:
            parser.error(f"--{field_name} must be non-negative")
    if arguments.seconds <= 0:
        parser.error("--seconds must be positive")
    return arguments


def replace_exact_paragraph(
    document: DocumentType,
    old_text: str,
    new_text: str,
) -> None:
    """Replace one exact report paragraph or accept its current replacement.

    :param document: Loaded source report.
    :param old_text: Exact current paragraph text to find.
    :param new_text: Replacement text for the updated report.
    :return: Nothing after replacing or confirming exactly one current paragraph.
    :raises ValueError: If neither state occurs exactly once or either is repeated.
    """
    matches = [paragraph for paragraph in document.paragraphs if paragraph.text == old_text]
    if len(matches) == 1:
        matches[0].text = new_text
        return
    current_matches = [
        paragraph for paragraph in document.paragraphs if paragraph.text == new_text
    ]
    if len(matches) != 0 or len(current_matches) != 1:
        raise ValueError(
            "Expected one original or already-updated paragraph, found "
            f"{len(matches)} original and {len(current_matches)} current: "
            f"{old_text[:80]}"
        )


def replace_versioned_paragraph(
    document: DocumentType,
    versions: tuple[str, ...],
) -> None:
    """Replace exactly one known historical paragraph with its latest version.

    :param document: Loaded report containing one supported text version.
    :param versions: Ordered original, intermediate, and final paragraph texts.
    :return: Nothing after normalizing the matched paragraph to the final text.
    :raises ValueError: If no version or more than one version is present.
    """
    if len(versions) < 2 or len(set(versions)) != len(versions):
        raise ValueError("Paragraph versions must contain distinct history.")
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text in versions
    ]
    if len(matches) != 1:
        raise ValueError(
            "Expected exactly one known paragraph version, found "
            f"{len(matches)} for {versions[0][:80]}"
        )
    matches[0].text = versions[-1]


def replace_text_everywhere(
    document: DocumentType,
    old_text: str,
    new_text: str,
) -> int:
    """Replace a literal fragment in body paragraphs and table cells.

    :param document: Loaded source report.
    :param old_text: Literal fragment whose stale value must be removed.
    :param new_text: Current evidence text inserted in its place.
    :return: Number of paragraphs or cells that contained the old fragment.
    """
    replacements = 0
    for paragraph in document.paragraphs:
        if old_text in paragraph.text:
            paragraph.text = paragraph.text.replace(old_text, new_text)
            replacements += 1
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    if old_text in paragraph.text:
                        paragraph.text = paragraph.text.replace(old_text, new_text)
                        replacements += 1
    return replacements


def replace_regex_everywhere(
    document: DocumentType,
    pattern: str,
    replacement: str,
) -> int:
    """Replace matching report text in body paragraphs and table cells.

    :param document: Loaded report whose previous generated values are updated.
    :param pattern: Regular expression matching one or more complete text values.
    :param replacement: Literal current text inserted for every match.
    :return: Number of paragraphs or cells changed by the expression.
    :raises re.error: If ``pattern`` is not a valid regular expression.
    """
    expression = re.compile(pattern)
    replacements = 0
    paragraphs = list(document.paragraphs)
    paragraphs.extend(
        paragraph
        for table in document.tables
        for row in table.rows
        for cell in row.cells
        for paragraph in cell.paragraphs
    )
    for paragraph in paragraphs:
        updated_text, count = expression.subn(replacement, paragraph.text)
        if count:
            paragraph.text = updated_text
            replacements += 1
    return replacements


def replace_unique_prefixed_paragraph(
    document: DocumentType,
    prefix: str,
    replacement: str,
) -> None:
    """Replace the only body paragraph beginning with a stable report prefix.

    :param document: Loaded report containing the generated evidence sentence.
    :param prefix: Stable leading text that identifies the paragraph uniquely.
    :param replacement: Complete current paragraph text.
    :return: Nothing after replacing exactly one matching paragraph.
    :raises ValueError: If the prefix is absent or occurs in multiple paragraphs.
    """
    matches = [
        paragraph for paragraph in document.paragraphs
        if paragraph.text.startswith(prefix)
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one paragraph beginning {prefix!r}, found {len(matches)}."
        )
    matches[0].text = replacement


def replace_unique_containing_paragraph(
    document: DocumentType,
    fragment: str,
    replacement: str,
) -> None:
    """Replace the only body paragraph containing a stable report fragment.

    :param document: Loaded report containing generated explanatory prose.
    :param fragment: Stable internal text identifying the paragraph uniquely.
    :param replacement: Complete current paragraph text.
    :return: Nothing after replacing exactly one matching paragraph.
    :raises ValueError: If the fragment is absent or repeated.
    """
    matches = [
        paragraph for paragraph in document.paragraphs
        if fragment in paragraph.text
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one paragraph containing {fragment!r}, found {len(matches)}."
        )
    matches[0].text = replacement


def ensure_contents_entry(document: DocumentType) -> None:
    """Ensure the new appendix appears once in the manual contents list.

    :param document: Loaded report containing the Appendix B contents entry.
    :return: Nothing after retaining or inserting one Appendix C entry.
    :raises ValueError: If either expected contents entry is absent or repeated.
    """
    current_matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == "Appendix C. 24 August implementation update"
            and paragraph.style.name != "Heading 1"
        )
    ]
    if len(current_matches) == 1:
        return
    if current_matches:
        raise ValueError(
            f"Expected at most one Appendix C contents entry, found {len(current_matches)}"
        )
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text
            == "Appendix B. Reproduction commands and evidence sources"
            and paragraph.style.name != "Heading 1"
        )
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one Appendix B contents entry, found {len(matches)}"
        )
    source = matches[0]
    new_xml = OxmlElement("w:p")
    source._p.addnext(new_xml)
    inserted = Paragraph(new_xml, source._parent)
    inserted.style = source.style
    inserted.add_run("Appendix C. 24 August implementation update")


def has_update_appendix(document: DocumentType) -> bool:
    """Return whether the report already contains the generated Appendix C.

    :param document: Loaded report whose heading structure is inspected.
    :return: ``True`` when exactly one Appendix C heading already exists.
    :raises ValueError: If duplicate Appendix C headings are present.
    """
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == "Appendix C. 24 August implementation update"
            and paragraph.style.name == "Heading 1"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} Appendix C headings.")
    return len(matches) == 1


def has_account_signal_update(document: DocumentType) -> bool:
    """Return whether the account/signal correction section already exists.

    :param document: Loaded final report whose headings are inspected.
    :return: ``True`` when exactly one generated C.4 heading exists.
    :raises ValueError: If the heading is duplicated.
    """
    heading = "C.4 Account deletion and BUY-signal correction"
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text == heading and paragraph.style.name == "Heading 2"
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.4 account/signal headings.")
    return len(matches) == 1


def has_forum_retention_update(document: DocumentType) -> bool:
    """Return whether the anonymous forum-retention section already exists.

    :param document: Loaded final report whose headings are inspected.
    :return: ``True`` when exactly one generated C.5 heading exists.
    :raises ValueError: If the heading is duplicated.
    """
    heading = "C.5 Anonymous forum-history retention"
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text == heading and paragraph.style.name == "Heading 2"
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.5 forum-retention headings.")
    return len(matches) == 1


def set_cell_fill(cell: object, color: str) -> None:
    """Apply a solid background color to one Word table cell.

    :param cell: ``python-docx`` table cell whose XML properties are updated.
    :param color: Six-character hexadecimal fill color without ``#``.
    :return: Nothing after applying the cell shading.
    """
    table_cell = cell
    properties = table_cell._tc.get_or_add_tcPr()
    shading = properties.find(qn("w:shd"))
    if shading is None:
        shading = OxmlElement("w:shd")
        properties.append(shading)
    shading.set(qn("w:fill"), color)


def repeat_table_header(row: object) -> None:
    """Mark one table row as a repeating header for paginated rendering.

    :param row: ``python-docx`` row containing accessible column headings.
    :return: Nothing after adding the Word header-row property.
    """
    row_properties = row._tr.get_or_add_trPr()
    repeat = OxmlElement("w:tblHeader")
    repeat.set(qn("w:val"), "true")
    row_properties.append(repeat)


def add_feature_test_table(document: DocumentType) -> None:
    """Append the current feature-to-test evidence matrix.

    :param document: Updated final report receiving the table.
    :return: Nothing after adding and styling the evidence table.
    """
    rows = (
        (
            "Israel time",
            "Winter UTC+2, summer UTC+3, aware/naive values, support pages, forum pages, stock timestamps and support email.",
            "Invalid timestamp/format types fail explicitly; source guards prevent raw UTC formatting from returning.",
        ),
        (
            "Support workflow",
            "Five open requests allowed, fixed request frees a slot, optional 1,000-character note, escaped owner display and durable notification.",
            "Sixth open request 409; simultaneous fifth-slot race accepts one; non-text note 400; oversized note 413; missing/repeated/transaction failures preserve open state.",
        ),
        (
            "Forum anti-spam",
            "Ten discussions per rolling 24 hours and ten comments per user/discussion, isolated by user/thread and retained after content deletion.",
            "Eleventh creation 429 without post/comment/event; DB failure 503; invalid types rejected before string operations; mixed reactions share a budget.",
        ),
        (
            "Registration CAPTCHA",
            "Always-visible Cloudflare Turnstile widget; successful server verification occurs before user/email creation; readiness and CSP verified.",
            "Missing/rejected proof 400; provider/configuration failure 503; no user or email; official dummy keys require explicit local test mode.",
        ),
        (
            "Real homepage data",
            "One coalesced allowlisted Yahoo Finance batch, date-only trading labels, derived AAPL chart/indicators/latest volume, five real market cards, cache and age-validated model result.",
            "Old/empty/malformed/partial/provider-failure paths show labeled stale-real or unavailable values; missing latest volume/model time is unavailable; static legacy prices and Fear & Greed value are absent.",
        ),
        (
            "Spam audit",
            "Every state-changing route retains an identity/IP route limiter; database caps protect the highest-growth user resources.",
            "Residual risks are documented: process-local counters before replicas, aggregate image/thread storage, inactive push history and distributed bots.",
        ),
    )
    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    headings = ("Feature / control", "Positive evidence", "Negative / failure evidence")
    for index, heading in enumerate(headings):
        cell = table.rows[0].cells[index]
        cell.text = heading
        set_cell_fill(cell, NAVY)
        for run in cell.paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor(255, 255, 255)
            run.font.size = Pt(8)
    repeat_table_header(table.rows[0])
    for values in rows:
        row = table.add_row()
        for index, value in enumerate(values):
            cell = row.cells[index]
            cell.text = value
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            if index == 0:
                set_cell_fill(cell, PALE_BLUE)
                for run in cell.paragraphs[0].runs:
                    run.bold = True
                    run.font.color.rgb = RGBColor.from_string(NAVY)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)
        row.cells[0].width = Inches(1.2)
        row.cells[1].width = Inches(2.65)
        row.cells[2].width = Inches(2.65)


def add_update_appendix(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append the August 2026 implementation and risk-evidence update.

    :param document: Updated final report receiving the new appendix.
    :param result_text: Exact verified pytest result for this working tree.
    :return: Nothing after adding headings, evidence, and risk conclusions.
    """
    document.add_page_break()
    document.add_heading("Appendix C. 24 August implementation update", level=1)
    purpose = document.add_paragraph()
    purpose.add_run("Purpose. ").bold = True
    purpose.add_run(
        "This appendix records the timezone, support, anti-spam, registration "
        "and homepage-data changes added after the original report baseline. "
        "It supersedes older counts or statements only where they conflict."
    )

    evidence = document.add_table(rows=1, cols=1)
    evidence.style = "Table Grid"
    evidence.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = evidence.cell(0, 0)
    set_cell_fill(cell, PALE_GREEN)
    paragraph = cell.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run(f"Verified local result: python -m pytest -q → {result_text}")
    run.bold = True
    run.font.color.rgb = RGBColor.from_string(NAVY)

    document.add_heading("C.1 Feature changes and test evidence", level=2)
    document.add_paragraph(
        "The following matrix distinguishes successful behavior from rejection, "
        "failure and rollback paths. Provider/network boundaries are mocked in "
        "the deterministic suite; operational browser/Docker checks are listed "
        "separately in the verification report."
    )
    add_feature_test_table(document)

    document.add_heading("C.2 Risk-assessment update", level=2)
    risk_points = (
        "Timestamps remain stored as UTC and are converted only for presentation through Asia/Jerusalem. This prevents ambiguous persistence while applying Israel winter/summer offsets correctly.",
        "Most user actions are owner-scoped and independent; application-level parallel programming is not required for ordinary requests. PostgreSQL transactions and user-row locks protect shared quota boundaries.",
        "The primary long-term bottleneck is persistent capacity and database I/O for accounts, forum/support history, notification audit rows and uploaded images. Horizontal web scaling is straightforward after rate-limit state and image/cache storage become shared; PostgreSQL capacity, backup and failover remain separate stateful concerns.",
        "Turnstile adds human proof before account creation and verification email. Registration still has a three-per-hour IP limit and email ownership. The free service has no AI token budget, but challenge-solving bots and distributed sources remain residual risks.",
        "Every current mutation route has a limiter. Durable forum and support caps stop delete/retry bypasses, while shared edge counters, aggregate thread/image limits and abuse monitoring remain production treatments.",
        "Before a reverse proxy is introduced, deployment must define and test the exact trusted proxy-hop count. The application does not blindly trust forwarded headers; otherwise rate limits and Turnstile remote-IP context may see the proxy instead of the visitor.",
        "Homepage provider failure cannot fabricate a price or index. The page uses the last bounded real snapshot with a stale label, or an explicit unavailable state before any successful fetch.",
        "Secrets remain environment-sourced and the real .env is ignored. Passwords are one-way hashed; verification/reset tokens store digests. Emails, usernames, forum/support text and administrator notes are business data protected by authorization rather than hashes and require encrypted production storage/backups.",
        "StockVision uses local predictive machine-learning artifacts, not a hosted generative-AI service. There is no prompt-token maximum or per-token AI charge; compute, memory/storage, market-data, SMTP, Push and hosting quotas are the cost surfaces."
    )
    for point in risk_points:
        document.add_paragraph(point, style="List Bullet")

    document.add_heading("C.3 Configuration, dependencies and CI", level=2)
    for point in (
        "tzdata is installed in both web and prediction images so Asia/Jerusalem conversion works even on minimal containers.",
        "Compose enables Turnstile and real homepage data by default. Local official dummy credentials require TURNSTILE_TEST_MODE=1; production requires real hostname-bound keys and TEST_MODE=0.",
        "CI disables external homepage/CAPTCHA calls, runs mocked positive and fail-closed tests, verifies the resolution-note schema and forum quota tables, then rebuilds the three-service stack and checks a visible official-dummy Turnstile widget without a Siteverify request.",
        "README, .env.example, dependency manifests, test plan and verification report document the controls and their remaining scale/operations limitations."
    ):
        document.add_paragraph(point, style="List Bullet")


def add_account_signal_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append current account-deletion and BUY-correctness evidence.

    :param document: Existing commented report receiving a minimal new section.
    :param result_text: Exact successful full-suite result for the working tree.
    :return: Nothing after adding behavior, failure handling, tests, and CI
        evidence without modifying existing reviewer comments.
    """
    document.add_page_break()
    document.add_heading(
        "C.4 Account deletion and BUY-signal correction",
        level=2,
    )
    document.add_paragraph(
        "Authenticated users can now open Account Settings from their username "
        "and permanently delete their account only after supplying the current "
        "password and exact username. Credentials, sessions, tokens, watchlists, "
        "rules, push subscriptions, notification history, symbol requests, "
        "reactions and quota rows are removed. Support/forum content remains "
        "with NULL ownership. The final administrator is protected from "
        "self-deletion."
    )
    document.add_paragraph(
        "Support requests and forum contributions are intentionally retained to "
        "keep track of team issues and preserve community discussion context. "
        "Their user/author foreign keys become NULL through ON DELETE SET NULL, "
        "and the UI shows Deleted account without the former username or email. "
        "No notification is queued when no owner account exists."
    )
    document.add_paragraph(
        "The reported BUY inconsistency came from comparing unlike historical-"
        "precision displays across two TP/SL strategies with different raw "
        "cutoffs. The UI now presents a threshold-relative Signal Score: every "
        "strategy cutoff maps to 50%, WAIT is below 50%, and BUY is at least "
        "50%. This is relative signal strength, not profit probability. The "
        "snapshot, APIs, stock list/detail, homepage and notification publisher "
        "all derive BUY from meta_score >= cutoff and ignore a contradictory "
        "saved Boolean."
    )

    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    headings = ("Change", "Positive evidence", "Negative / regression evidence")
    for index, heading in enumerate(headings):
        cell = table.rows[0].cells[index]
        cell.text = heading
        set_cell_fill(cell, NAVY)
        for run in cell.paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor(255, 255, 255)
            run.font.size = Pt(8)
    repeat_table_header(table.rows[0])
    rows = (
        (
            "Account deletion",
            "Successful deletion removes credentials/private data, logs out the browser, rejects the old login, and preserves anonymous support/forum history and images.",
            "400 invalid text/confirmation, 403 wrong password, 409 final admin, 503 database rollback, anonymous report queues no notification.",
        ),
        (
            "BUY correctness",
            "Boundary and ranking tests prove every BUY score is at least 50% across unlike strategy cutoffs and every WAIT score is below it.",
            "Boolean contradictions, non-numeric/Boolean/non-finite/out-of-range values, and a higher-raw-WAIT versus lower-raw-BUY regression are covered.",
        ),
    )
    for values in rows:
        row = table.add_row()
        for index, value in enumerate(values):
            cell = row.cells[index]
            cell.text = value
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index == 0:
                set_cell_fill(cell, PALE_BLUE)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)
                    if index == 0:
                        run.bold = True
                        run.font.color.rgb = RGBColor.from_string(NAVY)
        row.cells[0].width = Inches(1.2)
        row.cells[1].width = Inches(2.65)
        row.cells[2].width = Inches(2.65)

    evidence = document.add_paragraph()
    evidence.add_run("Verified evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. The focused "
        "account-deletion/support-retention set also passed against an isolated "
        "PostgreSQL 17 container. CI checks nullable support/forum ownership and "
        "the SET NULL delete rules. requirements.txt is unchanged because the "
        "implementation uses the existing Flask, SQLAlchemy and prediction "
        "dependencies."
    )


def add_forum_retention_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append the account-deletion forum-retention decision and evidence.

    :param document: Existing commented report receiving one concise section.
    :param result_text: Exact successful full-suite result for the working tree.
    :return: Nothing after documenting behavior, rationale, schema, and tests.
    """
    document.add_heading("C.5 Anonymous forum-history retention", level=2)
    document.add_paragraph(
        "Account deletion removes the person's credentials and private account "
        "data, so the former email/password can no longer authenticate. Support "
        "requests, forum discussions, comments/replies and attached post images "
        "remain, but their user/author foreign keys become NULL and every forum "
        "surface displays Deleted account instead of the former identity. Likes, "
        "dislikes, notification destinations and quota/account rows are removed."
    )
    document.add_paragraph(
        "Decision rationale - to keep track: support history must remain useful "
        "to administrators, and public forum threads should not lose context or "
        "other participants' replies when one member leaves. This retains only "
        "already-shared content, not the deleted account or a hidden replacement "
        "identity. New replies remain possible and deliberately skip notification "
        "creation when the original author no longer exists."
    )
    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for index, heading in enumerate(("Acceptance path", "Positive evidence", "Negative / safety evidence")):
        cell = table.rows[0].cells[index]
        cell.text = heading
        set_cell_fill(cell, NAVY)
        for run in cell.paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor(255, 255, 255)
            run.font.size = Pt(8)
    repeat_table_header(table.rows[0])
    evidence_rows = (
        (
            "Delete and sign in",
            "The account row disappears and both support and forum content remain anonymized.",
            "A login attempt with the deleted email/password returns HTTP 401 and creates no session.",
        ),
        (
            "Schema and migration",
            "Fresh and legacy SQLite/PostgreSQL author links are nullable with ON DELETE SET NULL.",
            "Legacy migration preserves post/comment text and runs a foreign-key integrity check.",
        ),
        (
            "Continue discussion",
            "Another user can comment or reply on retained anonymous content.",
            "No notification or delivery is queued for the nonexistent author.",
        ),
    )
    for values in evidence_rows:
        row = table.add_row()
        for index, value in enumerate(values):
            cell = row.cells[index]
            cell.text = value
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            if index == 0:
                set_cell_fill(cell, PALE_BLUE)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)
                    if index == 0:
                        run.bold = True
                        run.font.color.rgb = RGBColor.from_string(NAVY)
    evidence = document.add_paragraph()
    evidence.add_run("Verified evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. CI now checks both "
        "forum author columns and both SET NULL foreign keys. requirements.txt "
        "is unchanged because the migration uses existing SQLAlchemy/SQLite/"
        "PostgreSQL facilities."
    )


def build_updated_report(arguments: argparse.Namespace) -> Path:
    """Load the current report, update stale evidence, and save a review copy.

    :param arguments: Parsed source/output paths and pytest result values.
    :return: Absolute path of the generated Word document.
    :raises FileNotFoundError: If the source report cannot be read.
    :raises ValueError: If the source structure is not the expected baseline.
    """
    source = arguments.source.expanduser().resolve()
    output = arguments.output.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(source)

    document = Document(source)
    document.core_properties.title = "StockVision Final Project Report - Updated"
    document.core_properties.subject = (
        "Application, feature tests, CI evidence and backend risk assessment"
    )
    document.core_properties.keywords = (
        "StockVision, Flask, tests, risk assessment, forum, Turnstile"
    )
    result_text = (
        f"{arguments.passed} passed, {arguments.skipped} skipped, "
        f"{arguments.warnings} warnings in {arguments.seconds:.2f} seconds"
    )
    collected = arguments.passed + arguments.skipped
    appendix_exists = has_update_appendix(document)
    account_signal_update_exists = has_account_signal_update(document)
    forum_retention_update_exists = has_forum_retention_update(document)
    ensure_contents_entry(document)
    replace_unique_prefixed_paragraph(
        document,
        "Evidence baseline:",
        f"Evidence baseline: {result_text}. The deterministic unit tests mock external Turnstile verification; the container smoke uses Cloudflare's official dummy keys to verify a visible widget without calling Siteverify. The post-push GitHub Actions run is checked separately from this pre-commit report build.",
    )
    replace_regex_everywhere(
        document,
        r"^\d+\ncollected test cases$",
        f"{collected}\ncollected test cases",
    )
    replace_regex_everywhere(
        document,
        r"^\d+\npassed locally$",
        f"{arguments.passed}\npassed locally",
    )
    replace_regex_everywhere(
        document,
        r"Result: python -m pytest -q -> \d+ passed, \d+ skipped, \d+ warnings in \d+(?:\.\d+)? seconds \(\d{1,2} [A-Za-z]+ \d{4}\)\.",
        f"Result: python -m pytest -q -> {result_text} (24 August 2026).",
    )
    replace_regex_everywhere(
        document,
        r"Verified local result: python -m pytest -q → \d+ passed, \d+ skipped, \d+ warnings in \d+(?:\.\d+)? seconds",
        f"Verified local result: python -m pytest -q → {result_text}",
    )
    replace_text_everywhere(document, "23 August 2026", "24 August 2026")

    replace_unique_prefixed_paragraph(
        document,
        "Each subsection separates user-visible behavior from positive, negative, edge, concurrency and security verification.",
        f"Each subsection separates user-visible behavior from positive, negative, edge, concurrency and security verification. Network providers are mocked in deterministic tests unless the test is explicitly opt-in or an operational Docker/SMTP check. All listed evidence is present in the repository and was included in the {collected}-case collection.",
    )
    replace_unique_prefixed_paragraph(
        document,
        "Counts are pytest collection counts, including parameterized cases.",
        f"Counts are pytest collection counts, including parameterized cases. Total collected: {collected}; current execution: {arguments.passed} passed and {arguments.skipped} intentionally skipped.",
    )

    warning_fragments = (
        "warnings are SQLAlchemy identity",
        "warnings are non-failing SQLAlchemy warnings",
    )
    warning_fragment = next(
        (
            fragment
            for fragment in warning_fragments
            if any(fragment in paragraph.text for paragraph in document.paragraphs)
        ),
        None,
    )
    if warning_fragment is None:
        raise ValueError("Could not find the generated SQLAlchemy warning paragraph.")
    replace_unique_containing_paragraph(
        document,
        warning_fragment,
        f"The {arguments.warnings} warnings are non-failing SQLAlchemy warnings from deliberate concurrent or duplicate forum-reaction tests. They report either an expected composite-key identity collision or a zero-row delete because another request completed the same toggle first. The assertions confirm the final database invariants and controlled route outcomes; the warnings do not represent failed tests or silent data corruption.",
    )

    replace_exact_paragraph(
        document,
        "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image.",
        "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after deletion.",
    )
    replace_versioned_paragraph(
        document,
        (
            "Authenticated users submit 10-4,000-character plain-text reports. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators see open reports and can atomically mark one fixed, record the close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification. If the owner deletes the account, the report remains with a NULL owner and Deleted account label; closure still succeeds without queuing a notification.",
        ),
    )
    replace_exact_paragraph(
        document,
        "The application initializes a public-only seed/schema, exposes liveness and component-aware readiness, returns a stable JSON error envelope when JSON is preferred, and provides responsive desktop/tablet/phone layouts. Logged-in users do not see the registration CTA; authenticated navigation remains aligned.",
        "The application initializes a public-only seed/schema, exposes liveness and component-aware readiness, returns a stable JSON error envelope when JSON is preferred, and provides responsive desktop/tablet/phone layouts. Logged-in users do not see the registration CTA; authenticated navigation remains aligned. The homepage now renders only allowlisted real/stale-real Yahoo Finance values or an explicit unavailable state, never legacy mock prices or indexes.",
    )
    replace_exact_paragraph(
        document,
        "Registration first requires a Cloudflare Turnstile browser challenge and mandatory server-side Siteverify acceptance when the protection is enabled, then hashes the password and queues a verification email. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration.",
        "Registration first requires a Cloudflare Turnstile browser challenge and mandatory server-side Siteverify acceptance when the protection is enabled, then hashes the password and queues a verification email. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration. A signed-in user may permanently delete the account only after current-password and exact-username confirmation; personal data is removed while support history is anonymized and retained.",
    )
    replace_exact_paragraph(
        document,
        "A signed-in user can add/remove active stocks from a private watchlist. The watchlist controls BUY notifications only. Publication creates an event only when the prior signal was non-BUY and the new signal is BUY; a repeated BUY state is idempotent.",
        "A signed-in user can add/remove active stocks from a private watchlist. The watchlist controls BUY notifications only. BUY is derived from each strategy's raw meta score and cutoff, and the user-facing Signal Score maps every cutoff to a shared 50% boundary so unlike strategies can be ranked correctly. Publication creates an event only when the prior derived signal was non-BUY and the new signal is BUY; a repeated BUY state is idempotent.",
    )
    if account_signal_update_exists:
        replace_unique_prefixed_paragraph(
            document,
            "Authenticated users can now open Account Settings from their username",
            "Authenticated users can open Account Settings from their username and permanently delete their account only after supplying the current password and exact username. Credentials, sessions, tokens, watchlists, rules, push subscriptions, notification history, symbol requests, reactions and quota rows are removed. Support requests and already-shared forum discussions/comments/images remain with NULL ownership and no retained username or email. The final administrator is protected from self-deletion.",
        )
        replace_unique_prefixed_paragraph(
            document,
            "Support requests are intentionally retained for the team audit trail.",
            "Support requests and forum contributions are intentionally retained to keep track of team issues and preserve community discussion context. Their user/author foreign keys become NULL through ON DELETE SET NULL, and the UI shows Deleted account without the former username or email. Administrators can still close support requests, and participants can continue forum threads; neither path queues a notification when the intended owner no longer exists.",
        )
        replace_text_everywhere(
            document,
            "Successful deletion removes the complete owned data/file graph, logs out the browser, preserves anonymous support, and allows later administrative closure.",
            "Successful deletion removes credentials/private data, logs out the browser, rejects the old login, preserves anonymous support/forum history and images, and allows later administrative closure.",
        )
    if not appendix_exists:
        add_update_appendix(document, result_text)
    if not account_signal_update_exists:
        add_account_signal_update(document, result_text)
    if not forum_retention_update_exists:
        add_forum_retention_update(document, result_text)
    replace_unique_containing_paragraph(
        document,
        "focused account-deletion/support-retention set",
        f"Verified evidence. python -m pytest -q completed with {result_text}. The focused account-deletion/support-retention set also passed against an isolated PostgreSQL 17 container. CI checks nullable support/forum ownership and the SET NULL delete rules. requirements.txt is unchanged because the implementation uses the existing Flask, SQLAlchemy and prediction dependencies.",
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    comment_source = source
    temporary_comment_source: Path | None = None
    if source == output:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=".docx",
            prefix="stockvision-comment-source-",
            dir=output.parent,
            delete=False,
        ) as temporary_file:
            temporary_file.write(source.read_bytes())
            temporary_comment_source = Path(temporary_file.name)
        comment_source = temporary_comment_source
    try:
        document.save(output)
        restore_comment_metadata_parts(comment_source, output)
        verify_comments_preserved(comment_source, output)
    finally:
        if temporary_comment_source is not None:
            temporary_comment_source.unlink(missing_ok=True)
    return output


def main() -> None:
    """Build the review copy and print only its resulting absolute path.

    :return: Nothing after the updated Word report is saved.
    """
    print(build_updated_report(parse_arguments()))


if __name__ == "__main__":
    main()
