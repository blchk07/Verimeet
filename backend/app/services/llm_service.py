from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import httpx
import numpy as np

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.i18n import format_timecode
from app.services.embedding_service import LocalHashedTfidfEmbedder, cosine_similarity

logger = logging.getLogger(__name__)

_GEMINI_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_GEMINI_DEFAULT_FALLBACKS = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-flash-lite-latest",
)

_DECISION_CUES = (
    "вирішили",
    "домовилися",
    "домовились",
    "затвердили",
    "узгодили",
    "погодили",
    "обрали",
    "переходимо",
    "decided",
    "agreed",
    "approved",
    "finalized",
    "we will use",
)

_QUESTION_CUES = (
    "відкрите питання",
    "уточнити",
    "незрозуміло",
    "чи потрібно",
    "хто візьме",
    "open question",
    "clarify",
    "tbd",
    "to be confirmed",
)

_TASK_CUES: list[tuple[str, float]] = [
    ("терміново", 0.92),
    ("критично", 0.90),
    ("обов'язково", 0.85),
    ("потрібно", 0.72),
    ("треба", 0.72),
    ("маю", 0.70),
    ("зроблю", 0.75),
    ("перевірю", 0.72),
    ("підготую", 0.75),
    ("виправлю", 0.80),
    ("налаштую", 0.76),
    ("протестую", 0.74),
    ("urgent", 0.92),
    ("critical", 0.90),
    ("action item", 0.85),
    ("need to", 0.72),
    ("will prepare", 0.75),
    ("will fix", 0.80),
    ("will deploy", 0.78),
    ("by friday", 0.80),
    ("todo", 0.75),
]


@dataclass(frozen=True)
class RagContextItem:
    """Retrieved transcript snippet passed as grounded context to the LLM."""

    meeting_id: str
    meeting_title: str
    speaker_label: str | None
    start_sec: float
    end_sec: float
    timecode: str
    text: str
    cosine_similarity: float


@dataclass(frozen=True)
class TranscriptInputSegment:
    """Normalized transcript segment input for summary/task generation."""

    start_sec: float
    end_sec: float
    text: str
    speaker_label: str | None = None


@dataclass(frozen=True)
class MarkerInputItem:
    """Normalized marker timestamp for importance boosting."""

    offset_sec: float
    marker_type: str
    label: str | None = None


@dataclass(frozen=True)
class GeneratedSummaryItem:
    """Generated summary point strictly tied to audio timestamps."""

    section_type: Literal["key_point", "decision", "open_question"]
    content: str
    start_sec: float
    end_sec: float
    model_name: str


@dataclass(frozen=True)
class ExtractedTask:
    """Action item extracted from transcript with quote, timestamp, and C score."""

    title: str
    description: str | None
    source_quote: str
    start_sec: float
    end_sec: float
    semantic_importance: float


class LLMProvider(Protocol):
    """Modular LLM interface supporting local extractive mode and external APIs (BR-5)."""

    model_name: str

    def answer_rag_question(
        self,
        question: str,
        contexts: list[RagContextItem],
        locale: str = "uk",
        temperature: float = 0.15,
    ) -> str: ...

    def generate_summary(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[GeneratedSummaryItem]: ...

    def extract_tasks(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[ExtractedTask]: ...


def _extract_json_payload(raw_text: str) -> Any:
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1).strip()
    return json.loads(cleaned)


def validate_summary_grounding(
    items: list[GeneratedSummaryItem],
    segments: list[TranscriptInputSegment],
    max_duration_sec: float | None,
) -> list[GeneratedSummaryItem]:
    """Filter generated summary statements to guarantee real audio bounds and segment overlap (BR-3)."""
    if not segments:
        return []
    transcript_max = max(seg.end_sec for seg in segments)
    upper_bound = (
        min(max_duration_sec + 1.5, transcript_max + 1.5)
        if max_duration_sec is not None
        else transcript_max + 1.5
    )

    verified: list[GeneratedSummaryItem] = []
    for item in items:
        start = max(0.0, float(item.start_sec))
        end = max(start, float(item.end_sec))
        if end > upper_bound:
            continue
        overlaps_segment = any(
            seg.start_sec <= end + 0.5 and seg.end_sec >= start - 0.5 for seg in segments
        )
        if not overlaps_segment:
            continue
        verified.append(
            GeneratedSummaryItem(
                section_type=item.section_type,
                content=item.content.strip(),
                start_sec=round(start, 2),
                end_sec=round(end, 2),
                model_name=item.model_name,
            )
        )
    return verified


class ExtractiveLocalProvider:
    """Deterministic local synthesis backend requiring zero external API keys."""

    model_name = "verimeet-extractive-v1"

    def __init__(self) -> None:
        self._embedder = LocalHashedTfidfEmbedder()

    def answer_rag_question(
        self,
        question: str,
        contexts: list[RagContextItem],
        locale: str = "uk",
        temperature: float = 0.15,
    ) -> str:
        if not contexts:
            return ""
        lines: list[str] = []
        if locale == "en":
            lines.append("Based on the recorded meeting transcripts:")
        else:
            lines.append("За результатами перевірених фрагментів стенограм зустрічей:")

        for ctx in contexts[:3]:
            speaker = f"{ctx.speaker_label}: " if ctx.speaker_label else ""
            lines.append(
                f"- {ctx.timecode} ({ctx.meeting_title}) {speaker}{ctx.text}"
            )
        return "\n".join(lines)

    def generate_summary(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[GeneratedSummaryItem]:
        if not segments:
            return []

        vectors = self._embedder.embed_texts([seg.text for seg in segments])
        mat = np.asarray(vectors, dtype=np.float64)
        centroid = np.mean(mat, axis=0)
        norm = float(np.linalg.norm(centroid))
        centroid_list = (centroid / norm).tolist() if norm > 0 else centroid.tolist()

        moment_offsets = [m.offset_sec for m in markers if m.marker_type == "important_moment"]

        scored: list[tuple[float, TranscriptInputSegment, Literal["key_point", "decision", "open_question"]]] = []
        for seg, vec in zip(segments, vectors):
            lower = seg.text.casefold()
            centrality = cosine_similarity(vec, centroid_list)
            near_marker = any(
                abs(seg.start_sec - off) <= 15.0 or (seg.start_sec <= off <= seg.end_sec)
                for off in moment_offsets
            )
            boost = 0.25 if near_marker else 0.0

            if any(cue in lower for cue in _DECISION_CUES):
                sec_type: Literal["key_point", "decision", "open_question"] = "decision"
                boost += 0.2
            elif "?" in seg.text or any(cue in lower for cue in _QUESTION_CUES):
                sec_type = "open_question"
                boost += 0.15
            else:
                sec_type = "key_point"

            scored.append((centrality + boost, seg, sec_type))

        scored.sort(key=lambda item: (-item[0], item[1].start_sec))
        max_items = min(6, max(2, len(segments) // 2 + 1))
        selected = sorted(scored[:max_items], key=lambda item: item[1].start_sec)

        return [
            GeneratedSummaryItem(
                section_type=sec_type,
                content=seg.text.strip(),
                start_sec=round(seg.start_sec, 2),
                end_sec=round(seg.end_sec, 2),
                model_name=self.model_name,
            )
            for _score, seg, sec_type in selected
        ]

    def extract_tasks(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[ExtractedTask]:
        tasks: list[ExtractedTask] = []
        seen_quotes: set[str] = set()

        for seg in segments:
            text = seg.text.strip()
            lower = text.casefold()
            if text.endswith("?") or any(cue in lower for cue in _QUESTION_CUES):
                continue
            matched_weights = [w for cue, w in _TASK_CUES if cue in lower]
            if not matched_weights:
                continue
            if text in seen_quotes:
                continue
            seen_quotes.add(text)

            c_score = round(max(matched_weights), 2)
            title = text if len(text) <= 120 else text[:117].rstrip() + "..."
            tasks.append(
                ExtractedTask(
                    title=title,
                    description=f"Витягнуто з репліки {format_timecode(seg.start_sec)}"
                    if language == "uk"
                    else f"Extracted from transcript at {format_timecode(seg.start_sec)}",
                    source_quote=text,
                    start_sec=round(seg.start_sec, 2),
                    end_sec=round(seg.end_sec, 2),
                    semantic_importance=c_score,
                )
            )
        return tasks


def _format_segments_for_prompt(segments: list[TranscriptInputSegment]) -> str:
    return "\n".join(
        f"[{seg.start_sec:.2f}-{seg.end_sec:.2f}] {seg.speaker_label or 'Speaker'}: {seg.text}"
        for seg in segments
    )


def _parse_summary_json(
    raw_text: str, model_name: str
) -> list[GeneratedSummaryItem]:
    data = _extract_json_payload(raw_text)
    if not isinstance(data, list):
        return []
    items: list[GeneratedSummaryItem] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        sec_type = row.get("section_type", "key_point")
        if sec_type not in ("key_point", "decision", "open_question"):
            sec_type = "key_point"
        content = str(row.get("content", "")).strip()
        if not content:
            continue
        start_sec = max(0.0, float(row.get("start_sec", 0.0)))
        end_sec = max(start_sec, float(row.get("end_sec", start_sec)))
        items.append(
            GeneratedSummaryItem(
                section_type=sec_type,
                content=content,
                start_sec=start_sec,
                end_sec=end_sec,
                model_name=model_name,
            )
        )
    return items


def _parse_tasks_json(raw_text: str) -> list[ExtractedTask]:
    data = _extract_json_payload(raw_text)
    if not isinstance(data, list):
        return []
    tasks: list[ExtractedTask] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title", "")).strip()
        quote = str(row.get("source_quote", "")).strip()
        if not title or not quote:
            continue
        start_sec = max(0.0, float(row.get("start_sec", 0.0)))
        end_sec = max(start_sec, float(row.get("end_sec", start_sec)))
        c_val = min(1.0, max(0.0, float(row.get("semantic_importance", 0.7))))
        desc = row.get("description")
        tasks.append(
            ExtractedTask(
                title=title[:255],
                description=str(desc).strip() if desc else None,
                source_quote=quote,
                start_sec=start_sec,
                end_sec=end_sec,
                semantic_importance=round(c_val, 3),
            )
        )
    return tasks


class GeminiLLMProvider:
    """Google Gemini REST API client with low-temperature grounded generation."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        *,
        fallback_models: tuple[str, ...] = _GEMINI_DEFAULT_FALLBACKS,
        max_retries_per_model: int = 2,
    ) -> None:
        self.api_key = api_key
        self.model_name = model
        self.fallback_models = fallback_models
        self.max_retries_per_model = max(1, max_retries_per_model)

    def _candidate_models(self) -> list[str]:
        candidates = [self.model_name]
        for fallback in self.fallback_models:
            if fallback not in candidates:
                candidates.append(fallback)
        return candidates

    def _generate(
        self, prompt: str, *, temperature: float = 0.15, json_mode: bool = False
    ) -> str:
        gen_cfg: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": 2048,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }

        last_exc: Exception | None = None
        for candidate in self._candidate_models():
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{candidate}:generateContent"
            )
            for attempt in range(1, self.max_retries_per_model + 1):
                try:
                    resp = httpx.post(
                        url,
                        params={"key": self.api_key},
                        json=payload,
                        timeout=settings.llm_timeout_sec,
                    )
                    resp.raise_for_status()
                    candidates = resp.json().get("candidates", [])
                    parts = candidates[0]["content"]["parts"]
                    text = "".join(
                        p["text"]
                        for p in parts
                        if isinstance(p, dict) and "text" in p and not p.get("thought")
                    ).strip()
                    if not text:
                        raise ValueError("empty_gemini_response")
                    self.model_name = candidate
                    return text
                except httpx.HTTPStatusError as exc:
                    last_exc = exc
                    status = exc.response.status_code
                    logger.warning(
                        "Gemini model %s returned HTTP %s (attempt %d/%d): %s",
                        candidate,
                        status,
                        attempt,
                        self.max_retries_per_model,
                        exc.response.text[:300],
                    )
                    if status in _GEMINI_RETRYABLE_STATUSES:
                        if attempt < self.max_retries_per_model:
                            time.sleep(0.8 * attempt)
                            continue
                        break
                    if status == 404:
                        break
                    raise AppError("provider_error", status_code=502) from exc
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    logger.warning(
                        "Gemini model %s network/timeout error (attempt %d/%d): %s",
                        candidate,
                        attempt,
                        self.max_retries_per_model,
                        exc,
                    )
                    if attempt < self.max_retries_per_model:
                        time.sleep(0.8 * attempt)
                        continue
                    break
                except (IndexError, KeyError, ValueError) as exc:
                    last_exc = exc
                    logger.warning(
                        "Gemini model %s returned unexpected payload: %s",
                        candidate,
                        exc,
                    )
                    break

        logger.error("All Gemini models failed for request; last error: %s", last_exc)
        raise AppError("provider_error", status_code=502) from last_exc

    def answer_rag_question(
        self,
        question: str,
        contexts: list[RagContextItem],
        locale: str = "uk",
        temperature: float = 0.15,
    ) -> str:
        context_block = "\n".join(
            f"{ctx.timecode} [{ctx.meeting_title}] ({ctx.speaker_label or 'Speaker'}): {ctx.text}"
            for ctx in contexts
        )
        valid_codes = ", ".join(sorted({ctx.timecode for ctx in contexts}))
        lang_hint = "Ukrainian" if locale == "uk" else "English"
        prompt = (
            f"Answer strictly using ONLY the meeting transcript excerpts below in {lang_hint}. "
            f"Use ONLY exact [MM:SS] timecode citations from this allowed list: {valid_codes}. "
            f"Every claim MUST include its [MM:SS] citation in square brackets (not ranges). "
            f"Do not invent facts or timestamps.\n\nQuestion: {question}\n\nExcerpts:\n{context_block}"
        )
        return self._generate(prompt, temperature=temperature)

    def generate_summary(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[GeneratedSummaryItem]:
        if not segments:
            return []
        lang_hint = "Ukrainian" if language == "uk" else "English"
        prompt = (
            f"Return ONLY a JSON array of meeting summary items in {lang_hint}. "
            'Each item: {"section_type": "key_point"|"decision"|"open_question", '
            '"content": "...", "start_sec": number, "end_sec": number}. '
            "Use exact timestamps from the transcript.\n\n"
            f"Transcript:\n{_format_segments_for_prompt(segments)}"
        )
        raw = self._generate(prompt, temperature=temperature, json_mode=True)
        try:
            return _parse_summary_json(raw, self.model_name)
        except ValueError:
            return ExtractiveLocalProvider().generate_summary(
                segments, markers, language=language, temperature=temperature
            )

    def extract_tasks(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[ExtractedTask]:
        if not segments:
            return []
        lang_hint = "Ukrainian" if language == "uk" else "English"
        prompt = (
            f"Return ONLY a JSON array of action items found in the transcript in {lang_hint}. "
            'Each item: {"title": "...", "description": "...", "source_quote": "...", '
            '"start_sec": number, "end_sec": number, "semantic_importance": 0.0..1.0}.\n\n'
            f"Transcript:\n{_format_segments_for_prompt(segments)}"
        )
        raw = self._generate(prompt, temperature=temperature, json_mode=True)
        try:
            return _parse_tasks_json(raw)
        except ValueError:
            return ExtractiveLocalProvider().extract_tasks(
                segments, markers, language=language, temperature=temperature
            )


class OpenAICompatibleLLMProvider:
    """OpenAI / Groq / Ollama compatible /chat/completions client."""

    def __init__(self, api_key: str | None, base_url: str, model: str) -> None:
        self.api_key = api_key or "ollama"
        self.base_url = base_url.rstrip("/")
        self.model_name = model

    def _chat(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.15) -> str:
        try:
            resp = httpx.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model_name,
                    "temperature": temperature,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=settings.llm_timeout_sec,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()
        except (httpx.HTTPError, IndexError, KeyError, ValueError) as exc:
            logger.warning(
                "OpenAI-compatible model %s failed: %s",
                self.model_name,
                exc,
            )
            raise AppError("provider_error", status_code=502) from exc

    def answer_rag_question(
        self,
        question: str,
        contexts: list[RagContextItem],
        locale: str = "uk",
        temperature: float = 0.15,
    ) -> str:
        context_block = "\n".join(
            f"{ctx.timecode} [{ctx.meeting_title}] ({ctx.speaker_label or 'Speaker'}): {ctx.text}"
            for ctx in contexts
        )
        lang_hint = "Ukrainian" if locale == "uk" else "English"
        system_prompt = (
            f"You answer questions strictly from verified meeting transcript excerpts in {lang_hint}. "
            "Cite exact [MM:SS] timecodes from the context for every statement."
        )
        user_prompt = f"Question: {question}\n\nContext:\n{context_block}"
        return self._chat(system_prompt, user_prompt, temperature=temperature)

    def generate_summary(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[GeneratedSummaryItem]:
        if not segments:
            return []
        lang_hint = "Ukrainian" if language == "uk" else "English"
        system_prompt = (
            f"Extract meeting summary items strictly from transcript in {lang_hint}. "
            "Return ONLY a JSON array of objects with keys: section_type, content, start_sec, end_sec."
        )
        raw = self._chat(
            system_prompt, _format_segments_for_prompt(segments), temperature=temperature
        )
        try:
            return _parse_summary_json(raw, self.model_name)
        except ValueError:
            return ExtractiveLocalProvider().generate_summary(
                segments, markers, language=language, temperature=temperature
            )

    def extract_tasks(
        self,
        segments: list[TranscriptInputSegment],
        markers: list[MarkerInputItem],
        language: str = "uk",
        temperature: float = 0.15,
    ) -> list[ExtractedTask]:
        if not segments:
            return []
        lang_hint = "Ukrainian" if language == "uk" else "English"
        system_prompt = (
            f"Extract explicit action items from transcript in {lang_hint}. "
            "Return ONLY a JSON array with keys: title, description, source_quote, start_sec, end_sec, semantic_importance."
        )
        raw = self._chat(
            system_prompt, _format_segments_for_prompt(segments), temperature=temperature
        )
        try:
            return _parse_tasks_json(raw)
        except ValueError:
            return ExtractiveLocalProvider().extract_tasks(
                segments, markers, language=language, temperature=temperature
            )


def get_llm_provider() -> LLMProvider:
    """Instantiate configured LLM provider, defaulting to local deterministic extractive mode."""
    mode = settings.llm_provider.strip().lower()
    if mode == "gemini" and settings.llm_api_key:
        return GeminiLLMProvider(api_key=settings.llm_api_key, model=settings.llm_model)
    if mode in ("openai_compatible", "ollama"):
        if mode == "ollama" or settings.llm_api_key:
            return OpenAICompatibleLLMProvider(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                model=settings.llm_model,
            )
    return ExtractiveLocalProvider()
