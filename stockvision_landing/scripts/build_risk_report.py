"""Build the course-ready StockVision backend risk-management report."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "StockVision_Risk_Management.docx"

NAVY = "17324D"
TEAL = "008C95"
PALE_TEAL = "E6F3F3"
PALE_BLUE = "EDF3F8"
PALE_GOLD = "FFF4D6"
PALE_RED = "FCE8E6"
MID_GRAY = "617181"
LIGHT_GRAY = "E5EAF0"
DARK = "1F2933"
WHITE = "FFFFFF"
GREEN = "2E7D5B"
AMBER = "A15C00"
RED = "B42318"


RISKS = [
    {
        "id": "R01", "category": "Availability", "scenario": "The single PostgreSQL instance or its host/volume becomes unavailable; all stateful features stop.",
        "initial": (4, 5), "controls": "Health-gated startup; named volume; transactional writes; web readiness fails closed.",
        "detect": "Database health, connection failures, disk/capacity alarms.", "recover": "Restart/replace container; restore a verified backup; reconcile outbox after recovery.",
        "residual": (3, 5), "owner": "DevOps", "evidence": "health, seed/service, CI persistence tests",
    },
    {
        "id": "R02", "category": "Availability", "scenario": "Web or prediction-worker process crashes, hangs, or starts before a dependency is ready.",
        "initial": (3, 4), "controls": "Separate roles/images; health checks; dependency readiness; durable DB state; restart-safe worker state.",
        "detect": "Liveness/readiness, container state, snapshot age.", "recover": "Restart only the failed role; retain database and prediction volumes; verify status before reopening traffic.",
        "residual": (2, 3), "owner": "Backend / DevOps", "evidence": "smoke, health, container architecture tests",
    },
    {
        "id": "R03", "category": "Availability", "scenario": "SMTP or Web Push provider is slow, rejects credentials, expires an endpoint, or has an outage.",
        "initial": (4, 3), "controls": "Durable delivery outbox; bounded retries/backoff; per-attempt state; expired endpoint revocation; email fallback where defined.",
        "detect": "Failed/retrying delivery count, age of oldest pending row, provider error category.", "recover": "Correct configuration/provider issue; dispatcher retries eligible rows; re-subscribe expired devices.",
        "residual": (3, 2), "owner": "Backend / DevOps", "evidence": "dispatcher, account-email, live SMTP smoke",
    },
    {
        "id": "R04", "category": "Availability", "scenario": "Market-data source, exchange calendar, model artifacts, or live refresh becomes unavailable or stale.",
        "initial": (4, 3), "controls": "Provider timeouts; date-only daily bars; seven-day source-age and 15-minute model-age labels; latest-row volume requirement; cached real homepage snapshot with explicit stale/unavailable state; worker-only inference; readiness exposes prediction state; atomic prediction publication; no mock numeric fallback.",
        "detect": "Snapshot age, refresh failure count, provider latency, model-load startup check.", "recover": "Serve labeled last-known data; restart worker; repair provider/model configuration; do not fabricate scores.",
        "residual": (3, 2), "owner": "ML / Backend", "evidence": "live-prediction unit/integration and image model-load checks",
    },
    {
        "id": "R05", "category": "Availability", "scenario": "Notification delivery backlog grows after a dispatcher crash or sustained provider failure.",
        "initial": (3, 4), "controls": "Database outbox; atomic claims; stale-claim recovery; retry schedule; event/delivery idempotency.",
        "detect": "Queue depth, retry count, oldest-pending and processing age.", "recover": "Restart dispatcher; release stale claims; temporarily scale consumers; investigate permanent failures.",
        "residual": (2, 3), "owner": "Backend / DevOps", "evidence": "notification dispatcher tests",
    },
    {
        "id": "R06", "category": "Scalability", "scenario": "Many simultaneous users exhaust web workers, database connections, or external-provider quotas.",
        "initial": (3, 4), "controls": "Stateless web boundary; DB-backed state; separate asynchronous prediction role; indexed ownership/event data; request limits.",
        "detect": "Latency percentiles, active requests, pool usage, CPU/memory, provider quota.", "recover": "Scale web replicas and pool conservatively; shed/rate-limit load; keep one logical publication stream.",
        "residual": (3, 3), "owner": "DevOps", "evidence": "baseline load and multiprocess startup tests",
    },
    {
        "id": "R07", "category": "Rate limiting & proxy", "scenario": "Process-local counters diverge after horizontal scaling, or an incorrect trusted-proxy-hop setting lets clients spoof identity or collapses many visitors onto one IP.",
        "initial": (4, 4), "controls": "Independent user and IP limits for authenticated mutations; HMAC-pseudonymized submitted-identity and IP keys for registration; TRUSTED_PROXY_HOPS defaults to zero and is validated from 0 to 10.",
        "detect": "Rate-limit hits versus request/send volume by identity and IP; forwarded/client-IP distribution; unexpected concentration or churn.", "recover": "Set the exact verified proxy-hop count; remove untrusted forwarding; block abusive sources; move limiter state to a shared store before adding replicas.",
        "residual": (3, 4), "owner": "DevOps / Security", "evidence": "authentication, web-security and forum user/IP limit tests",
    },
    {
        "id": "R08", "category": "Scalability", "scenario": "Unbounded queries, deep forum threads, or poor indexing increase database latency and contention.",
        "initial": (3, 4), "controls": "Bounded inputs; capped rules/support requests; durable 10-discussions/24h and 10-comments/user/discussion ledgers; targeted queries; short transactions.",
        "detect": "Slow-query log, lock waits, pool saturation, thread-render timing.", "recover": "Add pagination/indexes from measured plans; bound thread depth/page size; cancel pathological queries.",
        "residual": (3, 3), "owner": "Backend / DBA", "evidence": "forum model/integration and DB concurrency tests",
    },
    {
        "id": "R09", "category": "Spam & cost", "scenario": "Automated registration, reset, forum, notification, or report requests create email/push/provider cost and user spam.",
        "initial": (4, 4), "controls": "Turnstile ready/success/expiry/error callbacks and submit gating; server verification before user/email creation; fail-closed checked-in defaults and production dummy-key guard; cooldowns; bounded queue; user/identity plus IP limits; durable forum/support/rule caps; event idempotency.",
        "detect": "Requests and sends per account/IP; throttle rows; duplicate/idempotency conflict rate; proxy/client-IP distribution.", "recover": "Block/throttle source; configure an exact trusted proxy-hop policy before reverse-proxy deployment; disable affected channel; purge only confirmed malicious pending work; preserve audit evidence.",
        "residual": (2, 4), "owner": "Security / Backend", "evidence": "recovery, security, notification and forum tests",
    },
    {
        "id": "R10", "category": "Media parser safety", "scenario": "A malformed or adversarial image/video exploits a native parser or exhausts CPU, memory, descriptors, packets, or decoded frames.",
        "initial": (4, 5), "controls": "One image XOR one MP4; 1 MiB and 30-second video caps; MP4 signature; H.264 yuv420p/yuvj420p with optional AAC only; stream/resolution/rate/channel/packet/frame limits; full decode in a timed single-thread subprocess with minimal environment, file-only protocol allowlist and OS resource bounds.",
        "detect": "400/413/422/503 rates, probe timeout/crash, resource alarms and parser dependency advisories.", "recover": "Reject and remove quarantine files; disable video upload while investigating; patch PyAV/FFmpeg; rebuild the web image; retain the original sample only in a controlled security environment.",
        "residual": (2, 4), "owner": "Backend / Security", "evidence": "forum video service, malformed-media and subprocess-bound tests",
    },
    {
        "id": "R11", "category": "Security", "scenario": "A Flask, SMTP, VAPID, database, or testing credential is committed, logged, reused, or stolen.",
        "initial": (4, 5), "controls": "Ignored local .env; placeholder-only example; no secret/token logging; hashed passwords/tokens; private network boundary.",
        "detect": "Repository secret scan, provider login alerts, configuration audit, unexpected send volume.", "recover": "Revoke and rotate every affected value; invalidate sessions/tokens; remove leaked history; investigate access logs.",
        "residual": (3, 5), "owner": "Security / DevOps", "evidence": "Git ignore/secret scan and account security tests",
    },
    {
        "id": "R12", "category": "Security", "scenario": "Broken authentication/authorization, CSRF, XSS, IDOR, token replay, or session theft changes another user's data.",
        "initial": (3, 5), "controls": "Flask-Login gates; ownership checks; CSRF; output escaping; secure cookies/headers; one-use hashed tokens; POST-only mutations.",
        "detect": "401/403/400 anomalies, CSRF errors, ownership failures, security-test regression.", "recover": "Disable vulnerable route; revoke sessions/tokens; patch and deploy after CI; notify affected users if warranted.",
        "residual": (2, 4), "owner": "Backend / Security", "evidence": "auth, security, forum/notification ownership tests",
    },
    {
        "id": "R13", "category": "Security", "scenario": "A client reaches PostgreSQL, model artifacts, or the prediction worker directly and bypasses the web controls.",
        "initial": (3, 5), "controls": "Only web publishes a loopback port; backend network is internal; database/worker publish no ports; web image excludes inference artifacts.",
        "detect": "Compose/CI architecture policy, host port inventory, network-flow monitoring.", "recover": "Remove exposure; rotate database credentials; inspect database/model access; rebuild known-good images.",
        "residual": (1, 5), "owner": "DevOps / Security", "evidence": "container architecture verifier and CI port checks",
    },
    {
        "id": "R14", "category": "Security", "scenario": "A vulnerable or compromised Python/base-image dependency enters a build.",
        "initial": (3, 5), "controls": "Split minimal images; fixed major image version; PyAV constrained to compatible 18.x; pip dependency checks; CI rebuilds; non-root runtime; parser work isolated from the Flask process.",
        "detect": "PyAV/FFmpeg and base-image advisories, dependency/image scan, SBOM and version review.", "recover": "Pin a patched compatible release; temporarily disable video; rebuild from trusted bases; rotate secrets if compromise is plausible; redeploy only after media and architecture tests.",
        "residual": (3, 4), "owner": "DevOps / Security", "evidence": "dependency manifests, CI pip-check/non-root/model-load and video-probe tests",
    },
    {
        "id": "R15", "category": "Persistence", "scenario": "Volume loss, operator error, corruption, or ransomware destroys accounts, forum content, watchlists, or outbox data.",
        "initial": (4, 5), "controls": "PostgreSQL named volume; transactional mutations; public seed is separate from private runtime data.",
        "detect": "Backup-job and restore-test status, database checks, storage alarms, unexpected row/count changes.", "recover": "Restore to a new instance from an immutable backup; validate schema/rows; repoint services; reconcile post-restore deliveries.",
        "residual": (3, 5), "owner": "DBA / DevOps", "evidence": "CI container-replacement persistence test; restore drill still open",
    },
    {
        "id": "R16", "category": "Persistence", "scenario": "A schema migration or legacy-data conflict causes startup failure, duplicates, or partial loss.",
        "initial": (3, 5), "controls": "Transactional notification migration; deterministic newest-rule retention; schema readiness; public-only seed validation.",
        "detect": "Migration logs, required-table/column checks, duplicate constraint failures, row-count comparison.", "recover": "Restore backup; run migration in staging; correct/replay migration; verify invariants before serving traffic.",
        "residual": (2, 4), "owner": "Backend / DBA", "evidence": "legacy migration, seed and database service tests",
    },
    {
        "id": "R17", "category": "Correctness", "scenario": "A price notification is missed, repeated, triggered without a real crossing, or delivered to the wrong endpoint.",
        "initial": (4, 4), "controls": "Prior observation; edge-based crossing; timestamp ordering; one-shot consumption; stable idempotency; endpoint ownership/rebinding.",
        "detect": "Event/rule/delivery audit rows; duplicate-key conflicts; sampled price/event reconciliation.", "recover": "Stop affected evaluator; correct state/logic; replay only verified missed publications with stable keys; inform impacted users.",
        "residual": (2, 3), "owner": "Backend", "evidence": "notification service, route, dispatcher and lifecycle tests",
    },
    {
        "id": "R18", "category": "Correctness", "scenario": "Stale or repeated model state sends a false/repeated BUY notification, or watchlist scope is ignored.",
        "initial": (4, 4), "controls": "BUY derived from meta score >= strategy cutoff; shared 50% threshold-relative display boundary; per-symbol prior signal state; only non-BUY to BUY transition; watchlist-only recipients; atomic publication callback.",
        "detect": "Snapshot age, signal-state/event correlation, repeated idempotency-key attempts.", "recover": "Pause BUY evaluation when stale; fix model/publication state; suppress invalid pending deliveries; communicate correction.",
        "residual": (3, 3), "owner": "ML / Backend", "evidence": "BUY transition and publication lifecycle tests",
    },
    {
        "id": "R19", "category": "Forum moderation & retention", "scenario": "Abusive content remains available, an unauthorized deletion removes another user's context, or anonymized retained activity exposes former identity or becomes impossible to moderate.",
        "initial": (4, 4), "controls": "Escaping and media/content validation; auth/ownership; administrators may delete any post/comment; deleting a non-leaf comment promotes direct replies to root comments through ON DELETE SET NULL; posts/comments/reports/reactions retained with NULL ownership and exact משתמש שנמחק label; private identity data deleted.",
        "detect": "Forum reports and admin review; 401/403/404/429 trends; abnormal activity; privacy regression checks for former username/email.", "recover": "Administratively remove abusive content; suspend active accounts; preserve necessary incident evidence; correct anonymization/migration; notify affected users when required.",
        "residual": (3, 3), "owner": "Product / Backend / Privacy", "evidence": "admin moderation, account deletion, retained-reaction and migration tests",
    },
    {
        "id": "R20", "category": "Model & data", "scenario": "Market regime/data drift, bad source data, or model/version mismatch makes scores misleading.",
        "initial": (4, 4), "controls": "Versioned bundled artifacts; startup load check; feature/model compatibility checks; research-only disclaimer.",
        "detect": "Prediction distribution and realized-performance monitoring; data quality checks; model/version inventory.", "recover": "Disable affected model/signal; roll back artifact; retrain/revalidate on approved data; publish correction.",
        "residual": (4, 3), "owner": "ML", "evidence": "model-load and feature/prediction tests; drift monitoring open",
    },
    {
        "id": "R21", "category": "Operations", "scenario": "Rapid clicks, browser aborts, retries, wrong types, or abandoned workflows create inconsistent state or duplicate effects.",
        "initial": (4, 3), "controls": "Database transactions; idempotency/unique constraints; POST/CSRF; validation; generic recovery response; atomic removal and throttles.",
        "detect": "Conflict/validation rates, rollback errors, duplicate-key attempts, abandoned pending rows.", "recover": "Retry safe reads; resume durable work; reconcile affected transaction by audit state; avoid blind duplicate resubmission.",
        "residual": (2, 2), "owner": "Backend", "evidence": "concurrency, idempotency, rollback and malformed-request tests",
    },
    {
        "id": "R22", "category": "Deployment", "scenario": "An untested release, absent monitoring, or failed deployment leaves a public environment broken without fast rollback.",
        "initial": (4, 5), "controls": "CI on push/PR; full tests; three-image build/start/persistence checks; health endpoints; documented stop/restart.",
        "detect": "CI status, deployment health/readiness, logs; centralized production alerts are not yet configured.", "recover": "Block release on failed CI; redeploy last known-good images; restore DB only when required; conduct incident review.",
        "residual": (3, 5), "owner": "DevOps / Project lead", "evidence": "GitHub Actions; Azure deploy/rollback/monitoring drills open",
    },
    {
        "id": "R23", "category": "Malware", "scenario": "A syntactically valid forum video contains known or unknown malicious content even though the application never intentionally executes it.",
        "initial": (4, 4), "controls": "Strict MP4/codec/profile validation and full decode; random storage names; referenced-only serving; optional private ClamAV INSTREAM scan; scanner failures fail closed whenever configured or required.",
        "detect": "ClamAV result/readiness, upload rejection patterns, dependency and endpoint security alerts.", "recover": "Disable uploads or require the scanner; quarantine/delete affected files; update signatures; investigate referenced posts and access logs; notify affected users if evidence warrants.",
        "residual": (3, 4), "owner": "Security / DevOps", "evidence": "scanner protocol, fail-closed and media-validation tests; no claim of virus-free content",
    },
    {
        "id": "R24", "category": "Media storage", "scenario": "Forum media or quarantine/orphan files exhaust the upload volume, are lost independently of PostgreSQL, or become inconsistent with post references.",
        "initial": (4, 3), "controls": "Per-video 1 MiB cap; forum creation budgets; dedicated persistent forum-uploads volume; random names and atomic publication; post deletion cleanup; referenced-only serving; startup reconciliation of stale quarantine and unreferenced videos after a grace period.",
        "detect": "Volume capacity/inode alerts, upload failure rate, orphan/reconciliation counts and database-to-file inventory checks.", "recover": "Stop uploads before exhaustion; expand or restore the volume; reconcile against database references; delete only verified stale/unreferenced files; document media backup and retention policy.",
        "residual": (2, 3), "owner": "DevOps / Backend", "evidence": "forum media cleanup, serving-reference and reconciliation tests",
    },
]


def set_cell_fill(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = tc_pr.find(qn("w:shd"))
    if shading is None:
        shading = OxmlElement("w:shd")
        tc_pr.append(shading)
    shading.set(qn("w:fill"), color)


def set_cell_border(cell, **edges) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge_name, settings in edges.items():
        tag = "w:" + edge_name
        edge = borders.find(qn(tag))
        if edge is None:
            edge = OxmlElement(tag)
            borders.append(edge)
        for key, value in settings.items():
            edge.set(qn("w:" + key), str(value))


def set_cell_margins(cell, top=70, start=80, bottom=70, end=80) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn("w:" + margin))
        if node is None:
            node = OxmlElement("w:" + margin)
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def prevent_row_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    tr_pr.append(cant_split)


def set_repeat_section_header(section) -> None:
    """Create the branded header used independently by one report section.

    :param section: ``python-docx`` section receiving the two-cell header band.
    :return: Nothing after applying the title, revision label, colors, and widths.
    """
    header = section.header
    header.is_linked_to_previous = False
    table = header.add_table(rows=1, cols=2, width=Inches(6.9 if section.orientation != WD_ORIENT.LANDSCAPE else 10.2))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    left, right = table.rows[0].cells
    left.width = Inches(4.8)
    right.width = Inches(2.1)
    for cell in (left, right):
        set_cell_fill(cell, NAVY)
        set_cell_margins(cell, top=45, bottom=45, start=90, end=90)
    p = left.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run("STOCKVISION  /  BACKEND RISK MANAGEMENT")
    run.bold = True
    run.font.name = "Aptos"
    run.font.size = Pt(8.5)
    run.font.color.rgb = RGBColor.from_string(WHITE)
    p = right.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run("v1.2  •  25 AUG 2026")
    run.font.name = "Aptos"
    run.font.size = Pt(8.5)
    run.font.color.rgb = RGBColor.from_string("D8E5EE")


def add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("STOCKVISION  •  INTERNAL COURSE REPORT     ")
    run.font.name = "Aptos"
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor.from_string(MID_GRAY)
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instr, separate, end])


def configure_section(section, landscape: bool = False) -> None:
    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width = Inches(11.69)
        section.page_height = Inches(8.27)
        section.left_margin = Inches(0.55)
        section.right_margin = Inches(0.55)
        section.top_margin = Inches(0.62)
        section.bottom_margin = Inches(0.55)
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width = Inches(8.27)
        section.page_height = Inches(11.69)
        section.left_margin = Inches(0.78)
        section.right_margin = Inches(0.78)
        section.top_margin = Inches(0.78)
        section.bottom_margin = Inches(0.68)
    section.header_distance = Inches(0.28)
    section.footer_distance = Inches(0.28)
    set_repeat_section_header(section)
    section.footer.is_linked_to_previous = False
    add_page_number(section.footer.paragraphs[0])


def add_heading(doc: Document, text: str, level: int = 1) -> None:
    paragraph = doc.add_heading(text, level=level)
    paragraph.paragraph_format.keep_with_next = True
    paragraph.paragraph_format.space_before = Pt(10 if level == 1 else 7)
    paragraph.paragraph_format.space_after = Pt(5)


def add_body(doc: Document, text: str, *, bold_lead: str | None = None) -> None:
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(5)
    paragraph.paragraph_format.line_spacing = 1.06
    if bold_lead and text.startswith(bold_lead):
        first, rest = text[: len(bold_lead)], text[len(bold_lead) :]
        run = paragraph.add_run(first)
        run.bold = True
        paragraph.add_run(rest)
    else:
        paragraph.add_run(text)


def add_bullet(doc: Document, text: str) -> None:
    p = doc.add_paragraph(style="List Bullet")
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.left_indent = Inches(0.22)
    p.paragraph_format.first_line_indent = Inches(-0.12)
    p.add_run(text)


def add_callout(doc: Document, title: str, body: str, color: str = PALE_BLUE) -> None:
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = table.cell(0, 0)
    set_cell_fill(cell, color)
    set_cell_margins(cell, top=110, bottom=110, start=150, end=150)
    set_cell_border(cell, start={"val": "single", "sz": 16, "color": TEAL})
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run(title.upper())
    r.bold = True
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor.from_string(NAVY)
    p = cell.add_paragraph(body)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.02
    for run in p.runs:
        run.font.size = Pt(9.5)


def style_table(table, header=True, font_size=8.5) -> None:
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    for row_index, row in enumerate(table.rows):
        prevent_row_split(row)
        for cell in row.cells:
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            set_cell_margins(cell)
            set_cell_border(
                cell,
                top={"val": "single", "sz": 4, "color": LIGHT_GRAY},
                bottom={"val": "single", "sz": 4, "color": LIGHT_GRAY},
                start={"val": "single", "sz": 4, "color": LIGHT_GRAY},
                end={"val": "single", "sz": 4, "color": LIGHT_GRAY},
            )
            for p in cell.paragraphs:
                p.paragraph_format.space_after = Pt(0)
                p.paragraph_format.line_spacing = 1.0
                for run in p.runs:
                    run.font.name = "Aptos"
                    run.font.size = Pt(font_size)
        if header and row_index == 0:
            set_repeat_table_header(row)
            for cell in row.cells:
                set_cell_fill(cell, NAVY)
                for run in cell.paragraphs[0].runs:
                    run.bold = True
                    run.font.color.rgb = RGBColor.from_string(WHITE)
                    run.font.size = Pt(font_size)
        elif row_index % 2 == 0:
            for cell in row.cells:
                set_cell_fill(cell, "F7F9FB")


def rating(score: int) -> tuple[str, str]:
    if score >= 10:
        return "HIGH", RED
    if score >= 5:
        return "MEDIUM", AMBER
    return "LOW", GREEN


def format_score(pair: tuple[int, int]) -> str:
    likelihood, impact = pair
    label, _ = rating(likelihood * impact)
    return f"{likelihood}×{impact}\n{likelihood * impact} {label}"


def create_report() -> Path:
    """Build the complete versioned StockVision backend risk report.

    :return: Absolute path of the generated Word report after it is saved.
    """
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    doc.core_properties.title = "StockVision Backend Risk Management"
    doc.core_properties.subject = "Availability, scalability, media security, moderation, persistence and operational recovery"
    doc.core_properties.author = "StockVision project team"
    doc.core_properties.keywords = "StockVision, backend, risk management, Docker, PostgreSQL, PyAV, ClamAV, moderation, privacy"
    doc.core_properties.comments = "No credentials or private production data are included."

    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Aptos"
    normal.font.size = Pt(9.5)
    normal.font.color.rgb = RGBColor.from_string(DARK)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.06
    for style_name, size, color in (("Title", 31, NAVY), ("Subtitle", 15, TEAL), ("Heading 1", 19, NAVY), ("Heading 2", 13, TEAL), ("Heading 3", 10.5, NAVY)):
        style = styles[style_name]
        style.font.name = "Aptos Display" if style_name != "Normal" else "Aptos"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style.font.bold = style_name.startswith("Heading")

    cover = doc.sections[0]
    cover.page_width = Inches(8.27)
    cover.page_height = Inches(11.69)
    cover.left_margin = Inches(0.8)
    cover.right_margin = Inches(0.8)
    cover.top_margin = Inches(0.55)
    cover.bottom_margin = Inches(0.6)
    cover.different_first_page_header_footer = True

    mast = doc.add_table(rows=1, cols=2)
    mast.alignment = WD_TABLE_ALIGNMENT.CENTER
    mast.autofit = False
    mast.columns[0].width = Inches(4.6)
    mast.columns[1].width = Inches(2.1)
    for cell in mast.rows[0].cells:
        set_cell_fill(cell, NAVY)
        set_cell_margins(cell, top=100, bottom=100, start=130, end=130)
    p = mast.cell(0, 0).paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run("STOCKVISION")
    r.bold = True
    r.font.name = "Aptos Display"
    r.font.size = Pt(15)
    r.font.color.rgb = RGBColor.from_string(WHITE)
    p = mast.cell(0, 1).paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run("COURSE DELIVERABLE\n25 AUGUST 2026")
    r.font.name = "Aptos"
    r.font.size = Pt(8.5)
    r.font.color.rgb = RGBColor.from_string("D9E7EF")

    doc.add_paragraph().paragraph_format.space_after = Pt(70)
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(8)
    r = p.add_run("BACKEND RISK\nMANAGEMENT")
    r.bold = True
    r.font.name = "Aptos Display"
    r.font.size = Pt(31)
    r.font.color.rgb = RGBColor.from_string(NAVY)
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(22)
    r = p.add_run("StockVision • three-service notification and forum platform")
    r.font.name = "Aptos Display"
    r.font.size = Pt(14)
    r.font.color.rgb = RGBColor.from_string(TEAL)

    status = doc.add_table(rows=1, cols=1)
    status.alignment = WD_TABLE_ALIGNMENT.LEFT
    cell = status.cell(0, 0)
    set_cell_fill(cell, PALE_GOLD)
    set_cell_margins(cell, top=90, bottom=90, start=130, end=130)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run("IMPLEMENTED BASELINE  /  PRE-PRODUCTION REVIEW")
    r.bold = True
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor.from_string(AMBER)

    doc.add_paragraph().paragraph_format.space_after = Pt(28)
    add_body(doc, "Scope. Availability and redundancy, scalability and concurrency, spam/cost exposure, security boundaries, persistent-data safety, feature correctness, operational abuse, and recovery.", bold_lead="Scope.")
    add_body(doc, "System baseline. Flask web image with cached real homepage data and constrained forum media handling, separate prediction-worker image, PostgreSQL 17, durable notification outbox, callback-gated and server-verified Turnstile registration, verified-account email, Web Push, support workflow, administrator moderation, and threaded forum with anonymized retained activity.", bold_lead="System baseline.")

    doc.add_paragraph().paragraph_format.space_after = Pt(42)
    cover_table = doc.add_table(rows=4, cols=2)
    cover_table.alignment = WD_TABLE_ALIGNMENT.LEFT
    labels = ["Document owner", "Version / status", "Assessment date", "Classification"]
    values = ["StockVision project team", "1.2 / implementation baseline", "25 August 2026", "Course project • no credentials"]
    for index, (label, value) in enumerate(zip(labels, values)):
        cover_table.cell(index, 0).text = label.upper()
        cover_table.cell(index, 1).text = value
        cover_table.cell(index, 0).width = Inches(1.55)
        cover_table.cell(index, 1).width = Inches(4.7)
        set_cell_fill(cover_table.cell(index, 0), PALE_BLUE)
        for run in cover_table.cell(index, 0).paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor.from_string(NAVY)
            run.font.size = Pt(8)
    style_table(cover_table, header=False, font_size=8.5)

    section = doc.add_section(WD_SECTION.NEW_PAGE)
    configure_section(section)
    add_heading(doc, "1. Executive assessment", 1)
    add_callout(
        doc,
        "Decision",
        "The implemented controls are appropriate for a local/course deployment and materially reduce notification, forum, media and isolation risks. Public production release is not approved until every residual HIGH risk has an owner, date and verified treatment—especially backup/restore, secret rotation, shared rate limiting and proxy validation, native dependency scanning, malware controls, model monitoring, production observability and deployment rollback.",
        PALE_GOLD,
    )
    add_body(doc, "The architecture now separates client-facing HTTP, live prediction work and persistent data into three images. Only the web service publishes a port. Stateful operations use PostgreSQL transactions; notifications use an event/outbox model so provider failure is recoverable rather than coupled to the request that caused an event.")
    add_body(doc, "The most important remaining risks are operational: there is one PostgreSQL instance; rate-limit state is process-scoped; the PyAV/FFmpeg media parser and optional antivirus service require patching and monitoring; database and forum-media backup/restore are not yet exercised; testing credentials must be rotated before exposure; automated Azure deployment is intentionally absent; and model drift is not centrally monitored.")

    initial_high = sum(1 for risk in RISKS if rating(risk["initial"][0] * risk["initial"][1])[0] == "HIGH")
    residual_high = sum(1 for risk in RISKS if rating(risk["residual"][0] * risk["residual"][1])[0] == "HIGH")
    residual_medium = sum(1 for risk in RISKS if rating(risk["residual"][0] * risk["residual"][1])[0] == "MEDIUM")
    residual_low = len(RISKS) - residual_high - residual_medium
    summary = doc.add_table(rows=2, cols=5)
    summary.alignment = WD_TABLE_ALIGNMENT.CENTER
    style_table(summary, header=False, font_size=8)
    headings = ["RISKS ASSESSED", "INITIAL HIGH", "RESIDUAL HIGH", "RESIDUAL MEDIUM", "RESIDUAL LOW"]
    values = [str(len(RISKS)), str(initial_high), str(residual_high), str(residual_medium), str(residual_low)]
    for col, text in enumerate(headings):
        summary.cell(0, col).text = text
        summary.cell(1, col).text = values[col]
        set_cell_fill(summary.cell(0, col), NAVY)
        set_cell_fill(summary.cell(1, col), PALE_BLUE if col not in (1, 2) else PALE_RED)
        for run in summary.cell(0, col).paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor.from_string(WHITE)
            run.font.size = Pt(7.5)
        for run in summary.cell(1, col).paragraphs[0].runs:
            run.bold = True
            run.font.size = Pt(16)
            run.font.color.rgb = RGBColor.from_string(RED if col in (1, 2) else NAVY)
        summary.cell(1, col).paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER

    add_heading(doc, "Immediate production gates", 2)
    for item in (
        "Rotate all testing credentials and verify that no secret is present in reachable Git history, images, logs, or documentation.",
        "Use managed PostgreSQL or documented replication plus encrypted, immutable backups; complete a timed restore drill.",
        "Move rate-limit state to a shared store before adding web replicas, then load-test expected and abusive traffic.",
        "Validate the exact reverse-proxy hop count and forwarded-header boundary in the target environment; retain the secure zero-hop default otherwise.",
        "For public video upload, operate a private monitored ClamAV service in required mode, update signatures, monitor the upload volume and keep PyAV/FFmpeg patched.",
        "Add centralized metrics/alerts for availability, snapshot age, outbox age/failures, security anomalies and resource capacity.",
        "Add a gated Azure deployment/rollback job, trusted TLS, environment approvals, image/dependency scanning and a known-good rollback exercise.",
        "Validate Web Push on supported phone/browser combinations and monitor prediction/data drift before relying on signals.",
    ):
        add_bullet(doc, item)

    add_heading(doc, "2. Document control and method", 1)
    control = doc.add_table(rows=6, cols=2)
    rows = [
        ("Purpose", "Meet the course backend risk-assessment requirement and define actionable production controls."),
        ("In scope", "Web, prediction worker, PostgreSQL, SMTP/Web Push, notifications, forum, CI and operating procedures."),
        ("Out of scope", "Broker execution, financial advice, cloud-provider contract selection and formal penetration-test certification."),
        ("Evidence baseline", "Implementation and automated evidence from the main working tree as of 25 August 2026, plus separately recorded Docker, browser and provider smoke checks."),
        ("Review trigger", "Before public deployment; after material architecture/security change; after an incident; at least each project release."),
        ("Risk owner rule", "The named role accepts the residual risk or supplies a dated treatment and evidence."),
    ]
    for index, (key, value) in enumerate(rows):
        control.cell(index, 0).text = key
        control.cell(index, 1).text = value
        control.cell(index, 0).width = Inches(1.45)
        control.cell(index, 1).width = Inches(5.1)
        set_cell_fill(control.cell(index, 0), PALE_BLUE)
        for run in control.cell(index, 0).paragraphs[0].runs:
            run.bold = True
            run.font.color.rgb = RGBColor.from_string(NAVY)
    style_table(control, header=False, font_size=8.5)

    doc.add_page_break()
    add_heading(doc, "Scoring", 2)
    add_body(doc, "Likelihood and impact are independently scored from 1 (rare/minor) to 5 (almost certain/severe). Score = likelihood × impact. LOW is 1–4, MEDIUM is 5–9, and HIGH is 10–25. Residual scoring assumes the listed implemented controls operate as tested; planned controls do not reduce the score.")
    matrix = doc.add_table(rows=6, cols=6)
    matrix.cell(0, 0).text = "I → / L ↓"
    for col in range(1, 6):
        matrix.cell(0, col).text = str(col)
    for row in range(1, 6):
        matrix.cell(row, 0).text = str(row)
        for col in range(1, 6):
            score = row * col
            label, color = rating(score)
            matrix.cell(row, col).text = f"{score}\n{label[0]}"
            set_cell_fill(matrix.cell(row, col), PALE_RED if color == RED else PALE_GOLD if color == AMBER else "E8F3EC")
            matrix.cell(row, col).paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_table(matrix, header=True, font_size=8)

    add_heading(doc, "3. System boundary and protected assets", 1)
    add_body(doc, "The only client-facing component is the Flask web container. The prediction worker and PostgreSQL are reachable only on an internal Compose backend network; neither publishes a host port. The worker is the only prediction-snapshot writer. Web reads that snapshot, fetches one small allowlisted/cached Yahoo Finance batch for the public homepage, and uses PostgreSQL for account and feature state.")
    boundary = doc.add_table(rows=5, cols=4)
    for col, text in enumerate(("ZONE", "COMPONENTS", "TRUST / DATA", "ENFORCED BOUNDARY")):
        boundary.cell(0, col).text = text
    boundary_rows = [
        ("Untrusted", "Browser / installed PWA", "User input, cookies, push endpoint", "HTTPS, CSRF, authentication, validation, rate limits"),
        ("Edge", "Web image", "Sessions, UI/API, dispatcher", "Only published port; non-root; security headers"),
        ("Internal", "Prediction-worker", "Models, provider data, snapshot writer", "No port; service role; separate image/network"),
        ("Restricted", "PostgreSQL", "Passwords/tokens hashes, users, forum, rules, outbox", "No port; credentials; transactions; persistent volume"),
    ]
    for row, values in enumerate(boundary_rows, 1):
        for col, value in enumerate(values):
            boundary.cell(row, col).text = value
    widths = (0.85, 1.35, 2.05, 2.25)
    for row in boundary.rows:
        for col, width in enumerate(widths):
            row.cells[col].width = Inches(width)
    style_table(boundary, header=True, font_size=8)

    add_heading(doc, "Critical assets", 2)
    for item in (
        "Account identity: password hashes, verification/reset token hashes, session state and email address.",
        "Private user data: watchlists, price rules, push subscriptions, active forum authorship and support reports; after account deletion, shared forum/report/reaction activity is retained with NULL ownership and the exact display label משתמש שנמחק.",
        "Integrity state: managed symbol catalog, last observed prices, BUY transition state, event and delivery idempotency keys.",
        "Availability state: PostgreSQL data, persistent forum-upload volume, prediction snapshot/model artifacts, delivery backlog and configuration.",
        "Secrets: Flask signing key, database password, SMTP app password, VAPID private key and deployment credentials.",
    ):
        add_bullet(doc, item)

    landscape = doc.add_section(WD_SECTION.NEW_PAGE)
    configure_section(landscape, landscape=True)
    add_heading(doc, "4. Detailed risk register", 1)
    add_body(doc, "Scores show likelihood × impact, followed by the numeric score and rating. Evidence names the automated or operational check that supports the implemented control; it is not a substitute for production monitoring.")
    register = doc.add_table(rows=1, cols=8)
    headers = ("ID / CATEGORY", "RISK SCENARIO", "INITIAL", "PREVENT / CONTAIN", "DETECT", "RESPONSE / RECOVERY", "RESIDUAL", "OWNER / EVIDENCE")
    for col, text in enumerate(headers):
        register.cell(0, col).text = text
    widths = (0.74, 1.58, 0.58, 2.18, 1.34, 1.82, 0.62, 1.55)
    for risk in RISKS:
        row = register.add_row()
        values = (
            f"{risk['id']}\n{risk['category']}", risk["scenario"], format_score(risk["initial"]), risk["controls"],
            risk["detect"], risk["recover"], format_score(risk["residual"]), f"{risk['owner']}\n{risk['evidence']}",
        )
        for col, value in enumerate(values):
            row.cells[col].text = value
        _, initial_color = rating(risk["initial"][0] * risk["initial"][1])
        _, residual_color = rating(risk["residual"][0] * risk["residual"][1])
        set_cell_fill(row.cells[2], PALE_RED if initial_color == RED else PALE_GOLD if initial_color == AMBER else "E8F3EC")
        set_cell_fill(row.cells[6], PALE_RED if residual_color == RED else PALE_GOLD if residual_color == AMBER else "E8F3EC")
        for col in (0, 2, 6):
            row.cells[col].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
            for run in row.cells[col].paragraphs[0].runs:
                run.bold = True
    for row in register.rows:
        for col, width in enumerate(widths):
            row.cells[col].width = Inches(width)
    style_table(register, header=True, font_size=6.7)

    portrait = doc.add_section(WD_SECTION.NEW_PAGE)
    configure_section(portrait)
    add_heading(doc, "5. Failure behavior, redundancy and recovery", 1)
    add_callout(doc, "Availability principle", "A dependency failure must become a controlled degraded state with retained durable data and an explicit recovery path. ‘The app crashes’ is not an acceptable response.")
    recovery = doc.add_table(rows=1, cols=5)
    for col, text in enumerate(("FAILURE", "USER-VISIBLE BEHAVIOR", "DATA BEHAVIOR", "RECOVERY", "TARGET / TEST")):
        recovery.cell(0, col).text = text
    recovery_rows = [
        ("Web process", "Connection unavailable until restart; no direct DB/worker access", "Committed PostgreSQL data remains", "Restart/replace web; gate on readiness", "Minutes; health/container smoke"),
        ("Prediction worker", "Pages retain last-known snapshot; new signals pause", "Rules/outbox remain; snapshot volume retained", "Restart worker; inspect model/provider; verify freshness", "No fabricated data; live-prediction tests"),
        ("PostgreSQL", "Readiness 503; stateful actions unavailable", "Volume/backup is authoritative", "Restart or restore to replacement; validate schema", "RPO/RTO must be approved after restore drill"),
        ("SMTP / Push", "Request succeeds only after event is committed; delivery may be delayed", "Outbox records pending/retrying/failed state", "Provider/config fix; retry; re-subscribe endpoint", "No duplicate logical event; dispatcher tests"),
        ("Market provider", "Last real data is labeled stale, or unavailable before first success", "No fabricated homepage number or partial prediction snapshot", "Retry later/change provider config; model remains isolated", "Cache/failure tests; age alert planned"),
        ("Forum media scanner", "When configured or required, readiness fails and new videos are rejected", "Quarantine is not published; existing referenced media remains", "Restore private ClamAV/signatures or disable video until the policy is satisfied", "Fail-closed scanner and media tests"),
        ("Deployment", "Old release remains until checks pass", "DB backup precedes destructive migration", "Redeploy known-good images; restore only if migration changed data", "Automated rollback drill open"),
    ]
    for values in recovery_rows:
        row = recovery.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    for row in recovery.rows:
        for col, width in enumerate((1.0, 1.45, 1.35, 1.55, 1.2)):
            row.cells[col].width = Inches(width)
    style_table(recovery, header=True, font_size=7.2)

    add_heading(doc, "Backup and restore minimum", 2)
    for item in (
        "Define approved RPO/RTO with the project owner; this report does not invent production targets without infrastructure evidence.",
        "Use automated encrypted PostgreSQL backups stored outside the service host/volume, with retention and deletion protection.",
        "Perform a scheduled restore into an isolated replacement database, validate required tables/invariants and measure elapsed time.",
        "Back up before migrations; retain image/version and migration identifiers needed to reconstruct a compatible release.",
        "Define a separate backup, restore, retention and integrity policy for the persistent forum-uploads volume; PostgreSQL rows alone cannot restore attached media.",
        "After restore, reconcile notification-event/delivery states to avoid missing or blindly duplicating external messages.",
    ):
        add_bullet(doc, item)

    add_heading(doc, "6. Scalability, concurrency and abuse", 1)
    add_body(doc, "The three-service split removes model inference from request latency and gives web, worker and database independent resource controls. Web replicas can be added because authoritative state is in PostgreSQL, but scaling is not complete until rate-limit counters are shared and database pool/load behavior is measured.")
    scale = doc.add_table(rows=1, cols=4)
    for col, text in enumerate(("CONTROL PLANE", "CURRENT CONTROL", "SCALE CONDITION", "NEXT EVIDENCE")):
        scale.cell(0, col).text = text
    scale_rows = [
        ("HTTP", "Validation, request-size cap, CSRF, route-specific user/IP limits", "Use shared Redis limiter before replicas", "Peak, soak and abusive-load test"),
        ("Prediction", "Separate worker; atomic publication; one logical snapshot writer", "Coordinate leader/partition if replicas are introduced", "Duplicate publisher/failover exercise"),
        ("Notifications", "Durable outbox, idempotency, claim/retry/backoff", "Scale dispatcher consumers against DB locks/provider quotas", "Backlog drain and provider outage test"),
        ("PostgreSQL", "Transactions, constraints, health gate, persistent volume", "Tune pool/indexes; managed HA for public use", "Slow-query, failover and restore tests"),
        ("Forum", "Length/type validation, image XOR constrained video, referenced-only serving, escaping, auth, user/IP and shared-reaction limits, durable creation caps, admin moderation", "Use shared limiter/object storage or managed volume before large audience", "Large-thread, media-capacity, parser and moderation tests"),
    ]
    for values in scale_rows:
        row = scale.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(scale, header=True, font_size=7.8)

    add_heading(doc, "Abuse scenarios required for acceptance", 2)
    for item in (
        "Concurrent users: exercise reads and writes at expected peak, then above peak, while watching latency, errors, pool use and queue age.",
        "Rapid/random clicks: prove unique constraints, CSRF, idempotency and transactions prevent duplicate or cross-owner effects.",
        "Abort mid-service: terminate web/worker during a committed event and show durable delivery can resume; abort before commit and show no partial state.",
        "Mass request spam: verify shared rate limits, provider quota protection, bounded queues and cost alerts once production infrastructure exists.",
        "Wrong types and huge bodies: return controlled 4xx before persistence/provider calls; images retain type/content/pixel/path checks, while MP4 video is limited to 1 MiB/30 seconds and must pass strict profile checks and a bounded full decode before publication.",
        "Hostile media: exercise corrupt headers, unsupported streams/codecs, decoder timeout/crash, packet/frame bombs, scanner detection/unavailability and stale quarantine/orphan reconciliation without claiming that accepted content is virus-free.",
    ):
        add_bullet(doc, item)

    add_heading(doc, "7. Security and persistent-data controls", 1)
    security = doc.add_table(rows=1, cols=3)
    for col, text in enumerate(("SECURITY OBJECTIVE", "IMPLEMENTED BASELINE", "PRODUCTION TREATMENT")):
        security.cell(0, col).text = text
    security_rows = [
        ("Credential safety", "Passwords and account tokens are hashed; .env ignored; no raw token/SMTP logging", "Rotate all testing values; secret manager; automated history/image scan"),
        ("Client isolation", "Only web port published; DB/worker private; web image has no models", "Cloud firewall/private endpoints; verify from outside network"),
        ("Request integrity", "CSRF, POST-only mutation, authentication and owner checks", "Central auth/security alerts and periodic penetration test"),
        ("Browser safety", "Escaping, secure cookie flags, security headers, safe redirects", "Trusted HTTPS, CSP review, mobile/browser acceptance"),
        ("Persistent integrity", "PostgreSQL transactions, constraints, schema readiness, public-only seed import", "Managed HA, backup/restore, migration staging and audit retention"),
        ("Media isolation", "Quarantine, strict MP4 profile, bounded full-decode subprocess, minimal environment, file-only protocol, resource limits and referenced-only serving", "Private required antivirus, parser patch SLA and stronger OS/container sandbox if exposure grows"),
        ("Dependency trust", "Split/non-root images, constrained PyAV 18.x and pip checks", "Lock hashes/SBOM, PyAV/FFmpeg and image scanning, signed provenance"),
    ]
    for values in security_rows:
        row = security.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(security, header=True, font_size=8)

    add_callout(doc, "Credential handling", "No email address, password, app password, Flask secret, database password, VAPID private key, token or private endpoint is recorded in this document. Testing credentials must be replaced before public exposure.", PALE_RED)

    add_heading(doc, "8. Notification and forum correctness", 1)
    correctness = doc.add_table(rows=1, cols=4)
    for col, text in enumerate(("INVARIANT", "MECHANISM", "FAILURE RESPONSE", "AUTOMATED EVIDENCE")):
        correctness.cell(0, col).text = text
    correctness_rows = [
        ("One price rule per user/stock/direction; max 10", "DB unique constraint plus service ordering/cap", "409/validation; retain existing rule", "notification service/routes/migration"),
        ("Real price edge only", "Previous observation and ordered publication timestamp", "Ignore repeated/out-of-order level", "crossing lifecycle tests"),
        ("BUY only on watched non-BUY→BUY", "Watchlist join and prior signal state", "No event on repeat or non-owner", "BUY transition tests"),
        ("One external logical event", "Event and delivery idempotency keys", "Retry same row, not new message", "dispatcher/generic-event tests"),
        ("Removed stock cleans affected state", "Single transaction; per-owner event then delete", "Rollback complete removal on queue failure", "symbol deactivation lifecycle"),
        ("Correct forum recipient", "Direct post versus immediate parent author; self suppression", "No notification for unrelated nested reply", "forum integration tests"),
        ("Forum creation budgets", "Durable per-user discussion/comment ledgers plus owner-row locking", "429 with no post/comment/event; deletion cannot reset count", "forum quota, deletion and isolation tests"),
        ("Forum media publication", "Image XOR MP4; quarantine; strict H.264/AAC profile; bounded full decode; atomic final rename; DB-referenced serving", "Reject and clean partial/invalid/unreferenced files", "forum video service, route and reconciliation tests"),
        ("Administrator moderation", "Admin may delete every post/comment; ON DELETE SET NULL promotes direct replies of a deleted non-leaf comment to discussion roots", "Preserve unrelated discussion context and retained reactions", "admin authorization and deletion graph tests"),
        ("Deleted-account activity", "Hard-delete identity/private state and quota ledgers; retain posts/comments/reports/likes/dislikes with NULL ownership and משתמש שנמחק", "No former email/username and no owner notification", "account deletion, migration and retained-reaction tests"),
        ("Support resolution", "Five-open cap; atomic fixed timestamp/note/owner event; Israel-time presentation", "400/409/413/503 without partial closure", "support resolution, migration and timezone tests"),
        ("Correct Web Push endpoint", "Authenticated subscription ownership/rebinding; VAPID validation", "Reject unsafe endpoint; revoke expired endpoint", "routes/service/dispatcher tests"),
    ]
    for values in correctness_rows:
        row = correctness.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(correctness, header=True, font_size=7.7)

    add_heading(doc, "9. Verification evidence", 1)
    add_body(doc, "Evidence was refreshed on 25 August 2026 from the main working tree. Automated test totals and exact commands are recorded in docs/TEST_REPORT.md; this risk document deliberately avoids a hard-coded suite total so it remains accurate as the suite grows.")
    verification = doc.add_table(rows=1, cols=4)
    for col, text in enumerate(("EVIDENCE", "SCOPE", "RESULT", "LIMITATION / FOLLOW-UP")):
        verification.cell(0, col).text = text
    verification_rows = [
        ("Full pytest suite", "Unit, integration, system/E2E, concurrency/load, security and architecture", "Run result and exact total are maintained in the versioned test report", "See docs/TEST_REPORT.md for the current command, count, skips and warnings"),
        ("Three-image Docker smoke", "PostgreSQL, web and prediction worker health; internal network; only web port", "All three services healthy in isolated Compose project", "Repeat in deployment environment with production resources"),
        ("Prediction image", "CPU inference dependency and bundled two-pair model", "Dependency check and model load succeed", "Performance/drift acceptance remains environment-specific"),
        ("Account email", "Registration verification and forgot-password reset", "Both messages arrived at configured testing mailbox", "Provider deliverability/quota/failover not load-tested"),
        ("Human verification", "Turnstile callbacks, submit gating, server verification, fail-closed defaults and dummy-key production guard", "Automated paths plus a localhost browser callback and official dummy Siteverify request passed", "Use real hostname-bound keys with test mode disabled in production"),
        ("Forum video security", "1 MiB/30-second H.264 MP4 with optional AAC, bounded full decode, quarantine, referenced serving and optional fail-closed private ClamAV", "Focused validation, cleanup, scanner and route tests are maintained", "Signature scanning cannot prove virus-free content; public deployment needs operational scanner/storage evidence"),
        ("Homepage market data", "Coalesced allowlisted batch, date-only bars, source/model age, latest volume, cache, indicators and provider failure", "Only real/current-or-labeled-stale values or explicit unavailable state", "Provider SLA and shared cache remain production choices"),
        ("VAPID configuration", "Public/private key compatibility in container", "Key pair validates; manifest/service worker routes respond", "Real phone matrix over trusted HTTPS remains open"),
        ("PostgreSQL persistence", "Data survives database-container replacement", "CI scenario defined; isolated stack uses named volume", "Complete scheduled backup-restore drill before production"),
    ]
    for values in verification_rows:
        row = verification.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(verification, header=True, font_size=7.7)

    add_heading(doc, "10. Treatment plan and acceptance", 1)
    treatment = doc.add_table(rows=1, cols=6)
    for col, text in enumerate(("PRIORITY", "RISKS", "ACTION", "OWNER", "ACCEPTANCE EVIDENCE", "GATE")):
        treatment.cell(0, col).text = text
    treatment_rows = [
        ("P0", "R11", "Rotate test credentials; scan Git history/images/logs; move deployment secrets to managed storage.", "Security / DevOps", "Zero valid leaked values; rotation record; scan passes", "Before any public exposure"),
        ("P0", "R01, R15, R16", "Managed/replicated PostgreSQL, encrypted off-host backups and timed restore/migration drill.", "DBA / DevOps", "Approved RPO/RTO; successful restore and rollback", "Before production data"),
        ("P0", "R07, R09", "Shared limiter, exact trusted-proxy-hop policy and cost/abuse alerts; run expected/peak/spam load profiles.", "DevOps / Security", "Correct client identity, cross-replica limits and acceptable SLO/cost", "Before horizontal scale"),
        ("P0", "R22", "Central metrics/log alerts and gated Azure deploy/rollback workflow over trusted TLS.", "DevOps", "Alert delivery and known-good rollback drill", "Before public release"),
        ("P0", "R10, R14, R23", "Patch and scan PyAV/FFmpeg; require a private monitored ClamAV service for public video; exercise parser/scanner failures and a video-disable response.", "Security / DevOps / Backend", "No unaccepted critical finding; current signatures; fail-closed and disable drill", "Before public video upload"),
        ("P1", "R14", "Lock dependencies; produce an SBOM and run CVE/base-image scans under a documented update policy.", "Security / DevOps", "No unaccepted critical finding", "Before release candidate"),
        ("P1", "R03, R05, R17, R18", "Backlog/snapshot alerts and phone push/provider outage acceptance.", "Backend / DevOps", "Mobile matrix; retry/backlog and stale-state drills", "Before relying on notifications"),
        ("P1", "R20", "Data-quality, drift and realized-performance monitoring with disable/rollback rule.", "ML", "Approved thresholds and rollback exercise", "Before claims beyond research use"),
        ("P1", "R15, R24", "Monitor forum-upload capacity; define retention; back up and restore database plus media volume; reconcile file references.", "DBA / DevOps / Backend", "Timed DB/media restore and clean reconciliation", "Before production data/media"),
        ("P2", "R06, R08, R19, R21", "Run soak/large-thread tests; approve the administrator moderation and anonymized-retention/privacy workflow; tune pagination/indexes and publish runbooks.", "Backend / Product / Privacy", "Measured capacity, privacy review and abuse recovery evidence", "Before broad audience"),
    ]
    for values in treatment_rows:
        row = treatment.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(treatment, header=True, font_size=7.1)

    add_heading(doc, "Risk acceptance statement", 2)
    add_body(doc, "For local demonstration and course evaluation, the project team may accept the documented residual risks with the current controls and test evidence. For a public or production deployment, the project owner must record a decision for every residual HIGH risk: treat with evidence, transfer, avoid, or explicitly accept with rationale and expiry. Silence is not acceptance.")

    add_heading(doc, "11. Incident response checklist", 1)
    incident_steps = [
        ("1 — Triage", "Confirm scope and severity; preserve timestamps, request IDs, container/image versions and sanitized logs. Do not paste secrets into tickets or chat."),
        ("2 — Contain", "Disable the affected route/channel/provider, block abuse, isolate compromised credentials or revert traffic to a known-good release."),
        ("3 — Preserve data", "Snapshot/backup before repair when safe; avoid deleting outbox/audit rows until impact and duplication risk are understood."),
        ("4 — Recover", "Rotate secrets, patch, restore/restart or roll back; gate traffic on health/readiness and feature-specific smoke tests."),
        ("5 — Reconcile", "Compare users/rules/events/deliveries/signal state and external sends; notify affected users when appropriate."),
        ("6 — Learn", "Document cause, impact, timeline, evidence, control failure, owner and due date; add a regression/drill and update this register."),
    ]
    for title, body in incident_steps:
        add_callout(doc, title, body, PALE_BLUE)
        doc.add_paragraph().paragraph_format.space_after = Pt(1)

    add_heading(doc, "Appendix A — Control-to-evidence index", 1)
    appendix = doc.add_table(rows=1, cols=3)
    for col, text in enumerate(("CONTROL FAMILY", "IMPLEMENTATION / TEST EVIDENCE", "OPERATIONAL EVIDENCE STILL NEEDED")):
        appendix.cell(0, col).text = text
    appendix_rows = [
        ("Authentication / secrets", "Auth, recovery, admin identity, account-email security, .env ignore/secret scan", "Secret manager, rotation, history/image scan record"),
        ("Notification integrity", "Service/routes/dispatcher/lifecycle tests; DB constraints; outbox", "Provider outage/backlog drill and mobile push matrix"),
        ("Forum safety", "Models/integration: auth, image/video validation, bounded probe, optional scanner, referenced serving, admin moderation, anonymized reactions, nesting and user/IP limits", "Required production scanner, media capacity, privacy review and large-thread/soak exercise"),
        ("Availability", "Health/smoke, Docker health, last-known snapshot, persistent DB volume", "HA/failover, alert routing and backup restore"),
        ("Scalability / abuse", "Baseline load, multiprocess startup, throttles, request-size cap", "Shared limiter and production-capacity test"),
        ("Container isolation", "Compose policy verifier, architecture tests, non-root checks", "Cloud network/firewall external validation"),
        ("Data persistence", "Seed/privacy, retained anonymous activity, reaction migration, transaction rollback, media reconciliation and container replacement", "Encrypted off-host database/media backup and timed restore"),
        ("CI / deployment", "Full tests and three-image build/start/persistence workflow", "Gated Azure deploy, TLS, rollback and monitoring drill"),
        ("Model risk", "Artifact/model-load and prediction feature/service tests", "Data quality, drift and realized-performance monitoring"),
    ]
    for values in appendix_rows:
        row = appendix.add_row()
        for col, value in enumerate(values):
            row.cells[col].text = value
    style_table(appendix, header=True, font_size=7.8)

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.keep_together = True
    r = p.add_run("REVISION 1.2  •  25 AUG 2026  •  IMPLEMENTED BASELINE\n")
    r.bold = True
    r.font.color.rgb = RGBColor.from_string(TEAL)
    r = p.add_run("Review this register whenever the architecture, providers, deployment environment, model artifacts or user-data scope changes.")
    r.font.size = Pt(8.5)

    doc.save(OUTPUT)
    return OUTPUT


if __name__ == "__main__":
    print(create_report())
