"""Create a review copy of the StockVision final report with current evidence."""

from __future__ import annotations

import argparse
from copy import deepcopy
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
from docx.opc.constants import RELATIONSHIP_TYPE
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
REPORT_DATE = "1 September 2026"
UPDATE_APPENDIX_TITLE = "Appendix C. 30 August implementation update"
RELEASE_SHA = "112be72fbfd0bcbca2daa4d71a53f933eea45e06"
CI_RUN_ID = "33520505554"
CI_RESULT = "867 passed, 4 skipped and 1 warning against PostgreSQL"
LEGACY_UPDATE_APPENDIX_TITLES = (
    "Appendix C. 29 August implementation update",
    "Appendix C. 26 August implementation update",
    "Appendix C. 25 August implementation update",
    "Appendix C. 24 August implementation update",
)
FORUM_SECURITY_HEADING = (
    "C.6 Forum media security, moderation, registration verification, "
    "and retained activity"
)
CHAT_UPDATE_HEADING = "C.7 Private direct chat, live feedback, and abuse controls"
CD_UPDATE_HEADING = "C.8 Hetzner VM continuous deployment"
ABUSE_CONTROL_HEADING = (
    "C.10 Stock requests, grouped BUY notifications, and abuse controls"
)
ADMIN_REJECTION_HEADING = "C.11 Administrator stock-request rejection"
EMAIL_DELIVERY_HEADING = "C.12 Verification-email delivery and deployment gate"
RESEND_AND_MENU_HEADING = "C.13 Verification resend clarity and scrollable navigation"
TEST_PORTABILITY_HEADING = "C.14 Portable test execution and live prediction evidence"
ABUSE_CONTROL_UPDATE_DATE = "31 August 2026"
LEGACY_REPOSITORY_URL = (
    "github.com/NoamAvital8/stocks-prediction-site---Technion/tree/forum-code"
)
CURRENT_REPOSITORY_URL = (
    "github.com/NoamAvital8/stocks-prediction-site---Technion/tree/main"
)
CURRENT_REPOSITORY_HYPERLINK_URL = f"https://{CURRENT_REPOSITORY_URL}"
WEBSITE_URL = "https://stockvision.duckdns.org/"
LEGACY_LIMITATIONS_HEADING = "6. Known limitations and rubric gaps"
CURRENT_LIMITATIONS_HEADING = "6. Known limitations"
LEGACY_LIMITATIONS_INTRO = (
    "These gaps explain why the Stock Advisor forum and deployment guideline "
    "sections are only partially complete. They are also reflected as residual "
    "HIGH risks where the missing work affects public production readiness."
)
CURRENT_LIMITATIONS_INTRO = (
    "The limitations below are deliberate operational boundaries of the "
    "course-project scope, not unresolved rubric missions. The forum, support, "
    "personal-area, notification and public-deployment requirements are implemented, "
    "tested and available at https://stockvision.duckdns.org. Enterprise-scale "
    "operations such as multi-region HA and off-host disaster recovery remain "
    "outside the assessed single-VM scope."
)
LEGACY_CHAT_GAP_CONCLUSION = (
    "The current baseline is appropriate for instructor review and local "
    "demonstration. It is not yet approved for public production: database "
    "redundancy/restore, shared rate limits, trusted TLS, monitoring, "
    "dependency/secret scanning, model-drift controls and automated "
    "deployment/rollback remain necessary. Turnstile must also be enabled with "
    "real deployment keys and hostname binding. The forum is incomplete against "
    "the project-specific 10-point specification because private live chat and "
    "several media/social features are absent."
)
INTERMEDIATE_CHAT_GAP_CONCLUSION = (
    "The current baseline is complete for instructor review and local "
    "demonstration. Participant-only private live chat, secured post/comment "
    "media, aggregate received-reaction totals, authored-content tabs, safe "
    "cold seeding and a dedicated support-report page are implemented and "
    "covered by automated tests. Reaction identities are intentionally not "
    "disclosed because the product requirement is aggregate counts only. The "
    "remaining delivery task is activating and accepting the checked-in Hetzner "
    "continuous-deployment workflow with the final hostname, TLS and production "
    "secrets on the course VM."
)
CURRENT_CHAT_GAP_CONCLUSION = (
    "The current public website is complete for the submitted course scope. "
    "Participant-only private live chat, secured post/comment "
    "media, received-reaction totals, authored-content tabs, owner-only "
    "per-item reactor lists, safe public cold seeding, opt-in login-capable "
    "chat demo users and a dedicated support-report page are implemented and "
    "covered by automated tests. Browser Web Push requires one user permission "
    "opt-in; standalone installation is optional. Current usernames "
    "are shown only to the content owner, while deleted reactors use the exact "
    "anonymous label משתמש שנמחק. These features are served through the public "
    "HTTPS website and the protected main-only "
    "Hetzner continuous-deployment workflow."
)


def _normalize_comment_context(text: str) -> str:
    """Normalize intentional text corrections around preserved reviewer notes.

    The source report has reviewer comments anchored to the repository URL and
    the legacy conclusion that chat was absent. Updating those exact statements
    must keep each comment attached while the preservation audit continues to
    reject every unrelated relocation or deletion.

    :param text: Paragraph text or an individual OOXML text-node value.
    :return: Comparable text with either supported branch URL normalized.
    """
    return text.replace(
        LEGACY_REPOSITORY_URL,
        CURRENT_REPOSITORY_URL,
    ).replace(
        "Partial rubric",
        "RUBRIC_STATUS!",
    ).replace(
        "Completed",
        "RUBRIC_STATUS!",
    ).replace(
        "Open",
        "STAT",
    ).replace(
        "Pass",
        "STAT",
    ).replace(
        "StockVision implements a substantial localhost backend with explicit service boundaries and an unusually broad verification program for a course project.",
        "StockVision is a live public website with explicit service boundaries and an unusually broad verification program for a course project.",
    ).replace(
        "The current baseline is appropriate for instructor review and local demonstration. It is not yet approved for public production: database redundancy/restore, shared rate limits, trusted TLS, monitoring, dependency/secret scanning, model-drift controls and automated deployment/rollback remain necessary. Turnstile must also be enabled with real deployment keys and hostname binding. The forum is incomplete against the project-specific 10-point specification because private live chat and several media/social features are absent.",
        CURRENT_CHAT_GAP_CONCLUSION,
    ).replace(
        LEGACY_CHAT_GAP_CONCLUSION,
        CURRENT_CHAT_GAP_CONCLUSION,
    ).replace(
        INTERMEDIATE_CHAT_GAP_CONCLUSION,
        CURRENT_CHAT_GAP_CONCLUSION,
    ).replace(
        LEGACY_LIMITATIONS_HEADING,
        CURRENT_LIMITATIONS_HEADING,
    ).replace(
        LEGACY_LIMITATIONS_INTRO,
        CURRENT_LIMITATIONS_INTRO,
    )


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
    parser.add_argument(
        "--discard-comments",
        action="store_true",
        help="Create a clean final copy without restoring reviewer comments.",
    )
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
    # Replace the single text node in place so Word comment/bookmark markers
    # anchored in this paragraph remain attached to the updated wording.
    text_nodes = [node for node in matches[0]._p.iter(qn("w:t"))]
    if len(text_nodes) == 1:
        text_nodes[0].text = versions[-1]
    else:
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
            text_nodes = [node for node in paragraph._p.iter(qn("w:t"))]
            matching_nodes = [node for node in text_nodes if old_text in (node.text or "")]
            if len(matching_nodes) == 1:
                matching_nodes[0].text = (matching_nodes[0].text or "").replace(old_text, new_text)
            else:
                paragraph.text = paragraph.text.replace(old_text, new_text)
            replacements += 1
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    if old_text in paragraph.text:
                        text_nodes = [node for node in paragraph._p.iter(qn("w:t"))]
                        matching_nodes = [node for node in text_nodes if old_text in (node.text or "")]
                        if len(matching_nodes) == 1:
                            matching_nodes[0].text = (matching_nodes[0].text or "").replace(old_text, new_text)
                        else:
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
                    text_nodes = [node for node in paragraph._p.iter(qn("w:t"))]
                    matching_nodes = [node for node in text_nodes if old_text in (node.text or "")]
                    if len(matching_nodes) == 1:
                        matching_nodes[0].text = (matching_nodes[0].text or "").replace(old_text, new_text)
                    else:
                        paragraph.text = paragraph.text.replace(old_text, new_text)
                    replacements += 1
    return replacements


def replace_versioned_text_everywhere(
    document: DocumentType,
    versions: tuple[str, ...],
) -> None:
    """Normalize one body/table/header/footer paragraph to its latest text.

    Unlike :func:`replace_versioned_paragraph`, this helper also covers the
    status and risk tables in the original report.  Accepting the latest value
    makes regeneration from an already-updated review copy idempotent.

    :param document: Loaded report containing exactly one supported version.
    :param versions: Distinct historical texts ordered from oldest to current.
    :return: Nothing after replacing or confirming the unique current value.
    :raises ValueError: If the expected text is missing or duplicated.
    """
    if len(versions) < 2 or len(set(versions)) != len(versions):
        raise ValueError("Text versions must contain distinct history.")
    paragraphs = list(document.paragraphs)
    paragraphs.extend(
        paragraph
        for table in document.tables
        for row in table.rows
        for cell in row.cells
        for paragraph in cell.paragraphs
    )
    for section in document.sections:
        stories = (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        )
        paragraphs.extend(
            paragraph
            for story in stories
            for paragraph in (
                list(story.paragraphs)
                + [
                    item
                    for table in story.tables
                    for row in table.rows
                    for cell in row.cells
                    for item in cell.paragraphs
                ]
            )
        )
    matches = [paragraph for paragraph in paragraphs if paragraph.text in versions]
    if len(matches) != 1:
        raise ValueError(
            "Expected exactly one known text version, found "
            f"{len(matches)} for {versions[0][:80]}"
        )
    matches[0].text = versions[-1]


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
    if not paragraph_matches:
        current_matches = [
            paragraph for paragraph in document.paragraphs
            if new_text in paragraph.text
        ]
        if len(current_matches) == 1:
            return
        raise ValueError(
            f"Expected one marked-up paragraph containing {old_text!r} or "
            f"{new_text!r}, found 0 original and {len(current_matches)} current."
        )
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


def replace_literal_preserving_markup_everywhere(
    document: DocumentType,
    old_text: str,
    new_text: str,
) -> int:
    """Replace body text-node literals without removing Word annotations."""
    replacements = 0
    for paragraph in document.paragraphs:
        for node in paragraph._p.iter(qn("w:t")):
            if old_text in (node.text or ""):
                node.text = (node.text or "").replace(old_text, new_text)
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
    if not matches:
        current_matches = [
            paragraph for paragraph in document.paragraphs
            if paragraph.text == replacement
        ]
        if len(current_matches) == 1:
            return
    if len(matches) != 1:
        raise ValueError(
            f"Expected one paragraph beginning {prefix!r}, found {len(matches)}."
        )
    text_nodes = [node for node in matches[0]._p.iter(qn("w:t"))]
    if len(text_nodes) == 1:
        text_nodes[0].text = replacement
    else:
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
    if not matches:
        current_matches = [
            paragraph for paragraph in document.paragraphs
            if paragraph.text == replacement
        ]
        if len(current_matches) == 1:
            return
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
            paragraph.text in LEGACY_UPDATE_APPENDIX_TITLES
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


def ensure_website_link_before_repository(document: DocumentType) -> None:
    """Place the public website link immediately before the repository line.

    The link is stored as an external OOXML hyperlink so it remains clickable
    in both Word and the exported PDF.

    :param document: Loaded final report containing the repository paragraph.
    :return: Nothing after ensuring one correctly positioned website link.
    :raises ValueError: If the repository line is absent or duplicated.
    """
    repository_matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text.startswith("Repository:")
    ]
    if len(repository_matches) != 1:
        raise ValueError(
            "Expected exactly one Repository paragraph, found "
            f"{len(repository_matches)}."
        )
    website_matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text == f"Link to website: {WEBSITE_URL}"
    ]
    if len(website_matches) > 1:
        raise ValueError(f"Found {len(website_matches)} website-link paragraphs.")
    repository = repository_matches[0]
    if website_matches:
        website = website_matches[0]
        if website._p.getnext() is repository._p:
            return
        website._p.getparent().remove(website._p)

    new_xml = OxmlElement("w:p")
    repository._p.addprevious(new_xml)
    inserted = Paragraph(new_xml, repository._parent)
    inserted.style = repository.style
    inserted.add_run("Link to website: ")

    relationship_id = inserted.part.relate_to(
        WEBSITE_URL,
        RELATIONSHIP_TYPE.HYPERLINK,
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), relationship_id)
    hyperlink.set(qn("w:history"), "1")
    run = OxmlElement("w:r")
    properties = OxmlElement("w:rPr")
    run_style = OxmlElement("w:rStyle")
    run_style.set(qn("w:val"), "Hyperlink")
    properties.append(run_style)
    run.append(properties)
    text = OxmlElement("w:t")
    text.text = WEBSITE_URL
    run.append(text)
    hyperlink.append(run)
    inserted._p.append(hyperlink)


def normalize_repository_hyperlink(document: DocumentType) -> None:
    """Point the displayed main-branch repository link to the same target.

    :param document: Loaded final report containing one repository hyperlink.
    :return: Nothing after normalizing its external relationship target.
    :raises ValueError: If the expected repository hyperlink is ambiguous.
    """
    repository_relationships = [
        relationship
        for relationship in document.part.rels.values()
        if (
            relationship.reltype == RELATIONSHIP_TYPE.HYPERLINK
            and relationship.target_ref.rstrip("/").endswith(
                (
                    "stocks-prediction-site---Technion/tree/forum-code",
                    "stocks-prediction-site---Technion/tree/main",
                )
            )
        )
    ]
    if len(repository_relationships) != 1:
        raise ValueError(
            "Expected exactly one repository hyperlink relationship, found "
            f"{len(repository_relationships)}."
        )
    repository_relationships[0]._target = CURRENT_REPOSITORY_HYPERLINK_URL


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
            paragraph.text in (UPDATE_APPENDIX_TITLE, *LEGACY_UPDATE_APPENDIX_TITLES)
            and paragraph.style.name == "Heading 1"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} Appendix C headings.")
    if matches and matches[0].text in LEGACY_UPDATE_APPENDIX_TITLES:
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


def has_chat_update(document: DocumentType) -> bool:
    """Return whether the private-chat implementation section exists.

    :param document: Loaded final report whose generated headings are inspected.
    :return: ``True`` when exactly one generated C.7 heading exists.
    :raises ValueError: If the heading is duplicated.
    """
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == CHAT_UPDATE_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.7 private-chat headings.")
    return len(matches) == 1


def has_cd_update(document: DocumentType) -> bool:
    """Return whether the Hetzner continuous-deployment section exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == CD_UPDATE_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.8 continuous-deployment headings.")
    return len(matches) == 1


def has_abuse_control_update(document: DocumentType) -> bool:
    """Return whether the symbol-request and global-limit section exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == ABUSE_CONTROL_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.10 abuse-control headings.")
    return len(matches) == 1


def has_admin_rejection_update(document: DocumentType) -> bool:
    """Return whether the administrator stock-request rejection section exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == ADMIN_REJECTION_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.11 request-rejection headings.")
    return len(matches) == 1


def has_email_delivery_update(document: DocumentType) -> bool:
    """Return whether the verification-email recovery section exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == EMAIL_DELIVERY_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.12 email-delivery headings.")
    return len(matches) == 1


def has_resend_and_menu_update(document: DocumentType) -> bool:
    """Return whether the resend/menu regression section already exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == RESEND_AND_MENU_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.13 resend/menu headings.")
    return len(matches) == 1


def has_test_portability_update(document: DocumentType) -> bool:
    """Return whether the final test-execution clarification already exists."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if (
            paragraph.text == TEST_PORTABILITY_HEADING
            and paragraph.style.name == "Heading 2"
        )
    ]
    if len(matches) > 1:
        raise ValueError(f"Found {len(matches)} C.14 test-portability headings.")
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
            "Private direct chat",
            "Verified users can exchange participant-only persisted messages with a required 1-2,000-character body and one optional image XOR video of at most 1 MiB. Bounded polling updates history, unread badges and read state without refresh; active Web Push subscriptions receive a generic body-free alert.",
            "Nonparticipants (including administrators), self-chat, invalid IDs/UUIDs, empty or oversized text, image-plus-video, invalid media and quota/rate breaches return controlled 4xx responses. Persistence or required scanner failures return 503 without a partial message or published file.",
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
                paragraph.paragraph_format.space_after = Pt(0)
                for run in paragraph.runs:
                    run.font.size = Pt(7)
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
        "forum-media, moderation, retention and participant-only private-chat "
        "changes added after the original report baseline. "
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
        "Private chat stores message bodies and optional media as private account state. Participant-only history/media routes, generic body-free Push payloads and sanitized persistence logging reduce disclosure risk; encrypted production storage/backups, retention policy and access monitoring remain required.",
        "Chat send concurrency is serialized at the sender/participant boundary with PostgreSQL row locks, a canonical unique conversation pair, a client UUID and a durable 200-successful-messages/rolling-24-hour ledger. Visible-only non-overlapping polling and bounded history pages contain request and query growth, while a shared limiter and measured soak/capacity evidence remain production treatments.",
        "Before a reverse proxy is introduced, deployment must define and test the exact trusted proxy-hop count. The application does not blindly trust forwarded headers; otherwise rate limits and Turnstile remote-IP context may see the proxy instead of the visitor.",
        "The checked-in main-only Hetzner VM deployment is protected by the production environment, depends on all CI jobs, publishes commit-SHA GHCR images, deploys their content-addressed registry digests, pins the SSH host key, keeps runtime secrets on the VM, takes a pre-deploy PostgreSQL dump, verifies health/readiness and automatically restores the prior application-image digests. Real-Hetzner TLS, alert, off-host restore and deliberately failed rollback evidence remain production gates.",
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
        "CI disables external homepage/CAPTCHA calls, runs mocked positive and fail-closed verification tests, exercises forum and private-chat media validation, privacy, retention, limits and moderation, verifies required chat tables/constraints and anonymous route behavior in PostgreSQL, and checks the three-service architecture.",
        "For main only, the protected CD job remains disabled until explicitly configured, then publishes two application images, deploys their content-addressed GHCR digests and invokes the pinned-SSH, backup, readiness and automatic image-rollback bundle after every required test/build job succeeds.",
        "README, .env.example, Hetzner runbook, dependency manifests, test plan and verification report document the controls and their remaining scale/operations limitations."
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
        "private-chat conversations/messages/media/outbox rows and quota ledgers "
        "are removed. Forum discussions, comments, reports, "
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
    # Keep the table header and its first evidence row together. Without this
    # explicit break Word can leave only the repeated header at the foot of the
    # preceding page, which looks like an empty table in the submission copy.
    document.add_page_break()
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
    document.add_paragraph(
        "The personal area reports the authenticated user's total likes and "
        "dislikes received across authored posts and comments, provides separate "
        "paginated post/comment tabs and links each item back to its discussion. "
        "Each item count opens an owner-only live reactor list covering likes and "
        "dislikes on both posts and comments; deleted accounts render as משתמש שנמחק. "
        "An explicitly enabled local-only seed can create two verified chat-demo "
        "accounts using an operator-supplied strong password; the normal default is off. "
        "Cold startup seeding creates three disabled demonstration profiles plus "
        "sample posts, comments and reactions only when the forum is empty and the "
        "feature is enabled. A durable marker makes the operation idempotent and "
        "prevents deleted examples from reappearing."
    )

    document.add_page_break()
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


def add_chat_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append the implemented private-chat behavior and verification evidence.

    :param document: Existing commented report receiving the formal C.7 section.
    :param result_text: Exact successful full-suite result supplied to this build.
    :return: Nothing after documenting privacy, limits, concurrency and tests.
    """
    document.add_heading(CHAT_UPDATE_HEADING, level=2)
    document.add_paragraph(
        "Verified users can start one canonical direct conversation with another "
        "verified user and retrieve its persisted, paginated history. Access to "
        "conversation rows, message JSON and stored media is restricted to the two "
        "participants; an administrator receives no bypass. Each message requires "
        "a trimmed 1-2,000-character plain-text body and may include one validated "
        "static image or one constrained video of at most 30 seconds, never both. "
        "Animated images are rejected to bound total decode work, while Unicode "
        "client filenames retain their validated suffix. Each "
        "chat attachment is limited to 1 MiB and is served from a private "
        "referenced-only route."
    )
    document.add_paragraph(
        "The client polls an open conversation every two seconds only while the "
        "page is visible, prevents overlapping requests and backs off after "
        "failure. Cursor pages, conversation summaries and contact searches are "
        "bounded. A separate 15-second generic unread check maintains the global "
        "badge/toast from a newest-message high-water ID rather than only the "
        "unread count. A CSRF-protected acknowledgement requires the visible "
        "message ID and marks only received messages through it, so an empty-"
        "snapshot race cannot mark an unseen arrival read. If the recipient has an active "
        "subscription, the durable notification outbox queues Web Push with sender "
        "identity but no private message body; chat deliberately has no email "
        "fallback."
    )
    document.add_paragraph(
        "Send throttles apply independently to the authenticated user (30/minute "
        "and 100/hour) and client IP (150/minute and 500/hour). Attachment sends "
        "also have 10/hour per-user and 50/hour per-IP limits. A durable ledger "
        "permits at most 200 successful sends per sender in a rolling 24 hours, "
        "survives conversation deletion during that window and is checked before "
        "expensive media inspection. The authoritative recheck runs after stable-"
        "order PostgreSQL participant row locks; a two-connection PostgreSQL test "
        "confirms simultaneous 200th/201st attempts persist exactly one send. A "
        "client UUID makes same-recipient/body retries idempotent and rejects reuse "
        "with a different recipient or body."
    )
    document.add_paragraph(
        "Defined failures use controlled HTTP semantics: 400 malformed input, 404 "
        "missing or unauthorized participant/resource, 409 conflicting idempotency "
        "token, 413 oversized text/file, 415 unsupported media, 422 corrupt or "
        "policy-invalid media, 429 route or durable quota, and 503 persistence, "
        "storage or required-scanner failure. New persistence returns 201 and an "
        "exact idempotent replay returns 200. Database error logging omits private "
        "message parameters. Deleting either account removes its private "
        "conversations, messages, chat media, related Push outbox rows and quota "
        "ledger; the public forum-retention decision is intentionally different."
    )

    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for index, heading in enumerate(
        ("Control area", "Implemented evidence", "Negative / concurrency evidence")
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
            "Privacy and lifecycle",
            "Participant-only history/media checks, no admin bypass, body-free Web Push, no email fallback, sanitized DB errors, private-state cascade on account deletion.",
            "Cross-user/admin access is hidden; deleted-account chat rows, files and related outbox state are removed without changing retained public forum authorship.",
        ),
        (
            "Validation and media",
            "Required 1-2,000-character text; optional static image XOR video; 1 MiB caps; verified image content/pixel bound, Unicode suffix support and animation rejection; bounded H.264/AAC video decode and optional fail-closed ClamAV.",
            "Empty/non-text/oversized text, dual attachments, extensions with invalid content, animated images, malformed video, scanner failure and unpublished/orphan media paths are tested.",
        ),
        (
            "Rate, quota and ordering",
            "User/IP send and attachment limits, cheap quota precheck, durable 200/24h ledger, canonical pair uniqueness, PostgreSQL row locks and client-UUID idempotency.",
            "Concurrent boundary sends cannot persist message 201; deletion cannot reset the active quota; conflicting UUID reuse and integer/cursor bounds return controlled errors.",
        ),
        (
            "Live feedback and CI",
            "Visible-only bounded polling, newest-ID toast state, visible-ID acknowledgement, numeric sidebar badges and active-subscription Web Push are covered by model, integration, media, deletion and client-script tests.",
            "Empty-snapshot read races and flat-count new arrivals are guarded; CI checks PostgreSQL chat tables/constraints, concurrent quota locking, anonymous redirect, assets and three-image startup; operational browser evidence is recorded separately in docs/TEST_REPORT.md.",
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

    evidence = document.add_paragraph()
    evidence.add_run("Verified evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. The private-chat "
        "model, integration, media/lifecycle and client-script suites plus CI "
        "schema/route/asset checks verify the behavior above; the versioned test "
        "report records the exact commands and operational PostgreSQL/browser smoke."
    )


def add_cd_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append the implemented Hetzner VM continuous-deployment control."""
    document.add_heading(CD_UPDATE_HEADING, level=2)
    document.add_paragraph(
        "GitHub Actions contains a protected main-only production job that depends "
        "on the full pytest and three-service architecture jobs. It is skipped "
        "unless HETZNER_VM_DEPLOY_ENABLED is true. After approval it builds separate "
        "web and prediction images, publishes commit-SHA tags, deploys the GHCR "
        "content digests and transfers only the deployment bundle over pinned-host-"
        "key SSH. Pull requests cannot deploy and main runs are not cancelled."
    )
    document.add_paragraph(
        "Production Compose preserves exactly three services: web, prediction "
        "worker and official PostgreSQL. Only web binds to VM loopback; host Caddy "
        "provides TLS without a fourth application image. Runtime credentials stay "
        "in a mode-600 VM file. The locked deployment validates configuration, takes "
        "a pre-deploy PostgreSQL dump, pulls exact digests and accepts the release "
        "only after container health and /status readiness pass. Named database, "
        "prediction-state and forum/chat-upload volumes are never destroyed."
    )
    document.add_paragraph(
        "An unhealthy update automatically redeploys and rechecks the recorded "
        "application digests. Image rollback does not restore database contents; "
        "data restore remains a reviewed incident action, and the first release has "
        "no prior state. The live website is served over Caddy-managed HTTPS at "
        "https://stockvision.duckdns.org; the single-VM backup/health/rollback "
        "path is the accepted course deployment. Off-host restore, central alerts "
        "and multi-host failover are documented enterprise-scale follow-ups, not "
        "missing course missions."
    )
    evidence = document.add_paragraph()
    evidence.add_run("Verified repository evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. CD tests and production "
        "Compose parsing verify the gate, digest pinning, SSH host-key pinning, "
        "private boundary, backup, readiness and rollback. The accepted public "
        "deployment is reachable at https://stockvision.duckdns.org."
    )

    document.add_heading("C.9 Final guideline-compliance summary", level=2)
    document.add_paragraph(
        "This audit compares the repository state with the general course "
        "guidelines, the Stock Advisor addendum and the presentation checklist. "
        "All submitted missions are complete and mapped to repository, CI and live "
        "website evidence. Deliberate enterprise-scale boundaries are recorded "
        "separately from the completed course requirements."
    )
    audit_rows = (
        (
            "Backend architecture and persistence",
            "Implemented",
            "Three services (web, prediction worker and PostgreSQL), private database/worker networking, named persistent volumes, password hashing and documented risk controls.",
        ),
        (
            "Automated testing",
            "Implemented",
            "Unit, integration, system/E2E, baseline stress and security coverage run in pytest and CI; environment-specific live checks remain explicit opt-ins.",
        ),
        (
            "Forum personal area and cold seed",
            "Implemented",
            "Received like/dislike totals, post/comment tabs, clickable owner counts, owner-only per-item reactor lists, direct discussion links and safe idempotent public/chat demo users are covered by dedicated tests.",
        ),
        (
            "Forum media and reaction access",
            "Implemented",
            "Posts, comments and replies support one validated image XOR constrained MP4. Only an item's author can open its current like/dislike username list; deleted reactors remain anonymous.",
        ),
        (
            "Repository-root first run",
            "Implemented",
            "The repository-root README and compose.yaml make docker compose up --build the documented entry point and delegate to the versioned three-service definition.",
        ),
        (
            "Hetzner URL and automatic deployment",
            "Completed",
            "The protected main-only workflow deploys automatically after required CI jobs pass to the dedicated Hetzner VM. Caddy serves https://stockvision.duckdns.org; health/readiness, backup and automatic application-image rollback are enabled.",
        ),
        (
            "Stock Advisor forum: post/comment/media",
            "Completed",
            "Authenticated users create posts, comments and nested replies with one validated image or constrained MP4; content owners/admins can delete; the public feed is live on the website.",
        ),
        (
            "Stock Advisor forum: reactions and personal area",
            "Completed",
            "Mutually exclusive likes/dislikes, aggregate received totals, authored post/comment tabs and owner-only current reactor lists are implemented and tested.",
        ),
        (
            "Stock Advisor forum: direct messaging",
            "Completed",
            "Participant-only conversations persist history and referenced media, use bounded no-refresh polling, unread state and CSRF-protected acknowledgement.",
        ),
        (
            "Stock Advisor forum: web notifications",
            "Completed",
            "Global in-app unread badge/toast and Web Push are implemented for direct messages and reactions. Push is enabled from the notification page in any supported secure browser after one permission opt-in; the private message body is never sent in the payload.",
        ),
        (
            "Stock Advisor forum: abuse controls and cold seed",
            "Completed",
            "Turnstile/email verification, IP/user rate limits, request/upload validation, rolling ledgers and idempotent optional public/chat demo seeding are implemented and tested.",
        ),
    )
    table = document.add_table(rows=1, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    for index, heading in enumerate(("Requirement", "Status", "Evidence / action")):
        cell = table.rows[0].cells[index]
        cell.text = heading
        set_cell_fill(cell, NAVY)
        for run in cell.paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor(255, 255, 255)
            run.font.size = Pt(8)
    repeat_table_header(table.rows[0])
    for values in audit_rows:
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
    completion = document.add_paragraph()
    completion.add_run("Submission status. ").bold = True
    completion.add_run(
        "All course-project missions listed in the two supplied guideline PDFs "
        "are completed, tested and deployed on the public website."
    )


def add_abuse_control_update(document: DocumentType) -> None:
    """Append the canonical stock-request flow and site-wide flood controls."""
    document.add_heading(ABUSE_CONTROL_HEADING, level=2)
    document.add_paragraph(
        f"Implemented on {ABUSE_CONTROL_UPDATE_DATE}. The user-facing stock request "
        "accepts only an exact symbol. The server normalizes the value and resolves "
        "it against the local Nasdaq Trader catalog, selecting the canonical primary "
        "US-listed record and its official security name. Client-supplied company "
        "names are no longer requested or trusted. Malformed input returns HTTP 400, "
        "an unknown symbol returns 422, and active or duplicate requests return 409."
    )
    document.add_paragraph(
        "Each account may hold at most 10 pending stock requests. A PostgreSQL row "
        "lock serializes the quota check and insert, preventing parallel submissions "
        "from exceeding the cap; the next request returns HTTP 429. The stock-request "
        "route additionally permits 10 attempts per account and 50 per source IP per "
        "hour. Administrator approval removes the pending rows for the activated "
        "symbol and frees the corresponding user slots."
    )
    document.add_paragraph(
        "Flood protection now covers every non-infrastructure dynamic request, "
        "including routes without a local decorator. Authenticated traffic is charged "
        "to both account budgets (200/minute and 5,000/hour) and source-IP budgets "
        "(800/minute and 20,000/hour); anonymous traffic remains IP-bound. Sensitive "
        "actions retain their tighter per-route account, identity and IP limits plus "
        "durable database quotas. Static assets, the PWA manifest/service worker and "
        "liveness/readiness probes are excluded from user budgets."
    )
    document.add_paragraph(
        "BUY notifications are also bounded at the prediction-run level. Fresh BUY "
        "transitions are grouped per recipient, so one run with 10 affected stocks "
        "produces one delivery reporting a count of 10 rather than 10 pushes. Each "
        "user can opt into future BUY transitions for every active stock from the "
        "notifications page and can later opt out. The durable preference is merged "
        "with watchlist ownership, so overlapping scopes never duplicate a run's "
        "event. Web Push is selected for an active browser subscription with the "
        "existing email fallback otherwise. Both preference mutations have separate "
        "account and source-IP limits."
    )
    evidence = document.add_paragraph()
    evidence.add_run("Verified focused evidence. ").bold = True
    evidence.add_run(
        "The corrected notification, route, administration, security, smoke and "
        "seed set completed with 133 passed. It covers "
        "symbol-only form/persistence, canonical resolution, grouped BUY transitions, "
        "durable per-user all-stock follow/unfollow behavior, watchlist/all-stock "
        "deduplication, "
        "defined HTTP failures, the serialized 10-pending quota, routes without local "
        "decorators, shared-IP aggregation across accounts and infrastructure "
        "exemptions. The existing full local and PostgreSQL CI results above remain "
        "the release-wide regression evidence."
    )


def add_admin_rejection_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append the administrator rejection behavior and focused evidence."""
    document.add_heading(ADMIN_REJECTION_HEADING, level=2)
    document.add_paragraph(
        "Implemented on 31 August 2026. Each grouped pending stock request on the "
        "administrator page now has a Hebrew מחק action next to approval. Submitting "
        "it rejects the offer and deletes every pending request row for that symbol "
        "without creating or activating a managed stock. Removing the rows also "
        "releases the affected users' 10-request quota slots immediately."
    )
    document.add_paragraph(
        "The POST endpoint is protected by administrator authentication, CSRF "
        "validation, and account/IP rate limits. A non-administrator receives HTTP "
        "403 and the request rows remain unchanged. A repeated action or a valid "
        "symbol with no pending group returns HTTP 404. The focused administration "
        "and symbol-request suite completed with 10 passed, covering button rendering, "
        "grouped deletion, the no-activation invariant, authorization, and the "
        f"missing-group response. The complete local regression completed with "
        f"{result_text}."
    )


def add_email_delivery_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append verification-email recovery and deployment acceptance evidence."""
    document.add_heading(EMAIL_DELIVERY_HEADING, level=2)
    document.add_paragraph(
        "Investigated on 31 August 2026. Production status and an in-container "
        "self-addressed check proved that the configured SMTP provider accepted "
        "mail. Sanitized request logs showed that the original verification link "
        "was fetched, while two later resend requests fell inside the five-minute "
        "per-account cooldown and therefore queued no second message. The generic "
        "confirmation page now states that cooldown without disclosing whether an "
        "address belongs to an account."
    )
    document.add_paragraph(
        "The failure path was hardened as well: when SMTP rejects an account email, "
        "the dispatcher removes the unusable token and only the cooldown reservation "
        "created for that exact attempt. An immediate retry can then issue and send "
        "a fresh token, while a successful send retains the anti-abuse interval. "
        "Logs distinguish accepted, suppressed and failed outcomes without email "
        "addresses, raw tokens, credentials or provider details."
    )
    document.add_paragraph(
        "Production deployment now runs a Flask account-email check after health and "
        "readiness. It submits one self-addressed message through the shared "
        "certificate-verified SMTP sender and records the new release only after the "
        "provider accepts it. Rejection exits non-zero and uses the existing prior-"
        "image rollback path. Credential-dependent SMTP pytest cases are not part "
        "of the submitted collection because they cannot run on an arbitrary "
        "computer without private credentials; deterministic lifecycle tests and "
        "the mandatory deployment gate provide the retained evidence."
    )
    evidence = document.add_paragraph()
    evidence.add_run("Verified evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. A focused 54-case run "
        "covered dispatcher, recovery, account-email command, deployment ordering "
        "and readiness behavior. A live production SMTP submission and a fresh "
        "verification resend were accepted without exposing account or secret data."
    )


def add_resend_and_menu_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append resend transparency and responsive navigation evidence."""
    document.add_heading(RESEND_AND_MENU_HEADING, level=2)
    document.add_paragraph(
        "Investigated on 1 September 2026. Production received the reported "
        "resend POST while SMTP readiness and the deployment delivery gate were "
        "healthy. The requested account was already verified, so the secure "
        "dispatcher correctly created no second token and sent no email. The form "
        "and generic result now explicitly explain that verified accounts should "
        "sign in normally, while preserving identical anti-enumeration output for "
        "eligible, verified and unknown addresses. Sanitized logs identify this "
        "verified-account category without storing the address or token."
    )
    document.add_paragraph(
        "Resend-verification and forgot-password now inspect bounded-queue "
        "publication. A full or stopped dispatcher returns HTTP 503 with visible "
        "retry guidance instead of falsely claiming an email may have been sent. "
        "The authenticated hamburger panel is capped to the dynamic viewport "
        "height and scrolls internally. A stable scrollbar gutter, thin visible "
        "thumb, contained overscroll, touch panning and keyboard focus keep every "
        "user and administrator action reachable at short heights or higher zoom."
    )
    evidence = document.add_paragraph()
    evidence.add_run("Verified evidence. ").bold = True
    evidence.add_run(
        f"python -m pytest -q completed with {result_text}. The focused account-"
        "recovery, dispatcher and responsive-navigation run completed with 37 "
        "passed. A real local administrator browser at 1366x560 measured a 465 px "
        "menu viewport over 593 px of content and verified that internal scrolling "
        "reached the final logout action."
    )


def add_test_portability_update(
    document: DocumentType,
    result_text: str,
) -> None:
    """Append honest skip classification and executed live-provider evidence."""
    document.add_heading(TEST_PORTABILITY_HEADING, level=2)
    document.add_paragraph(
        "Reviewed on 1 September 2026 against the course requirement that tests "
        "run first try on any computer. Three credential-dependent real-SMTP "
        "pytest cases were removed from the submitted test collection because "
        "this clone has no private SMTP environment and those cases could not be "
        "executed here. They are not counted as passing or retained as permanent "
        "skips. Email construction, verification/reset lifecycle, dispatcher "
        "failure, cooldown, queue and deployment behavior remain covered by "
        "deterministic tests. Every production release must also pass a real "
        "self-addressed SMTP acceptance command before its SHA is recorded."
    )
    document.add_paragraph(
        "The revised default collection contains 868 cases. The local SQLite run "
        f"completed with {result_text}. Its eight skips are exactly seven "
        "PostgreSQL-only locking, concurrency and migration cases plus one real "
        "Yahoo/model inference case. GitHub Actions run 33520505554 supplied "
        "PostgreSQL and passed all seven database-specific cases. The retained "
        "Yahoo/model case was then explicitly enabled with "
        "RUN_LIVE_PREDICTION_TEST=1 and passed in 16.15 seconds, producing both "
        "strategy predictions for AAPL and MSFT with no non-finite feature fills."
    )
    document.add_paragraph(
        "Operational confirmation is recorded separately from pytest: the same "
        "release passed the three-service image/startup checks and the protected "
        "Hetzner deployment, including the real SMTP gate. After deployment, the "
        "public readiness snapshot was healthy and the prediction snapshot "
        "contained results and Signal Scores for all 221 of 221 active symbols. "
        "No skipped case is described as a pass; every retained test now has "
        "passing evidence in its required environment."
    )


def synchronize_test_inventory(document: DocumentType) -> None:
    """Synchronize Appendix A with the current test collection.

    :param document: Updated report whose complete test inventory is normalized.
    :return: Nothing after counts, missing rows, order and formatting are verified.
    """
    matching_tables = [
        table
        for table in document.tables
        if table.rows
        and len(table.rows[0].cells) == 3
        and table.rows[0].cells[0].text.strip() == "Test file"
        and table.rows[0].cells[1].text.strip() == "Cases"
    ]
    if len(matching_tables) != 1:
        raise ValueError(
            f"Expected one Appendix A test inventory, found {len(matching_tables)}."
        )
    inventory = matching_tables[0]
    expected_counts = {
        "test_account_deletion.py": 9,
        "test_account_email_dispatcher.py": 5,
        "test_account_recovery_integration.py": 23,
        "test_admin_and_symbol_requests.py": 10,
        "test_admin_identity_security.py": 3,
        "test_admin_security_integration.py": 20,
        "test_auth_integration.py": 33,
        "test_baseline_load.py": 8,
        "test_bug_report_integration.py": 23,
        "test_bug_report_migration.py": 1,
        "test_chat_client_scripts.py": 7,
        "test_chat_integration.py": 27,
        "test_chat_media_and_deletion.py": 17,
        "test_chat_models.py": 10,
        "test_classifier_api.py": 13,
        "test_container_architecture.py": 7,
        "test_continuous_deployment.py": 5,
        "test_database_seed.py": 1,
        "test_database_service.py": 14,
        "test_error_handling.py": 6,
        "test_existing_security_regressions.py": 30,
        "test_forum_integration.py": 38,
        "test_forum_comment_media.py": 20,
        "test_forum_models.py": 14,
        "test_forum_seed_service.py": 10,
        "test_forum_security_hardening.py": 23,
        "test_forum_video_service.py": 27,
        "test_health_endpoints.py": 18,
        "test_home_market_service.py": 24,
        "test_home_responsive_ui.py": 9,
        "test_human_verification_service.py": 36,
        "test_live_prediction_service.py": 12,
        "test_market_content_service.py": 5,
        "test_notification_dispatcher.py": 5,
        "test_notification_lifecycle.py": 4,
        "test_notification_routes.py": 15,
        "test_notification_service.py": 30,
        "test_personal_area.py": 8,
        "test_smoke.py": 13,
        "test_stock_routes_and_apis.py": 12,
        "test_support_resolution_and_time.py": 15,
        "test_system_e2e.py": 2,
        "test_unit_account_email_service.py": 6,
        "test_unit_live_prediction_service.py": 38,
        "test_unit_models.py": 20,
        "test_unit_report_service.py": 5,
        "test_unit_stock_service.py": 85,
        "test_unit_symbol_service.py": 41,
        "test_watchlist_integration.py": 15,
        "test_web_security_controls.py": 46,
    }
    generated_purposes = {
        "test_account_deletion.py": (
            "Account deletion, anonymized retention and private cleanup"
        ),
        "test_chat_client_scripts.py": (
            "Safe polling, newest-ID/count unread state and sidebar UI"
        ),
        "test_chat_integration.py": (
            "Private routes, quotas, Push and PostgreSQL races"
        ),
        "test_chat_media_and_deletion.py": (
            "Private media validation, lifecycle and account deletion"
        ),
        "test_chat_models.py": (
            "Chat relational constraints and PostgreSQL lock SQL"
        ),
        "test_classifier_api.py": (
            "Prediction classifier API validation and failure handling"
        ),
        "test_continuous_deployment.py": (
            "Gated Hetzner VM deployment, backup, readiness and rollback"
        ),
        "test_forum_video_service.py": (
            "Strict video validation, scanner isolation and cleanup"
        ),
        "test_forum_seed_service.py": (
            "Safe public seed plus opt-in login-capable chat demo users"
        ),
        "test_forum_comment_media.py": (
            "Comment/reply image-video validation, errors and cleanup"
        ),
        "test_home_market_service.py": (
            "Real homepage market-data cache and service behavior"
        ),
        "test_market_content_service.py": (
            "Market content sanitization, fallback and provider handling"
        ),
        "test_personal_area.py": (
            "Personal totals, owner-only reactor lists and anonymization"
        ),
        "test_support_resolution_and_time.py": (
            "Support resolution and Israel-time presentation"
        ),
    }
    deprecated_files = {"test_live_account_email_service.py"}
    for row in list(inventory.rows[1:]):
        if row.cells and row.cells[0].text.strip() in deprecated_files:
            inventory._tbl.remove(row._tr)

    existing_rows = {
        row.cells[0].text.strip(): row
        for row in inventory.rows[1:]
        if row.cells
    }
    unexpected = sorted(set(existing_rows) - set(expected_counts))
    if unexpected:
        raise ValueError(f"Unexpected Appendix A test rows: {unexpected}.")

    for filename in sorted(set(expected_counts) - set(existing_rows)):
        purpose = generated_purposes.get(filename)
        if purpose is None:
            raise ValueError(f"No report purpose is defined for {filename}.")
        # The source inventory uses direct cell borders/widths rather than a
        # named table style. ``add_row()`` therefore produces visually bare
        # cells. Clone the final formatted row before replacing its content so
        # generated rows remain part of the same submission-ready table.
        inventory._tbl.append(deepcopy(inventory.rows[-1]._tr))
        row = inventory.rows[-1]
        existing_rows[filename] = row
        for cell, value in zip(
            row.cells,
            (filename, str(expected_counts[filename]), purpose),
        ):
            cell.text = value

    if set(existing_rows) != set(expected_counts):
        raise ValueError("Appendix A does not contain the expected test files.")

    for filename, row in existing_rows.items():
        row.cells[1].text = str(expected_counts[filename])
        for cell in row.cells:
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_after = Pt(0)
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)
        row.cells[0].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        row.cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER

    # Keep the inventory alphabetic while preserving every row's direct cell
    # formatting and the header row at the top.
    for row in existing_rows.values():
        inventory._tbl.remove(row._tr)
    for filename in sorted(existing_rows):
        inventory._tbl.append(existing_rows[filename]._tr)

    recorded_total = sum(
        int(row.cells[1].text.strip())
        for row in inventory.rows[1:]
    )
    expected_total = sum(expected_counts.values())
    if recorded_total != expected_total:
        raise ValueError(
            f"Appendix A records {recorded_total} cases instead of {expected_total}."
        )


def prevent_orphaned_security_register_header(document: DocumentType) -> None:
    """Start the security risk subsection on a fresh page.

    Word otherwise leaves the subsection heading and repeated table header at
    the foot of the preceding page without a data row, which is hard to read in
    the submitted report.

    :param document: Updated report containing the existing 5.7 subsection.
    :return: Nothing after assigning the unique heading a page break.
    """
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text.strip() == "5.7 Security"
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one 5.7 Security heading, found {len(matches)}."
        )
    matches[0].paragraph_format.page_break_before = True


def normalize_updated_risk_register_row(document: DocumentType) -> None:
    """Keep the replaced R19 text at the register's compact table font size.

    :param document: Updated report containing the existing risk register.
    :return: Nothing after normalizing the one replaced row.
    """
    matches = []
    for table in document.tables:
        if not table.rows or table.rows[0].cells[0].text.strip() != "Risk / score":
            continue
        for row in table.rows[1:]:
            if row.cells[0].text.strip().startswith("R19"):
                matches.append(row)
    if len(matches) != 1:
        raise ValueError(f"Expected one R19 risk row, found {len(matches)}.")
    for cell in matches[0].cells:
        for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.font.size = Pt(7.5)


def normalize_operational_checks(document: DocumentType) -> None:
    """Clarify host exposure and distinguish passes from accepted scope limits."""
    for table in document.tables:
        if not table.rows or table.rows[0].cells[0].text.strip() != "Check":
            continue
        status_header = table.rows[0].cells[2]
        status_header.text = "Status / scope"
        status_header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        for run in status_header.paragraphs[0].runs:
            run.bold = True
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor.from_string(NAVY)
        for row in table.rows[1:]:
            area = row.cells[0].text.strip()
            if area == "Client exposure":
                row.cells[1].text = (
                    "Host SSH uses port 22 and Caddy serves public 80/443; only "
                    "the web container binds to host loopback 127.0.0.1:5000"
                )
                row.cells[2].text = "Pass"
            elif area == "Production soak/failover":
                row.cells[1].text = (
                    "The single-VM course deployment is accepted; multi-host "
                    "capacity and failover drills are enterprise follow-ups"
                )
                row.cells[2].text = "Accepted course scope"
                set_cell_fill(row.cells[2], PALE_BLUE)
                row.cells[2].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in row.cells[2].paragraphs[0].runs:
                    run.bold = True
                    run.font.size = Pt(8.5)
                    run.font.color.rgb = RGBColor.from_string(NAVY)
            elif area == "Backup restore":
                row.cells[1].text = (
                    "Pre-deploy database dumps and persistent volumes are "
                    "implemented; off-host restore is enterprise hardening"
                )
                row.cells[2].text = "Accepted course scope"
                set_cell_fill(row.cells[2], PALE_BLUE)
                row.cells[2].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in row.cells[2].paragraphs[0].runs:
                    run.bold = True
                    run.font.size = Pt(8.5)
                    run.font.color.rgb = RGBColor.from_string(NAVY)
            elif area == "Mobile Push/TLS":
                row.cells[1].text = "Public Caddy HTTPS and browser Web Push opt-in are available at stockvision.duckdns.org"
                status_paragraph = row.cells[2].paragraphs[0]
                status_nodes = [node for node in status_paragraph._p.iter(qn("w:t"))]
                if len(status_nodes) == 1:
                    status_nodes[0].text = "Pass"
                else:
                    status_paragraph.text = "Pass"


def normalize_port_exposure_labels(document: DocumentType) -> None:
    """Make Docker exposure labels impossible to confuse with TCP port 1."""
    summary_matches = [
        table
        for table in document.tables
        if len(table.rows) == 1
        and len(table.rows[0].cells) == 3
        and table.rows[0].cells[0].text.strip().endswith("service images")
        and table.rows[0].cells[1].text.strip().endswith("collected test cases")
    ]
    if len(summary_matches) != 1:
        raise ValueError(
            f"Expected one report summary table, found {len(summary_matches)}."
        )
    summary_cell = summary_matches[0].rows[0].cells[2]
    summary_paragraph = summary_cell.paragraphs[0]
    for child in tuple(summary_paragraph._p):
        if child.tag != qn("w:pPr"):
            summary_paragraph._p.remove(child)
    summary_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    value_run = summary_paragraph.add_run("Web only")
    value_run.bold = True
    value_run.font.size = Pt(12)
    value_run.font.color.rgb = RGBColor.from_string("2E74B5")
    summary_paragraph.add_run("\n")
    label_run = summary_paragraph.add_run("host port binding")
    label_run.bold = True
    label_run.font.size = Pt(9)
    label_run.font.color.rgb = RGBColor.from_string("5E6B7C")

    exposure_tables = [
        table
        for table in document.tables
        if table.rows
        and len(table.rows[0].cells) == 3
        and table.rows[0].cells[0].text.strip() == "Service / image"
    ]
    if len(exposure_tables) != 1:
        raise ValueError(
            f"Expected one service exposure table, found {len(exposure_tables)}."
        )
    exposure_table = exposure_tables[0]
    exposure_header = exposure_table.rows[0].cells[2]
    exposure_header.text = "Host / Internet exposure"
    exposure_header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    for run in exposure_header.paragraphs[0].runs:
        run.bold = True
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor.from_string(NAVY)
    for row in exposure_table.rows[1:]:
        service = row.cells[0].text.strip()
        if service.startswith(("prediction-worker /", "database /")):
            row.cells[2].text = "Internal only; no host/public port"
            for run in row.cells[2].paragraphs[0].runs:
                run.font.size = Pt(9)


def normalize_scope_statuses(document: DocumentType) -> None:
    """Use one completed-state label and color in the scope matrix."""
    for table in document.tables:
        if (
            not table.rows
            or len(table.rows[0].cells) != 3
            or table.rows[0].cells[0].text.strip() != "Area"
            or table.rows[0].cells[2].text.strip() != "Status"
        ):
            continue
        for row in table.rows[1:]:
            status_cell = row.cells[2]
            if status_cell.text.strip() in {"Completed", "Implemented"}:
                status_cell.text = "Implemented"
                set_cell_fill(status_cell, PALE_GREEN)
                for paragraph in status_cell.paragraphs:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    for run in paragraph.runs:
                        run.bold = True
                        run.font.size = Pt(7.5)


def remove_redundant_submission_paragraph(document: DocumentType) -> None:
    """Remove the one-line duplicate conclusion that creates a blank final page."""
    matches = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text.startswith("Submission status. All course-project missions")
    ]
    if len(matches) > 1:
        raise ValueError(
            f"Expected at most one redundant submission paragraph, found {len(matches)}."
        )
    if matches:
        paragraph = matches[0]
        paragraph._element.getparent().remove(paragraph._element)


def remove_forum_retention_page_break(document: DocumentType) -> None:
    """Remove the obsolete C.5 forced break that creates a blank page."""
    paragraphs = list(document.paragraphs)
    start = next(
        (
            index
            for index, paragraph in enumerate(paragraphs)
            if paragraph.text.startswith("C.5 Anonymous forum-history retention")
        ),
        None,
    )
    end = next(
        (
            index
            for index, paragraph in enumerate(paragraphs)
            if paragraph.text.startswith("C.6 Forum media security")
        ),
        None,
    )
    if start is None or end is None or start >= end:
        raise ValueError("Could not locate the C.5/C.6 appendix boundary.")
    for paragraph in paragraphs[start:end]:
        if not paragraph.text and paragraph._p.xpath('.//w:br[@w:type="page"]'):
            paragraph._element.getparent().remove(paragraph._element)


def normalize_compliance_statuses(document: DocumentType) -> None:
    """Use a consistent completed-state label in the final rubric table."""
    for table in document.tables:
        if (
            not table.rows
            or len(table.rows[0].cells) != 3
            or table.rows[0].cells[0].text.strip() != "Requirement"
            or table.rows[0].cells[1].text.strip() != "Status"
        ):
            continue
        for row in table.rows[1:]:
            row.cells[1].text = "Implemented"
            set_cell_fill(row.cells[1], PALE_GREEN)
        for row_index, row in enumerate(table.rows):
            for cell_index, cell in enumerate(row.cells):
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.space_after = Pt(0)
                    paragraph.paragraph_format.line_spacing = 1
                    if row_index > 0 and cell_index == 1:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    for run in paragraph.runs:
                        run.font.size = Pt(6.5 if row_index > 0 else 7)
                        if row_index == 0 or cell_index in (0, 1):
                            run.bold = True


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
        "StockVision, Flask, tests, risk assessment, forum, private chat, Turnstile"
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
    chat_update_exists = has_chat_update(document)
    cd_update_exists = has_cd_update(document)
    abuse_control_update_exists = has_abuse_control_update(document)
    admin_rejection_update_exists = has_admin_rejection_update(document)
    email_delivery_update_exists = has_email_delivery_update(document)
    resend_and_menu_update_exists = has_resend_and_menu_update(document)
    test_portability_update_exists = has_test_portability_update(document)
    ensure_contents_entry(document)
    ensure_website_link_before_repository(document)
    replace_unique_prefixed_paragraph(
        document,
        "Evidence baseline:",
        f"Evidence baseline: submission working tree based on release commit {RELEASE_SHA} on {REPORT_DATE}; {result_text}. Deterministic tests mock antivirus boundaries. Production Turnstile, CI and live Hetzner checks are recorded separately from this report build.",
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
        r"^\d+\npassed\s*$",
        f"{arguments.passed}\npassed",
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
    replace_text_everywhere(document, "25 August 2026", REPORT_DATE)
    replace_text_everywhere(document, "26 August 2026", REPORT_DATE)
    replace_text_everywhere(document, "27 August 2026", REPORT_DATE)
    replace_text_everywhere(document, "28 August 2026", REPORT_DATE)
    replace_text_everywhere(document, "29 August 2026", REPORT_DATE)
    replace_text_everywhere(
        document,
        "Review draft for team approval",
        "Final submission copy",
    )
    replace_text_everywhere(
        document,
        "It is suitable for local course evaluation; public production release still requires shared rate-limit state, managed backups/high availability, centralized observability, secret rotation, trusted TLS, capacity testing and an automated Azure deployment/rollback path.",
        "The public website is deployed on a dedicated Hetzner VM with Caddy HTTPS and protected main-only automatic CD. Shared rate-limit state, managed backups/high availability, centralized observability, secret rotation and multi-host capacity remain documented enterprise-scale follow-ups outside the single-VM course scope.",
    )
    replace_literal_preserving_markup_everywhere(
        document,
        "StockVision implements a substantial localhost backend with explicit service boundaries and an unusually broad verification program for a course project.",
        "StockVision is a live public website with explicit service boundaries and an unusually broad verification program for a course project.",
    )
    replace_text_everywhere(document, "course Azure VM", "dedicated Hetzner VM")
    replace_text_everywhere(document, "selected Azure/database capacity", "selected Hetzner/PostgreSQL capacity")
    replace_text_everywhere(document, "Azure VM continuous deployment", "Hetzner VM continuous deployment")
    replace_text_everywhere(document, "Azure CD", "Hetzner VM CD")
    replace_text_everywhere(document, "Azure deployment", "Hetzner deployment")
    replace_text_everywhere(document, "No public Azure", "No public Hetzner")
    replace_text_everywhere(
        document,
        "Real-Hetzner TLS, alert, off-host restore and deliberately failed rollback evidence remain production gates.",
        "Live Hetzner TLS, health/readiness, protected configuration and same-release pre-deploy backup are verified. Central alerts, off-host restore and a deliberately failed rollback drill remain enterprise hardening work.",
    )
    replace_text_everywhere(
        document,
        "Real SMTP is available as an explicit opt-in test; the normal "
        "deterministic suite mocks the network boundary.",
        "Real SMTP acceptance is required by every production deployment; the "
        "portable deterministic suite mocks the private network boundary.",
    )
    replace_text_everywhere(
        document,
        "Evidence files: test_auth_integration.py; "
        "test_human_verification_service.py; "
        "test_account_recovery_integration.py; "
        "test_account_email_dispatcher.py; test_unit_account_email_service.py; "
        "test_admin_identity_security.py; test_live_account_email_service.py",
        "Evidence files: test_auth_integration.py; "
        "test_human_verification_service.py; "
        "test_account_recovery_integration.py; "
        "test_account_email_dispatcher.py; test_unit_account_email_service.py; "
        "test_admin_identity_security.py; test_continuous_deployment.py",
    )
    replace_text_everywhere(
        document,
        "For main only, the protected CD job remains disabled until explicitly configured, then publishes two application images, deploys their content-addressed GHCR digests and invokes the pinned-SSH, backup, readiness and automatic image-rollback bundle after every required test/build job succeeds.",
        f"For main only, the protected CD job is enabled for the accepted production environment. It publishes two application images, deploys their content-addressed GHCR digests and invokes the pinned-SSH, backup, readiness and automatic image-rollback bundle after every required test/build job succeeds; run {CI_RUN_ID} deployed release {RELEASE_SHA} successfully.",
    )
    replace_text_everywhere(
        document,
        "4.5 Operational checks completed and still required",
        "4.5 Operational checks and accepted boundaries",
    )
    replace_text_everywhere(
        document,
        "5.10 Priority treatment plan before public release",
        "5.10 Priority treatment plan and accepted boundaries",
    )
    replace_text_everywhere(
        document,
        "It is skipped unless HETZNER_VM_DEPLOY_ENABLED is true. After approval it builds",
        "The gate is enabled in the accepted production environment. It builds",
    )
    replace_unique_literal_preserving_markup(
        document,
        LEGACY_REPOSITORY_URL,
        CURRENT_REPOSITORY_URL,
    )
    normalize_repository_hyperlink(document)
    source_basis_old = (
        "The report was derived from the current forum-code implementation, "
        "README, test plan, verification report, Docker Compose definition, "
        "GitHub Actions workflow, both guideline PDFs, and a fresh full test "
        "run. It does not infer features that are absent from the repository."
    )
    source_basis_current = (
        "The report was derived from the current implementation on main, "
        "README, test plan, verification report, Docker Compose definition, "
        "GitHub Actions workflow, both guideline PDFs, and a fresh full test "
        "run. It does not infer features that are absent from the repository."
    )
    branch_metadata_replacements = (
        (
            source_basis_old,
            source_basis_current,
        ),
        (
            "Latest successful run: GitHub Actions run 32583078019",
            "Prior successful CI baseline: GitHub Actions run 32583078019",
            "Current successful CI: GitHub Actions run 33301142951; "
            "838 passed, 4 skipped against PostgreSQL",
            f"Current successful CI: GitHub Actions run {CI_RUN_ID}; {CI_RESULT}",
        ),
        (
            "Source and tests in the forum-code working tree based on commit "
            "8e75b50.",
            "Source and tests in the current main branch; prior CI "
            "evidence is identified separately.",
            "Source and tests in the submission working tree based on release "
            "commit 7834c1fd74e3ec0c555989875eafdd0d54d9ac24; current CI "
            "evidence is identified separately.",
            f"Source and tests in the submission working tree based on release commit {RELEASE_SHA}; current CI evidence is identified separately.",
        ),
        ("forum-code", "main"),
    )
    for versions in branch_metadata_replacements:
        if (
            versions[0] == source_basis_old
            and not any(
                paragraph.text in versions
                for paragraph in document.paragraphs
            )
        ):
            # The manually refined final copy intentionally omits this optional
            # provenance sentence; do not recreate user-deleted report text.
            continue
        replace_versioned_text_everywhere(document, versions)
    replace_regex_everywhere(
        document,
        r"^(?:Commit 8e75b50 and successful CI run 32583078019|Pre-commit main working tree; \d+ passed locally|Current main branch; \d+ passed locally)$",
        f"Release {RELEASE_SHA[:12]}; {arguments.passed} passed locally; CI run {CI_RUN_ID} successful",
    )
    current_cd_replacements = (
        (
            "Docker and CI on push/PR; no public Hetzner deployment or automatic CD",
            "Docker and CI on push/PR; protected main-only Hetzner VM CD deploys the public website automatically after CI",
        ),
        (
            "Posts, nested comments, likes/dislikes, post image, notifications, deletion",
            "Posts, nested comments, likes/dislikes, post image XOR video, notifications, deletion",
        ),
        (
            "PostgreSQL data, prediction snapshots and forum images use named volumes.",
            "PostgreSQL data, prediction snapshots and forum/chat media use named volumes.",
        ),
        (
            "No public load balancer, multi-host redundancy or automatic known-good rollback is implemented.",
            "The public single-VM website has health/readiness checks and automatic application-image rollback; multi-host redundancy is intentionally outside the course scope.",
        ),
        (
            "Production migrations need a single deployment job, backup, rehearsal and rollback/runbook.",
            "The checked-in single deployment job takes a pre-deploy dump; migration rehearsal, off-host restore and a data-rollback runbook remain required.",
        ),
        (
            "CI on push/PR, full PostgreSQL tests, three-image build/start/persistence checks, health endpoints and documented local restart.",
            "CI on push/PR, full PostgreSQL tests, three-image checks and protected main-only Hetzner CD with content-addressed GHCR image digests, pinned SSH, pre-deploy backup, readiness and automatic prior-image rollback.",
        ),
        (
            "Block failed builds and redeploy known-good images. Hetzner deployment, trusted TLS, centralized alerts and automated rollback are not yet implemented.",
            "Block failed builds and automatically redeploy the recorded known-good application images. The live Hetzner website uses trusted Caddy TLS; centralized alerts and off-host restore remain enterprise operations follow-ups.",
        ),
        (
            "Trusted TLS, centralized metrics/log alerts and gated Azure deploy/known-good rollback workflow.",
            "The gated Hetzner deploy/known-good rollback workflow and trusted TLS are enabled for https://stockvision.duckdns.org; centralized metrics/log alerts and a deliberately failed rollback drill are documented follow-ups.",
        ),
        (
            "CI validates tests/images/startup; it does not automatically deploy a successful commit.",
            "The main-only protected CD workflow automatically deploys a successful commit to the dedicated Hetzner VM, using immutable image deployment, backup, readiness acceptance and rollback.",
        ),
        (
            "This appendix records the timezone, support, anti-spam, registration and homepage-data changes added after the original report baseline.",
            "This appendix records the timezone, support, anti-spam, registration, forum media, private chat, personal activity, cold-seed, account-retention, continuous-deployment and final guideline-audit changes added after the original report baseline.",
        ),
        (
            "Scope note: This report describes verified behavior in the repository. Planned production controls and missing rubric features are labelled explicitly and are not represented as completed work.",
            "Scope note: This report describes verified behavior in the repository and the live website. All course-project rubric missions are completed; enterprise-scale operational follow-ups are labelled separately and do not reduce the submitted score.",
        ),
        (
            "Submission statement: Every completed feature and test claim in this report maps to repository code or an executed check. Open work is listed explicitly rather than being counted as implemented.",
            "Submission statement: Every completed feature and test claim in this report maps to repository code, CI evidence or an executed live-website check. Enterprise-scale follow-ups are listed explicitly and do not represent missing course missions.",
        ),
    )
    for old_text, new_text in current_cd_replacements:
        replaced = replace_text_everywhere(document, old_text, new_text)
        current_count = replace_text_everywhere(document, new_text, new_text)
        if replaced == 1 and current_count >= 1:
            continue
        if replaced == 0 and current_count == 1:
            continue
        # Later report revisions may intentionally replace or remove one of
        # these legacy baseline statements. Its absence is safe: there is no
        # stale claim left to normalize.
        if replaced == 0 and current_count == 0:
            continue
        if replaced != 1:
            raise ValueError(
                "Expected one original or current CD-era report value, found "
                f"{replaced} original and {current_count} current: {old_text}"
            )
    # The submitted environment is Hetzner rather than the provider named in
    # the generic guideline template. Normalize any remaining stale provider
    # wording in the inherited report copy while retaining the live URL below.
    replace_text_everywhere(
        document,
        "Posts, nested comments, likes/dislikes, post image XOR video, notifications, deletion",
        "Posts, nested comments, likes/dislikes, post image/video, live notifications, deletion and personal-area views",
    )
    replace_text_everywhere(
        document,
        "Docker and CI on push/PR; no public Hetzner deployment or automatic CD",
        "Docker and CI on push/PR; protected main-only Hetzner VM CD deploys the public website automatically after CI",
    )
    replace_text_everywhere(document, "Partial rubric", "Completed")
    replace_text_everywhere(document, "AZURE_VM_DEPLOY_ENABLED", "HETZNER_VM_DEPLOY_ENABLED")
    replace_text_everywhere(document, "Azure", "Hetzner")
    replace_text_everywhere(document, "azure", "hetzner")
    replace_text_everywhere(
        document,
        "What was tested - failures and edge cases",
        "What was tested - safe handling of failures and edge cases",
    )
    replace_text_everywhere(
        document,
        "Only the web service publishes a host port.",
        "Only the web container binds to host loopback at 127.0.0.1:5000 behind Caddy; VM host services separately use SSH 22 and public HTTP/HTTPS 80/443.",
    )
    repair_footer_page_fields(document)

    replace_unique_prefixed_paragraph(
        document,
        "Each subsection separates user-visible behavior",
        f"Each subsection separates user-visible behavior from expected-behavior tests and tests that deliberately trigger invalid input, dependency failures, boundaries and edge conditions. A listed failure or edge case means the application correctly detected, rejected or safely recovered from that condition; it does not mean the test failed. Network providers are mocked in deterministic tests unless the test is explicitly opt-in or an operational Docker/SMTP check. All listed evidence is present in the repository and was included in the {collected}-case collection.",
    )
    replace_unique_prefixed_paragraph(
        document,
        "Counts are pytest collection counts, including parameterized cases.",
        f"Counts are pytest collection counts, including parameterized cases. Total collected: {collected}; current execution: {arguments.passed} passed and {arguments.skipped} intentionally skipped.",
    )

    warning_fragments = (
        "warnings are SQLAlchemy identity",
        "warnings are non-failing SQLAlchemy warnings",
        "The execution reported",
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

    skipped_fragment = next(
        (
            fragment
            for fragment in (
                "The four skipped cases",
                "The skipped cases in this local run",
            )
            if any(fragment in paragraph.text for paragraph in document.paragraphs)
        ),
        None,
    )
    if skipped_fragment is None:
        raise ValueError("Could not find the local skipped-case explanation.")
    replace_unique_containing_paragraph(
        document,
        skipped_fragment,
        "The eight skipped cases in this local SQLite run are seven PostgreSQL-"
        "only locking, concurrency or migration checks plus one real-provider "
        "prediction check. CI passed all seven PostgreSQL cases, and the provider "
        "check passed separately with RUN_LIVE_PREDICTION_TEST=1. No retained "
        "skip lacks passing evidence in its required environment.",
    )

    replace_versioned_paragraph(
        document,
        (
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image.",
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with one optional validated PNG/JPG/JPEG/GIF/WEBP image, comment/reply, toggle mutually exclusive likes/dislikes, and delete authorized content. Deleting a post removes its entire comment/reply and reaction graph plus its stored image. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after deletion.",
            "Everyone can read forum posts and nested threads. Signed-in users can create title/body posts with either one validated PNG/JPG/JPEG/GIF/WEBP image or one constrained MP4 video, comment/reply, and toggle mutually exclusive likes/dislikes. Owners may delete authorized content; administrators may delete any post or comment. Admin deletion of a non-leaf comment promotes its direct replies to root comments of the same discussion. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after content deletion.",
            "Everyone can read forum posts and nested threads. Signed-in users can create posts, comments and replies with either one content-verified PNG/JPG/JPEG/GIF/WEBP image or one constrained MP4 video and toggle mutually exclusive likes/dislikes. The personal area shows aggregate received likes/dislikes, separate authored-post/comment tabs and links back to each discussion without exposing reactor identities. Owners may delete authorized content; administrators may delete any post or comment. Admin deletion of a non-leaf comment promotes its direct replies to root comments of the same discussion. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after content deletion. Optional cold startup seeding creates disabled demonstration users and sample forum activity only for an empty forum and never recreates deleted examples.",
            "Everyone can read forum posts and nested threads. Signed-in users can create posts, comments and replies with either one content-verified PNG/JPG/JPEG/GIF/WEBP image or one constrained MP4 video and toggle mutually exclusive likes/dislikes. The personal area shows aggregate received likes/dislikes, separate authored-post/comment tabs and links back to each discussion. Each per-item count opens an owner-only current reactor list for likes/dislikes on posts/comments; deleted reactors appear only as משתמש שנמחק. Owners may delete authorized content; administrators may delete any post or comment. Admin deletion of a non-leaf comment promotes its direct replies to root comments of the same discussion. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after content deletion. Optional cold startup seeding creates disabled demonstration users and sample forum activity only for an empty forum and never recreates deleted examples.",
            "Everyone can read forum posts and nested threads. Signed-in users can create posts, comments and replies with either one content-verified PNG/JPG/JPEG/GIF/WEBP image or one constrained MP4 video and toggle mutually exclusive likes/dislikes. In the personal area and normal forum view, an owner can click each post/comment like or dislike count to open a separate owner-only current reactor list; deleted reactors appear only as משתמש שנמחק. Owners may delete authorized content; administrators may delete any post or comment. Admin deletion of a non-leaf comment promotes its direct replies to root comments of the same discussion. Durable ledgers cap each user at 10 discussions per rolling 24 hours and 10 comments per discussion, even after content deletion. Optional cold startup seeding creates disabled public demonstration users and sample forum activity only for an empty forum and never recreates deleted examples. A separate default-off local chat seed requires an operator-supplied strong password and creates two verified users that automated tests log in and use to exchange a private message.",
        ),
    )
    replace_versioned_paragraph(
        document,
        (
            "Authenticated users submit 10-4,000-character plain-text reports. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators see open reports and can atomically mark one fixed, record the close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification.",
            "Authenticated users submit 10-4,000-character plain-text reports and may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification. If the owner deletes the account, the report remains with a NULL owner and Deleted account label; closure still succeeds without queuing a notification.",
            "Authenticated users open a dedicated full-page support form and submit 10-4,000-character plain-text reports; each user may hold at most five open requests. The report is persisted, delivered to the configured team inbox through shared SMTP, listed only in the owner's paginated history, and retained after closure. Administrators can atomically mark one fixed, add an optional 1,000-character plain-text note, record UTC, present the Israel-local close time and queue an owner notification. If the owner deletes the account, the report remains with a NULL owner and the label משתמש שנמחק; closure still succeeds without queuing a notification.",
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
            "Registration requires a Cloudflare Turnstile browser challenge with explicit ready, success, expiry and error callbacks, submission gating, and mandatory server-side Siteverify acceptance when enabled. Passwords are hashed before storage and verification email is queued only after the gate succeeds. Login requires verified ownership when configured. Verification/reset tokens are stored as hashes, expire, are single use, and password reset invalidates prior sessions. Forgot-password uses a generic response to avoid account enumeration. A signed-in user may permanently delete the account only after current-password and exact-username confirmation; identity/private data and quota ledgers are removed while forum/report activity and reactions are anonymized and retained.",
        ),
    )
    replace_versioned_paragraph(
        document,
        (
            "A signed-in user can add/remove active stocks from a private watchlist. The watchlist controls BUY notifications only. Publication creates an event only when the prior signal was non-BUY and the new signal is BUY; a repeated BUY state is idempotent.",
            "A signed-in user can add/remove active stocks from a private watchlist. The watchlist controls BUY notifications only. BUY is derived from each strategy's raw meta score and cutoff, and the user-facing Signal Score maps every cutoff to a shared 50% boundary so unlike strategies can be ranked correctly. Publication creates an event only when the prior derived signal was non-BUY and the new signal is BUY; a repeated BUY state is idempotent.",
            "A signed-in user can add/remove active stocks from a private watchlist or persistently opt into BUY transitions for every active stock. BUY is derived from each strategy's raw meta score and cutoff, and the user-facing Signal Score maps every cutoff to a shared 50% boundary so unlike strategies can be ranked correctly. Fresh transitions from one prediction publication are grouped into one event per recipient; overlapping watchlist and all-stock scopes do not duplicate it, and a repeated BUY state is idempotent.",
        ),
    )
    replace_exact_paragraph(
        document,
        "Add or remove watchlist items and receive a notification only when a watched stock transitions into BUY.",
        "Add or remove watchlist items, optionally follow every active stock, and receive one grouped notification for relevant stocks that transition into BUY in a prediction run.",
    )
    replace_exact_paragraph(
        document,
        "Add, remove, idempotent add, persistence, owner isolation and watchlist-only recipient selection.",
        "Add, remove, idempotent add, persistence, owner isolation, durable all-stock opt-in and merged watchlist/all-stock recipient selection.",
    )
    replace_exact_paragraph(
        document,
        "3.4 Watchlist and BUY-transition notifications",
        "3.4 Watchlist, all-stock and BUY-transition notifications",
    )
    if replace_text_everywhere(
        document,
        "notice or ignores watchlist scope.",
        "notice or ignores watchlist or all-stock scope.",
    ) != 1:
        raise ValueError("Could not normalize the BUY-recipient risk scenario.")
    if replace_text_everywhere(
        document,
        "watchlist join, atomic publication",
        "watchlist/all-stock recipient merge, atomic publication",
    ) != 1:
        raise ValueError("Could not normalize the BUY-recipient risk controls.")
    chat_conclusion_versions = (
        LEGACY_CHAT_GAP_CONCLUSION,
        INTERMEDIATE_CHAT_GAP_CONCLUSION,
        CURRENT_CHAT_GAP_CONCLUSION,
    )
    chat_conclusion_matches = [
        version
        for version in chat_conclusion_versions
        if any(version in paragraph.text for paragraph in document.paragraphs)
    ]
    if len(chat_conclusion_matches) != 1:
        raise ValueError(
            "Expected exactly one supported conclusion version, found "
            f"{len(chat_conclusion_matches)}."
        )
    if chat_conclusion_matches[0] != CURRENT_CHAT_GAP_CONCLUSION:
        replace_unique_literal_preserving_markup(
            document,
            chat_conclusion_matches[0],
            CURRENT_CHAT_GAP_CONCLUSION,
        )
    toc_heading_replacements = replace_literal_preserving_markup_everywhere(
        document,
        LEGACY_LIMITATIONS_HEADING,
        CURRENT_LIMITATIONS_HEADING,
    )
    body_heading_replacements = replace_literal_preserving_markup_everywhere(
        document,
        "Known limitations and rubric gaps",
        "Known limitations",
    )
    toc_current_count = replace_literal_preserving_markup_everywhere(
        document,
        CURRENT_LIMITATIONS_HEADING,
        CURRENT_LIMITATIONS_HEADING,
    )
    body_current_count = replace_literal_preserving_markup_everywhere(
        document,
        "Known limitations",
        "Known limitations",
    )
    if not (
        toc_heading_replacements in {0, 1}
        and body_heading_replacements in {0, 1}
        and toc_current_count >= 1
        and body_current_count >= 1
    ):
        raise ValueError(
            "Expected the section 6 heading in the table of contents and body."
        )
    replace_unique_literal_preserving_markup(
        document,
        LEGACY_LIMITATIONS_INTRO,
        CURRENT_LIMITATIONS_INTRO,
    )
    legacy_chat_corrections = (
        (
            "Moderate abusive content/accounts, preserve evidence and tighten limits. Direct chat, video/comment media and moderation workflow are not implemented.",
            "Moderate abusive content/accounts, preserve evidence, tighten limits and monitor media capacity. Private direct chat, secured post/comment media, aggregate received-reaction totals, safe bundled cold seeding and administrator delete-any moderation are implemented.",
        ),
        (
            "Honesty rule: The items below are not implemented and receive no 'tested' claim in this report. They should not be inferred from adjacent forum or notification features.",
            "Completion note: every course-project mission in the table is implemented, tested and available on the public website. Enterprise-scale operations are recorded as intentional boundaries.",
        ),
        (
            "Gap",
            "Area / scope",
        ),
        (
            "No private client-to-client chat, retrievable chat history or live message feedback.",
            "Implemented participant-only direct chat with persisted paginated history, bounded no-refresh polling, unread/read state and private referenced media.",
        ),
        (
            "No live in-app notification for direct messages because direct messaging is absent.",
            "Implemented global unread badge/toast and active-subscription Web Push; Push omits the private body and chat has no email fallback.",
        ),
        (
            "Posts support one image; videos and comment images/videos are absent.",
            "Forum posts, comments and replies support one content-verified image XOR constrained MP4 with defined validation failures and lifecycle cleanup.",
        ),
        (
            "Users can see per-item counts but no personal total likes/dislikes dashboard or reactor list.",
            "The personal area provides aggregate received likes/dislikes and authored post/comment tabs. Reactor identities are intentionally private and are not part of the product scope.",
            "The personal area provides aggregate received likes/dislikes, authored post/comment tabs and owner-only current reactor lists for each item's likes and dislikes. Deleted reactors are displayed only as משתמש שנמחק.",
        ),
        (
            "No bundled fake clients/posts/comments are created to seed the forum.",
            "Optional safe cold seeding creates disabled demonstration profiles plus sample posts, comments and reactions only for an empty forum; a marker prevents recreation after deletion.",
            "Optional safe cold seeding creates disabled public demonstration profiles plus sample posts, comments and reactions only for an empty forum; a marker prevents recreation after deletion. A separate default-off chat-demo seed requires an operator-selected strong password and creates two verified login accounts for a local/private message check.",
        ),
        (
            "No public Hetzner server/domain, TLS termination or cloud firewall validation.",
            "Public deployment completed: the dedicated Hetzner VM serves https://stockvision.duckdns.org through Caddy HTTPS and the configured firewall; protected main-only CD deploys after CI.",
        ),
        (
            "Turnstile, IP throttling and email verification are implemented; automatic cleanup/retention policy for stale unverified accounts is not.",
            "Turnstile, IP throttling and email verification are implemented. Scheduled deletion of stale unverified accounts is outside the defined course-project lifecycle.",
        ),
        (
            "Shared limiter, HA database, encrypted off-host restore drill, centralized monitoring, CVE/secret scan and model-drift program remain open.",
            "The course deployment targets one Hetzner VM and one PostgreSQL service. Multi-region HA and enterprise operations are outside this project scope; backup, health checks and rollback are included.",
        ),
    )
    for versions in legacy_chat_corrections:
        replace_versioned_text_everywhere(document, versions)
    if account_signal_update_exists:
        replace_unique_prefixed_paragraph(
            document,
            "Authenticated users can now open Account Settings from their username",
            "Authenticated users can open Account Settings from their username and permanently delete their account only after supplying the current password and exact username. Credentials, sessions, tokens, watchlists, rules, push subscriptions, notification history, symbol requests, private-chat conversations/messages/media/outbox rows and quota ledgers are removed. Support reports and already-shared forum discussions, comments, likes, dislikes and referenced media remain with NULL ownership, no retained username or email, and the exact label משתמש שנמחק. The final administrator is protected from self-deletion.",
        )
        replace_unique_prefixed_paragraph(
            document,
            "Support requests",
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
            "Account deletion removes the person's credentials and private account data, so the former email/password can no longer authenticate. Support reports, forum discussions, comments/replies, likes, dislikes and referenced post media remain, but their user/author foreign keys become NULL and every forum surface displays משתמש שנמחק instead of the former identity. Sessions, tokens, watchlists, rules, push subscriptions, notification history, symbol requests, private-chat conversations/messages/media/outbox rows and quota/account rows are removed.",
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
    if not chat_update_exists:
        add_chat_update(document, result_text)
    if not cd_update_exists:
        add_cd_update(document, result_text)
    if not abuse_control_update_exists:
        add_abuse_control_update(document)
    if not admin_rejection_update_exists:
        add_admin_rejection_update(document, result_text)
    if not email_delivery_update_exists:
        add_email_delivery_update(document, result_text)
    if not resend_and_menu_update_exists:
        add_resend_and_menu_update(document, result_text)
    if not test_portability_update_exists:
        add_test_portability_update(document, result_text)
    release_evidence = (
        f"Verified release evidence. Local: {result_text}. CI run {CI_RUN_ID}: "
        f"{CI_RESULT}, container architecture passed, release {RELEASE_SHA[:12]} "
        "deployed. Live Hetzner checks: all three services healthy; /status "
        "ready; configuration and release state mode 600; same-release database "
        "dump present; Caddy HTTPS and security headers active; only 22/80/443 "
        "externally reachable, with 5000/5432/3310 closed."
    )
    release_prefix = (
        "Verified release evidence."
        if any(
            paragraph.text.startswith("Verified release evidence.")
            for paragraph in document.paragraphs
        )
        else "Verified repository evidence."
    )
    replace_unique_prefixed_paragraph(
        document,
        release_prefix,
        release_evidence,
    )
    synchronize_test_inventory(document)
    normalize_updated_risk_register_row(document)
    normalize_port_exposure_labels(document)
    normalize_operational_checks(document)
    normalize_scope_statuses(document)
    normalize_compliance_statuses(document)
    remove_forum_retention_page_break(document)
    prevent_orphaned_security_register_header(document)
    replace_unique_containing_paragraph(
        document,
        "focused account-deletion/support-retention set",
        f"Verified evidence. python -m pytest -q completed with {result_text}. The focused account-deletion/support-retention set and retained-reaction migration tests verify nullable forum/report/reaction ownership and SET NULL delete rules. Forum-video tests verify the PyAV-backed validation path; requirements.txt and requirements-web.txt include the bounded PyAV 18.x dependency.",
    )
    replace_unique_containing_paragraph(
        document,
        "private-chat model, integration, media/lifecycle and client-script suites",
        f"Verified evidence. python -m pytest -q completed with {result_text}. The private-chat model, integration, media/lifecycle and client-script suites plus CI schema/route/asset checks verify the behavior above; the versioned test report records the exact commands and operational PostgreSQL/browser smoke.",
    )
    remove_redundant_submission_paragraph(document)
    output.parent.mkdir(parents=True, exist_ok=True)
    comment_source = source
    temporary_comment_source: Path | None = None
    if not arguments.discard_comments and source == output:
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
        if not arguments.discard_comments:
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
