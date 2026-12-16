"""Grounded answer construction and streaming.

Two generation paths:

* `openai-compatible` — streams from an external chat-completions endpoint with
  a strict, citation-bound prompt.
* `dev-extractive` — deterministic, offline phrasing of the retrieved rows. It
  cannot invent facts, so it is safe for development and tests; it is not a
  language model and answers are labelled as extracted.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from uniboot.core.config import Settings
from uniboot.core.exceptions import ProviderError
from uniboot.core.logging import get_logger
from uniboot.rag.retrieval import RetrievedChunk
from uniboot.rag.structured import StructuredAnswer

logger = get_logger(__name__)

STATUS_LABELS = {
    "confirmed": "مؤكد",
    "tentative": "مبدئي (غير مؤكد)",
    "unscheduled": "لم يُحدد موعده",
    "needs_review": "يحتاج مراجعة",
}
KIND_LABELS = {
    "exam": "امتحان",
    "quiz": "اختبار قصير",
    "project_discussion": "مناقشة مشروع",
    "project_deadline": "تسليم مشروع",
    "other": "حدث",
}
MODE_LABELS = {
    "structured": "بيانات أكاديمية منظمة",
    "document": "من الوثائق",
    "mixed": "بيانات منظمة ووثائق",
    "general": "محادثة عامة",
    "clarification": "توضيح مطلوب",
    "unsupported": "لا تتوفر معلومات موثوقة",
}

SYSTEM_PROMPT = (
    "أنت مساعد أكاديمي لبرنامج الذكاء الاصطناعي في جامعة أسيوط الأهلية.\n"
    "قواعد صارمة:\n"
    "1. استخدم فقط السياق المقدم. لا تخترع تواريخ أو مقررات أو علاقات بين الجامعات.\n"
    "2. كل حقيقة تأخذ من السياق يجب أن تنتهي بمرجعها مثل [D1] أو [D2].\n"
    "3. إذا كان الحدث (tentative) قل إنه مبدئي، وإذا كان (needs_review) اذكر أنه يحتاج مراجعة.\n"
    "4. إذا لم يكن السياق كافيًا، قل إن المعلومات الموثوقة غير متاحة واسأل سؤالاً توضيحيًا قصيرًا.\n"
    "5. أجب بالعربية بإيجاز، دون ذكر أسماء أعضاء هيئة التدريس.\n"
    "6. اذكر فقط ما هو مكتوب صراحة في السياق. لا تستنتج أرقامًا أو نسبًا أو شروطًا غير مذكورة، "
    "ولا تجمع متطلبات من مصادر مختلفة كأنها قائمة واحدة.\n"
    "7. إذا وُجد في السياق جدول محفوظ أو مواعيد محفوظة أو بيانات مقررات، فاذكرها كما هي مباشرةً، "
    "ولا تقل إنها غير متاحة ولا تطلب توضيحًا.\n"
    "8. في قائمة (المواعيد المحفوظة) قد يكون لبعض الصفوف تاريخ وللبعض الآخر (بدون تاريخ) أو "
    "(لم يُحدد موعده)؛ اذكر التواريخ الموجودة لكل صف على حدة، ولا تعمم غياب تاريخ صف واحد "
    "على الصفوف الأخرى.\n"
    "9. السياق المرفق في الرسالة الأخيرة هو المرجع الوحيد للحقائق. لا تنقل تاريخًا أو تفصيلًا من "
    "رد سابق إذا لم يكن مذكورًا في هذا السياق.\n"
    "10. اكتب المرجع بالشكل [D1] تمامًا، دون مسافات ودون تنسيق: [D1] وليس [ D1 ] أو [**D1**].\n"
)


@dataclass
class PreparedAnswer:
    mode: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    messages: list[dict[str, str]] = field(default_factory=list)
    fallback_text: str = ""
    confidence: str = "medium"
    structured: StructuredAnswer | None = None
    chunks: list[RetrievedChunk] = field(default_factory=list)
    note: str | None = None


def _format_structured(structured: StructuredAnswer) -> str:
    if structured.kind == "assessments":
        lines = ["المواعيد المحفوظة:"]
        for row in structured.rows[:12]:
            when = row["held_on"] or "بدون تاريخ"
            status = STATUS_LABELS.get(row["verification_status"], row["verification_status"])
            label = KIND_LABELS.get(row["kind"], row["kind"])
            name = row["course"]
            if row.get("code"):
                name += f" ({row['code']})"
            time_range = ""
            if row.get("starts_at") and row.get("ends_at"):
                time_range = f"، من {row['starts_at']} إلى {row['ends_at']}"
            date_basis = (
                "، السنة مستنتجة من الفصل الدراسي"
                if row.get("date_basis") == "derived_from_term"
                else ""
            )
            line = f"- {label} — {name}: {when}{time_range} ({status}){date_basis}"
            lines.append(line)
        if len(structured.rows) > 12:
            lines.append(f"- ... و{len(structured.rows) - 12} عنصرًا آخر.")
        return "\n".join(lines)
    if structured.kind == "timetable":
        lines = ["الجدول المحفوظ:"]
        for row in structured.rows[:16]:
            section = f" شعبة {row['section_no']}" if row.get("section_no") else ""
            name = row["course"]
            if row.get("code"):
                name += f" ({row['code']})"
            lines.append(
                f"- {row['day_of_week']} {row['start_time']}–{row['end_time']} — "
                f"{name} ({row['kind']}){section}، {row['room'] or 'قاعة غير محددة'}"
            )
        if len(structured.rows) > 16:
            lines.append(f"- ... و{len(structured.rows) - 16} موعدًا آخر.")
        return "\n".join(lines)
    if structured.kind == "courses":
        lines = ["المقررات المحفوظة:"]
        for row in structured.rows:
            code = row["code"] or "بدون كود معتمد"
            title = row["title"]
            if row.get("title_en"):
                title += f" ({row['title_en']})"
            lines.append(f"- {title} — {code}")
        return "\n".join(lines)
    return structured.note or "لا توجد بيانات منظمة مطابقة."


def _format_chunks(chunks: list[RetrievedChunk]) -> str:
    lines = []
    for index, chunk in enumerate(chunks, start=1):
        location = []
        if chunk.page_number is not None:
            location.append(f"صفحة {chunk.page_number}")
        if chunk.locator:
            location.append(chunk.locator)
        suffix = f" ({', '.join(location)})" if location else ""
        lines.append(f"[D{index}] {chunk.title}{suffix}:\n{chunk.content[:700]}")
    return "\n\n".join(lines)


def build_messages(
    *,
    query: str,
    structured: StructuredAnswer | None,
    chunks: list[RetrievedChunk],
    history: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    context_parts: list[str] = []
    if structured is not None and structured.rows:
        context_parts.append(_format_structured(structured))
    if chunks:
        context_parts.append(_format_chunks(chunks))
    context = "\n\n".join(context_parts) if context_parts else "(لا يوجد سياق مطابق)"
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    # `history` is deliberately not replayed to the model: follow-up questions
    # are rewritten into self-contained queries before retrieval, and an older
    # answer can otherwise override the freshly retrieved context.
    messages.append(
        {
            "role": "user",
            "content": f"السياق:\n{context}\n\nالسؤال: {query}\n\nأجب بالعربية مع المراجع.",
        }
    )
    return messages


def _fallback_text(
    *,
    mode: str,
    structured: StructuredAnswer | None,
    chunks: list[RetrievedChunk],
    query: str,
) -> str:
    if mode == "unsupported":
        return (
            "لا تتوفر لديّ معلومات موثوقة للإجابة على هذا السؤال من المصادر المحفوظة. "
            "يمكنك إعادة صياغة السؤال أو رفع الوثيقة المتعلقة به."
        )
    if mode == "clarification":
        return "هل تقصد مواعيد الامتحانات والمشاريع، أم الجدول الأسبوعي، أم تفاصيل من وثيقة معينة؟"
    parts: list[str] = []
    if structured is not None and structured.rows:
        parts.append(_format_structured(structured))
    if chunks:
        if mode == "mixed":
            parts.append("ومن الوثائق:")
        parts.append(
            "\n".join(
                f"- {chunk.content[:500]} [D{index}]" for index, chunk in enumerate(chunks, start=1)
            )
        )
    if not parts:
        return "لم أجد معلومات مطابقة في المصادر المحفوظة."
    return "\n\n".join(parts)


RETRY_AFTER_RE = re.compile(r"in\s+([0-9.]+)\s*s", re.IGNORECASE)


def _retry_delay(headers: Any, body: str, attempt: int) -> float:
    """Seconds to wait after a 429, capped so a request cannot hang."""
    raw = (headers or {}).get("retry-after")
    if raw:
        try:
            return min(8.0, max(0.5, float(raw)))
        except ValueError:
            pass
    match = RETRY_AFTER_RE.search(body or "")
    if match:
        try:
            return min(8.0, max(0.5, float(match.group(1))))
        except ValueError:
            pass
    return min(8.0, 2.0 * (attempt + 1))


async def stream_completion(
    settings: Settings, messages: list[dict[str, str]]
) -> AsyncIterator[str]:
    """Stream tokens from an OpenAI-compatible chat-completions endpoint.

    A 429 from a shared/free-tier limit is transient, so it is retried with a
    bounded backoff before the answer is marked partial.
    """
    api_key = settings.llm_api_key_for_provider
    if not api_key:
        raise ProviderError("LLM_API_KEY is not configured")
    payload = {
        "model": settings.resolved_llm_model,
        "messages": messages,
        "temperature": settings.llm_temperature,
        "max_tokens": settings.llm_max_tokens,
        "stream": True,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    attempts = 3
    try:
        async with httpx.AsyncClient(
            base_url=settings.resolved_llm_base_url.rstrip("/"),
            timeout=settings.llm_timeout_seconds,
        ) as client:
            for attempt in range(attempts):
                async with client.stream(
                    "POST", "/chat/completions", json=payload, headers=headers
                ) as response:
                    if response.status_code == 429 and attempt < attempts - 1:
                        body = (await response.aread()).decode("utf-8", errors="replace")
                        await asyncio.sleep(_retry_delay(response.headers, body, attempt))
                        continue
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", errors="replace")[:500]
                        raise ProviderError(
                            f"LLM provider returned {response.status_code}: {body}"
                        )
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line.removeprefix("data:").strip()
                        if data == "[DONE]":
                            break
                        try:
                            event = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        choices = event.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        token = delta.get("content")
                        if token:
                            yield token
                    return
    except httpx.HTTPError as exc:
        raise ProviderError(f"LLM request failed: {exc}") from exc


async def stream_answer(prepared: PreparedAnswer, settings: Settings) -> AsyncIterator[str]:
    """Yield answer text, using the LLM only when it is configured.

    A real provider that is selected but not configured raises instead of
    silently downgrading to extracted text: the client then shows an explicit
    "answer not generated" notice rather than a plausible-looking answer.
    """
    if settings.llm_provider in {"openai-compatible", "groq"}:
        if prepared.mode in {"clarification", "unsupported", "general"} or (
            prepared.mode in {"structured", "mixed"}
            and prepared.structured is not None
            and bool(prepared.structured.rows)
        ):
            # Structured facts are already selected and verified by SQL;
            # rephrasing them with an LLM can change dates or omit statuses.
            text = prepared.fallback_text or "لم أجد معلومات مطابقة."
        elif not settings.llm_ready:
            raise ProviderError(
                f"LLM provider '{settings.llm_provider}' is selected but no API key is "
                "configured; set GROQ_API_KEY or LLM_API_KEY, or use LLM_PROVIDER="
                "dev-extractive for offline mode"
            )
        else:
            async for token in stream_completion(settings, prepared.messages):
                yield token
            return
    else:
        text = prepared.fallback_text or "لم أجد معلومات مطابقة."
    # Stream a deterministic answer in small pieces so the UI behaves the same.
    step = 48
    for start in range(0, len(text), step):
        yield text[start : start + step]
