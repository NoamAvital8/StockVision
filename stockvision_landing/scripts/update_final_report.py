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
REPORT_DATE = "25 August 2026"
UPDATE_APPENDIX_TITLE = "Appendix C. 25 August implementation update"
LEGACY_UPDATE_APPENDIX_TITLE = "Appendix C. 24 August implementation update"
FORUM_SECURITY_HEADING = (
    "C.6 Forum media security, moderation, registration verification, "
    "and retained activity"
)
LEGACY_REPOSITORY_URL = (
    "github.com/NoamAvital8/stocks-prediction-site---Technion/tree/forum-code"
)
CURRENT_REPOSITORY_URL = (
    "github.com/NoamAvital8/stocks-prediction-site---Technion/tree/main"
)


def _normalize_comment_context(text: str) -> str:
    """Normalize the one intentional branch correction around a reviewer note.

    The source report has a reviewer comment anchored to the repository URL.
    Updating only that URL must keep the comment attached while the preservation
    audit continues to reject every unrelated relocation or deletion.

    :param text: Paragraph text or an individual OOXML text-node value.
    :return: Comparable text with either supported branch URL normalized.
    """
    return text.replace(LEGACY_REPOSITORY_URL, CURRENT_REPOSITORY_URL)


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
        normalized_context = _normalize_comment_context(paragraph_text)
        context_hash = hashlib.sha256(
            normalized_context.encode("utf-8")
        ).hexdigest()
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
                offset += len(_normalize_comment_context(node.text or ""))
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
    """Replace a literal fragment in body, table, header, and footer text.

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
    for section in document.sections:
        stories = (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        )
        for story in stories:
            story_paragraphs = list(story.paragraphs)
            story_paragraphs.extend(
                paragraph
                for table in story.tables
                for row in table.rows
                for cell in row.cells
                for paragraph in cell.paragraphs
            )
            for paragraph in story_paragraphs:
                if old_text in paragraph.text:
                    paragraph.text = paragraph.text.replace(
                        old_text,
                        new_text,
                    )
                    replacements += 1
    return replacements


def replace_unique_literal_preserving_markup(
    document: DocumentType,
    old_text: str,
    new_text: str,
) -> None:
    """Replace one text-node literal without removing comment/bookmark markup.

    :param document: Loaded report containing one marked-up body paragraph.
    :param old_text: Exact literal expected inside one OOXML text node.
    :param new_text: Corrected literal written into that same node.
    :return: Nothing after preserving the surrounding run and marker structure.
    :raises ValueError: If the paragraph or containing text node is not unique.
    """
    paragraph_matches = [
        paragraph for paragraph in document.paragraphs
        if old_text in paragraph.text
    ]
    if len(paragraph_matches) != 1:
        raise ValueError(
            f"Expected one marked-up paragraph containing {old_text!r}, found "
            f"{len(paragraph_matches)}."
        )
    paragraph = paragraph_matches[0]
    text_nodes = [
        node for node in paragraph._p.iter(qn("w:t"))
        if old_text in (node.text or "")
    ]
    if len(text_nodes) != 1:
        raise ValueError(
            f"Expected one OOXML text node containing {old_text!r}, found "
            f"{len(text_nodes)}."
        )
    text_nodes[0].text = (text_nodes[0].text or "").replace(
        old_text,
        new_text,
    )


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
            paragraph.text == UPDATE_APPENDIX_TITLE
            and paragraph.style.name != "Heading 1"
        )
    ]
    if len(current_matches) == 1:
        return
    if current_matches:
        raise ValueError(
            f"Expected at most one Appendix C contents entry, found {len(current_matches)}"
        )
    legacy_matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == LEGACY_UPDATE_APPENDIX_TITLE
            and paragraph.style.name != "Heading 1"
        )
    ]
    if len(legacy_matches) == 1:
        legacy_matches[0].text = UPDATE_APPENDIX_TITLE
        return
    if legacy_matches:
        raise ValueError(
            "Expected at most one legacy Appendix C contents entry, found "
            f"{len(legacy_matches)}"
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
    inserted.add_run(UPDATE_APPENDIX_TITLE)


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
            paragraph.text in (UPDATE_APPENDIX_TITLE, LEGACY_UPDATE_APPENDIX_TITLE)
            and paragraph.style.name == "Heading 1"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} Appendix C headings.")
    if matches and matches[0].text == LEGACY_UPDATE_APPENDIX_TITLE:
        matches[0].text = UPDATE_APPENDIX_TITLE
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


def has_forum_security_update(document: DocumentType) -> bool:
    """Return whether the forum-media and verification section exists.

    :param document: Loaded final report whose headings are inspected.
    :return: ``True`` when exactly one generated C.6 heading exists.
    :raises ValueError: If the heading is duplicated.
    """
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == FORUM_SECURITY_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.6 forum-security headings.")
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
            "Ten discussions per rolling 24 hours and ten comments per user/discussion, isolated by user/thread; independent user and IP limits cover forum mutations.",
            "Eleventh creation returns 429 without a post, comment or event; mixed reactions share a budget; invalid types fail before string operations.",
        ),
        (
            "Forum media and moderation",
            "A post accepts one validated image or one MP4 video. Video is limited to 1 MiB and 30 seconds, fully decoded under process/resource bounds, and served only while referenced by a post. Administrators may delete any post or comment.",
            "Image plus video, unsupported streams/codecs, corrupt media, oversized input and unreferenced files are rejected. Deleting a non-leaf comment promotes its direct replies to root comments of the same discussion.",
        ),
        (
            "Registration CAPTCHA",
            "Cloudflare Turnstile callbacks maintain explicit ready, expired and error states; submission is enabled only after a successful token and server verification occurs before user/email creation.",
            "Missing, expired or rejected proof returns 400; provider/configuration failure returns 503 without a user or email. Official dummy keys require test mode and are rejected by the production guard.",
        ),
        (
            "Deleted-account retention",
            "Forum posts, comments, reports, likes and dislikes remain with NULL ownership and display the exact label משתמש שנמחק; identity and private account state are deleted.",
            "The old credentials cannot authenticate, quota ledgers are removed, and retained anonymous activity cannot receive notifications. Migration and rollback tests protect the retained graph.",
        ),
        (
            "Real homepage data",
            "One coalesced allowlisted Yahoo Finance batch, date-only trading labels, derived AAPL chart/indicators/latest volume, five real market cards, cache and age-validated model result.",
            "Old/empty/malformed/partial/provider-failure paths show labeled stale-real or unavailable values; missing latest volume/model time is unavailable; static legacy prices and Fear & Greed value are absent.",
        ),
        (
            "Spam audit",
            "Registration combines HMAC-pseudonymized submitted-identity limits with IP limits; authenticated mutations combine user and IP limits. Database caps protect the highest-growth resources.",
            "TRUSTED_PROXY_HOPS defaults to zero and must match the deployed proxy chain. Process-local counters, distributed sources, aggregate media storage and inactive push history remain operational risks.",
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
    document.add_heading(UPDATE_APPENDIX_TITLE, level=1)
    purpose = document.add_paragraph()
    purpose.add_run("Purpose. ").bold = True
    purpose.add_run(
        "This appendix records the timezone, support, anti-spam, registration, "
        "forum-media, moderation and retention changes added after the original "
        "report baseline. "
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
        "The primary long-term bottleneck is persistent capacity and database I/O for accounts, forum/support history, notification audit rows and uploaded media. The forum upload volume needs capacity monitoring, backup policy and reconciliation; PostgreSQL capacity, backup and failover remain separate stateful concerns.",
        "Turnstile adds human proof before account creation and verification email. Registration combines HMAC-pseudonymized submitted email/username limits with an IP limit. Challenge-solving bots and distributed sources remain residual risks.",
        "Authenticated mutation routes combine owner/user and IP limits where applicable. Durable forum and support caps stop delete/retry bypasses, while a shared limiter, aggregate thread/media limits and abuse monitoring remain production treatments.",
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
        "Compose enables Turnstile and real homepage data by default, but checked-in Turnstile keys are blank and test mode is off so an unconfigured checkout fails closed. The documented official always-pass dummy pair is limited to explicit local/CI test mode; production requires real hostname-bound keys. Ready, success, expiry and error callbacks control the registration form.",
        "PyAV 18.x is a web-image dependency used by the bounded MP4 probe. The accepted profile is one H.264 yuv420p/yuvj420p video stream with optional AAC audio, at most 1 MiB and 30 seconds; full decode is required before publication.",
        "An optional private ClamAV daemon can perform a known-signature scan. Once configured, or when scanning is required, scanner failure rejects the upload; this reduces known-malware risk and does not certify that a file is virus-free.",
        "CI disables external homepage/CAPTCHA calls, runs mocked positive and fail-closed verification tests, exercises forum media validation, retention and moderation, and verifies the three-service architecture.",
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
        "and quota ledgers are removed. Forum discussions, comments, reports, "
        "likes and dislikes remain with NULL ownership, while referenced images "
        "or videos remain attached to their posts. The final administrator is "
        "protected from self-deletion."
    )
    document.add_paragraph(
        "Support requests and forum contributions are intentionally retained to "
        "keep track of team issues and preserve community discussion context. "
        "Their user/author foreign keys become NULL through ON DELETE SET NULL, "
        "and the UI shows the exact label משתמש שנמחק without the former username "
        "or email. "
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
            "Successful deletion removes credentials/private data and quota ledgers, logs out the browser, rejects the old login, and preserves anonymously attributed forum/report activity and reactions.",
            "400 invalid text/confirmation, 403 wrong password, 409 final admin and 503 rollback leave a controlled state; anonymous retained activity queues no owner notification.",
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
        "PostgreSQL 17 container. CI checks nullable forum/report ownership, "
        "surrogate reaction identifiers, active-owner uniqueness and SET NULL "
        "delete rules. The web requirements now include PyAV for bounded video "
        "inspection."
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
        "reports, forum discussions, comments/replies, likes, dislikes and "
        "referenced post media remain, but their user/author foreign keys become "
        "NULL and every forum surface displays משתמש שנמחק instead of the former "
        "identity. Sessions, tokens, watchlists, rules, push subscriptions, "
        "notification history, symbol requests and quota/account rows are removed."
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
            "Fresh and legacy SQLite/PostgreSQL author and reaction-owner links are nullable with ON DELETE SET NULL.",
            "Legacy migration preserves post/comment/report/reaction rows, restores active-owner uniqueness and checks foreign-key integrity.",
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
        "forum/report author columns, reaction ownership and SET NULL foreign "
        "keys. PyAV is listed in the web dependency manifests for forum-video "
        "validation."
    )


def add_forum_security_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append current forum media, moderation, CAPTCHA, and abuse controls.

    :param document: Existing commented report receiving the formal C.6 section.
    :param result_text: Exact successful pytest result supplied to this build.
    :return: Nothing after documenting implemented behavior and limitations.
    """
    document.add_heading(FORUM_SECURITY_HEADING, level=2)
    document.add_paragraph(
        "A forum post may contain one validated image or one video, never both. "
        "Videos are limited to 1 MiB and 30 seconds: exactly one H.264 "
        "yuv420p/yuvj420p stream and at most one AAC stream. Resolution, frame "
        "rate, audio properties, stream, packet and frame counts are bounded. A "
        "timed, single-thread subprocess fully decodes the file with a minimal "
        "environment, file-only protocols and operating-system resource limits "
        "before atomic publication. This contains parser failure but is not a "
        "complete security sandbox."
    )
    document.add_paragraph(
        "A configured private ClamAV daemon scans bytes through INSTREAM before "
        "media inspection. Timeout, protocol error or unavailability fails closed "
        "when scanning is configured or required. This known-signature control "
        "cannot certify a file as virus-free and is not a fourth application image."
    )
    document.add_paragraph(
        "Randomly named media is served only with an allowlisted type and a current "
        "post reference; startup reconciliation removes stale quarantine and "
        "unreferenced videos. Administrators may delete any post or comment. "
        "Deleting a non-leaf comment promotes its direct replies to discussion "
        "roots through ON DELETE SET NULL."
    )
    document.add_paragraph(
        "Turnstile callbacks gate submission and were browser-tested; server "
        "verification remains authoritative before user or email creation, with an "
        "official dummy Siteverify request also passing. Checked-in defaults fail "
        "closed; dummy keys work only in explicit local/CI test mode. Registration "
        "combines HMAC-pseudonymized identity and IP limits; authenticated forum "
        "mutations combine user and IP limits. TRUSTED_PROXY_HOPS defaults to zero "
        "and must match the verified proxy chain."
    )

    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for index, heading in enumerate(
        ("Control area", "Implemented evidence", "Residual limitation")
    ):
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
            "Media validation",
            "Size/signature/profile checks, bounded full decode, quarantine, atomic publication, image/video XOR and referenced-only serving.",
            "PyAV/FFmpeg remain native parser dependencies; signature scanning does not detect every malicious file.",
        ),
        (
            "Moderation and retention",
            "Admin delete-any authorization, direct-reply promotion to root comments, anonymized retained posts/comments/reports/reactions and exact משתמש שנמחק display.",
            "Retained public history still needs documented moderation, privacy review, storage monitoring and backup policy.",
        ),
        (
            "Human verification and abuse",
            "Client callback state, server Siteverify gate, test-key production guard, identity/user plus IP throttles and trusted-proxy validation.",
            "Counters are process-local until a shared limiter is deployed; distributed sources can evade one IP boundary.",
        ),
    )
    for values in evidence_rows:
        row = table.add_row()
        for index, value in enumerate(values):
            cell = row.cells[index]
            cell.text = value
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            if index == 0:
                set_cell_fill(cell, PALE_BLUE)
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(2)
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)
                    if index == 0:
                        run.bold = True
                        run.font.color.rgb = RGBColor.from_string(NAVY)
def repair_footer_page_fields(document: DocumentType) -> None:
    """Replace inherited ``Page 0`` placeholders with live Word PAGE fields.

    The source report stores its page-number placeholder as literal text.  A
    review copy must use a field so Word can render the correct number on every
    page after the appendix changes the document length.

    :param document: Report whose footer stories are repaired in place.
    :return: Nothing after replacing every course-submission footer placeholder.
    """
    seen_parts: set[str] = set()
    for section in document.sections:
        for footer in (
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            part_name = str(footer.part.partname)
            if part_name in seen_parts:
                continue
            seen_parts.add(part_name)
            for paragraph in footer.paragraphs:
                if "Course submission" not in paragraph.text:
                    continue
                for child in tuple(paragraph._p):
                    if child.tag != qn("w:pPr"):
                        paragraph._p.remove(child)
                paragraph.add_run(f"Course submission  |  {REPORT_DATE}  |  Page ")
                field_run = paragraph.add_run()
                begin = OxmlElement("w:fldChar")
                begin.set(qn("w:fldCharType"), "begin")
                begin.set(qn("w:dirty"), "true")
                instruction = OxmlElement("w:instrText")
                instruction.set(qn("xml:space"), "preserve")
                instruction.text = " PAGE \\* MERGEFORMAT "
                separate = OxmlElement("w:fldChar")
                separate.set(qn("w:fldCharType"), "separate")
                cached_result = OxmlElement("w:t")
                cached_result.text = "1"
                end = OxmlElement("w:fldChar")
                end.set(qn("w:fldCharType"), "end")
                for element in (
                    begin,
                    instruction,
                    separate,
                    cached_result,
                    end,
                ):
                    field_run._r.append(element)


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
    forum_security_update_exists = has_forum_security_update(document)
    ensure_contents_entry(document)
    replace_unique_prefixed_paragraph(
        document,
        "Evidence baseline:",
        f"Evidence baseline: main working tree on {REPORT_DATE}; {result_text}. Deterministic tests mock external Turnstile and antivirus boundaries. Official Cloudflare dummy keys are used only under explicit test mode; production configuration rejects them. CI and operational Docker/browser/provider checks are recorded separately from this pre-commit report build.",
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
        f"Result: python -m pytest -q -> {result_text} ({REPORT_DATE}).",
    )
    replace_regex_everywhere(
        document,
        r"Verified local result: python -m pytest -q → \d+ passed, \d+ skipped, \d+ warnings in \d+(?:\.\d+)? seconds",
        f"Verified local result: python -m pytest -q → {result_text}",
    )
    replace_text_everywhere(document, "23 August 2026", REPORT_DATE)
    replace_text_everywhere(document, "24 August 2026", REPORT_DATE)
    replace_unique_literal_preserving_markup(
        document,
        LEGACY_REPOSITORY_URL,
        CURRENT_REPOSITORY_URL,
    )
    branch_metadata_replacements = (
        (
            "The report was derived from the current forum-code implementation,",
            "The report was derived from the current implementation on main,",
        ),
        (
            "Latest successful run: GitHub Actions run 32583078019",
            "Prior successful CI baseline: GitHub Actions run 32583078019",
        ),
        (
            "Source and tests in the forum-code working tree based on commit "
            "8e75b50.",
            "Source and tests in the uncommitted main working tree; prior CI "
            "evidence is identified separately.",
        ),
        ("forum-code", "main"),
        (
            "Commit 8e75b50 and successful CI run 32583078019",
            f"Pre-commit main working tree; {arguments.passed} passed locally",
        ),
    )
    for old_text, new_text in branch_metadata_replacements:
        replacement_count = replace_text_everywhere(
            document,
            old_text,
            new_text,
        )
        if replacement_count != 1:
            raise ValueError(
                "Expected one stale branch-metadata value, found "
                f"{replacement_count}: {old_text[:80]}"
            )
    repair_footer_page_fields(document)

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
        f"The execution reported {arguments.warnings} non-failing warnings. Their exact categories and source locations remain part of the captured pytest output; warning count alone is not treated as a correctness claim. The pass/fail assertions, database invariants and controlled route outcomes are the acceptance evidence, and any newly introduced warning must be reviewed before submission.",
    )

    replace_versioned_paragraph(
        document,
        (
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image.",
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after deletion.",
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with either one validated PNG/JPG/JPEG/GIF/WEBP image or one constrained MP4 video, comment/reply, and toggle mutually exclusive likes/dislikes. Owners may delete authorized content; administrators may delete any post or comment. Admin deletion of a non-leaf comment promotes its direct replies to root comments of the same discussion. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after content deletion.",
        ),
    )
    replace_versioned_paragraph(
        document,
        (
            "Authenticated users submit 10-4,000-character plain-text reports. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators see open reports and can atomically mark one fixed, record the close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification. If the owner deletes the account, the report remains with a NULL owner and Deleted account label; closure still succeeds without queuing a notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification. If the owner deletes the account, the report remains with a NULL owner and the label משתמש שנמחק; closure still succeeds without queuing a notification.",
        ),
    )
    replace_exact_paragraph(
        document,
        "The application initializes a public-only seed/schema, exposes liveness and component-aware readiness, returns a stable JSON error envelope when JSON is preferred, and provides responsive desktop/tablet/phone layouts. Logged-in users do not see the registration CTA; authenticated navigation remains aligned.",
        "The application initializes a public-only seed/schema, exposes liveness and component-aware readiness, returns a stable JSON error envelope when JSON is preferred, and provides responsive desktop/tablet/phone layouts. Logged-in users do not see the registration CTA; authenticated navigation remains aligned. The homepage now renders only allowlisted real/stale-real Yahoo Finance values or an explicit unavailable state, never legacy mock prices or indexes.",
    )
    replace_versioned_paragraph(
        document,
        (
            "Registration first requires a Cloudflare Turnstile browser challenge and mandatory server-side Siteverify acceptance when the protection is enabled, then hashes the password and queues a verification email. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration.",
            "Registration first requires a Cloudflare Turnstile browser challenge and mandatory server-side Siteverify acceptance when the protection is enabled, then hashes the password and queues a verification email. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration. A signed-in user may permanently delete the account only after current-password and exact-username confirmation; personal data is removed while support history is anonymized and retained.",
            "Registration requires a Cloudflare Turnstile browser challenge with explicit ready, success, expiry and error callbacks, submission gating, and mandatory server-side Siteverify acceptance when enabled. Official dummy keys are restricted to explicit test mode and rejected by the production guard. Passwords are hashed before storage and verification email is queued only after the gate succeeds. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration. A signed-in user may permanently delete the account only after current-password and exact-username confirmation; identity/private data and quota ledgers are removed while forum/report activity and reactions are anonymized and retained.",
        ),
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
            "Authenticated users can open Account Settings from their username and permanently delete their account only after supplying the current password and exact username. Credentials, sessions, tokens, watchlists, rules, push subscriptions, notification history, symbol requests and quota ledgers are removed. Support reports and already-shared forum discussions, comments, likes, dislikes and referenced media remain with NULL ownership, no retained username or email, and the exact label משתמש שנמחק. The final administrator is protected from self-deletion.",
        )
        replace_unique_prefixed_paragraph(
            document,
            "Support requests are intentionally retained for the team audit trail.",
            "Support reports and forum contributions, including likes and dislikes, are intentionally retained to preserve issue history and community discussion context. Their user/author foreign keys become NULL through ON DELETE SET NULL, and the UI shows משתמש שנמחק without the former username or email. Administrators can still close reports and moderate content, and participants can continue forum threads; no notification is queued when the intended owner no longer exists.",
        )
        replace_text_everywhere(
            document,
            "Successful deletion removes the complete owned data/file graph, logs out the browser, preserves anonymous support, and allows later administrative closure.",
            "Successful deletion removes credentials/private data and quota ledgers, logs out the browser, rejects the old login, preserves anonymous forum/report history, reactions and referenced media, and allows later administrative closure.",
        )
    if forum_retention_update_exists:
        replace_unique_prefixed_paragraph(
            document,
            "Account deletion removes the person's credentials and private account",
            "Account deletion removes the person's credentials and private account data, so the former email/password can no longer authenticate. Support reports, forum discussions, comments/replies, likes, dislikes and referenced post media remain, but their user/author foreign keys become NULL and every forum surface displays משתמש שנמחק instead of the former identity. Sessions, tokens, watchlists, rules, push subscriptions, notification history, symbol requests and quota/account rows are removed.",
        )
        replace_unique_prefixed_paragraph(
            document,
            "Decision rationale - to keep track:",
            "Decision rationale - to keep track: support history must remain useful to administrators, and public forum threads and reactions should not lose context when one member leaves. This retains only already-shared activity, not the deleted account or a hidden replacement identity. New replies remain possible and deliberately skip notification creation when the original author no longer exists.",
        )
        retention_evidence_fragments = (
            "forum author columns and both SET NULL foreign keys.",
            "PyAV is listed in the web dependency manifests for forum-video validation.",
        )
        retention_evidence_fragment = next(
            (
                fragment
                for fragment in retention_evidence_fragments
                if any(fragment in paragraph.text for paragraph in document.paragraphs)
            ),
            None,
        )
        if retention_evidence_fragment is None:
            raise ValueError("Could not find the forum-retention evidence paragraph.")
        replace_unique_containing_paragraph(
            document,
            retention_evidence_fragment,
            f"Verified evidence. python -m pytest -q completed with {result_text}. CI checks forum/report author columns, reaction ownership and SET NULL foreign keys. PyAV is listed in the web dependency manifests for forum-video validation.",
        )
    if not appendix_exists:
        add_update_appendix(document, result_text)
    if not account_signal_update_exists:
        add_account_signal_update(document, result_text)
    if not forum_retention_update_exists:
        add_forum_retention_update(document, result_text)
    if not forum_security_update_exists:
        add_forum_security_update(document, result_text)
    replace_unique_containing_paragraph(
        document,
        "focused account-deletion/support-retention set",
        f"Verified evidence. python -m pytest -q completed with {result_text}. The focused account-deletion/support-retention set and retained-reaction migration tests verify nullable forum/report/reaction ownership and SET NULL delete rules. Forum-video tests verify the PyAV-backed validation path; requirements.txt and requirements-web.txt include the bounded PyAV 18.x dependency.",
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
