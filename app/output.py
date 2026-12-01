import asyncio
import difflib
import hashlib
import logging
from datetime import datetime
from io import BytesIO
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from app.config import Config
from app.pool import get_pool
from app.memory import _model

logger = logging.getLogger(__name__)


def generate_pdf(title: str, content: str) -> bytes:
    buffer = BytesIO()
    c = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(50, height - 50, title[:80])
    c.setFont("Helvetica", 10)
    y = height - 80
    for line in content.split("\n"):
        for chunk in [line[i:i + 95] for i in range(0, max(len(line), 1), 95)]:
            if y < 60:
                c.showPage()
                y = height - 50
            c.drawString(50, y, chunk)
            y -= 14
    c.save()
    buffer.seek(0)
    return buffer.read()


def generate_json_report(topic: str, report: str, report_id: str, created_at: datetime) -> dict:
    return {
        "report_id": report_id,
        "topic": topic,
        "report": report,
        "created_at": created_at.isoformat(),
        "word_count": len(report.split()),
        "checksum": hashlib.md5(report.encode()).hexdigest(),
    }


async def _latest_two_reports(config: Config, topic: str) -> list | None:
    """The two newest reports whose topic means roughly the same thing (newest first)."""
    embedding = await asyncio.to_thread(lambda: _model.encode(topic).tolist())
    pool = get_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, report, created_at FROM reports
            WHERE 1 - (embedding <=> $1::vector) > $2
            ORDER BY created_at DESC LIMIT 2
            """,
            str(embedding), config.ltm_diff_threshold,
        )
    return rows if len(rows) == 2 else None


async def get_report_diff(config: Config, topic: str) -> str | None:
    rows = await _latest_two_reports(config, topic)
    if not rows:
        return None
    old_lines = rows[1]["report"].splitlines(keepends=True)
    new_lines = rows[0]["report"].splitlines(keepends=True)
    diff_lines = list(difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"previous ({rows[1]['created_at'].date()})",
        tofile=f"latest ({rows[0]['created_at'].date()})",
        lineterm="",
    ))
    if not diff_lines:
        return "No significant changes since last report."
    return "\n".join(diff_lines[:config.ltm_diff_limit * 10])


_CHANGES_PROMPT = """Two research reports on the same topic were written at different times.
Compare the FACTS they state, not the wording. Rephrased sentences that say the same thing are NOT changes.

Reply in Markdown with these sections, leaving out any that are empty:
### New
- facts in the latest report that the previous one did not mention
### Changed
- facts whose values or claims differ (state old -> new)
### No longer mentioned
- facts from the previous report that the latest one drops

If the facts are essentially the same, reply with exactly: No factual changes.

Topic: {topic}

PREVIOUS REPORT ({old_date}):
{old}

LATEST REPORT ({new_date}):
{new}
"""


async def summarize_report_changes(config: Config, redis, topic: str) -> dict | None:
    """
    LLM summary of what actually changed between the two newest reports on a topic.
    A raw line diff is noisy because the writer rewords everything on each run;
    this asks the model for factual differences only.

    Costs one LLM call per report pair; the answer is cached in Redis keyed by the
    two report IDs, so repeat views are free.
    """
    from app.eval import _judge  # shares TensorZero + retry logic

    rows = await _latest_two_reports(config, topic)
    if not rows:
        return None
    new, old = rows[0], rows[1]
    cache_key = f"changes:{old['id']}:{new['id']}"

    cached = await redis.get(cache_key)
    if cached:
        summary = cached
        logger.info(f"Change summary for '{topic}': served from cache")
    else:
        logger.info(f"Change summary for '{topic}': generated (1 LLM call)")
        limit = config.agent_report_truncate
        summary = await _judge(config, _CHANGES_PROMPT.format(
            topic=topic,
            old_date=old["created_at"].date(), old=old["report"][:limit],
            new_date=new["created_at"].date(), new=new["report"][:limit],
        ))
        await redis.setex(cache_key, config.result_ttl * 24, summary)  # 1 day by default

    return {
        "previous_date": str(old["created_at"].date()),
        "latest_date": str(new["created_at"].date()),
        "summary": summary,
    }