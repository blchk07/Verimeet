from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.i18n import format_timecode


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


class ExtractiveLocalProvider:
    """Deterministic local synthesis backend requiring zero external API keys."""

    model_name = "verimeet-extractive-v1"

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


class GeminiLLMProvider:
    """Google Gemini REST API client with low-temperature grounded generation."""

    def __init__(self, api_key: str, model: str = "gemini-2.0-flash") -> None:
        self.api_key = api_key
        self.model_name = model

    def _generate(self, prompt: str, *, temperature: float = 0.15) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_name}:generateContent"
        )
        try:
            resp = httpx.post(
                url,
                params={"key": self.api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": temperature},
                },
                timeout=settings.llm_timeout_sec,
            )
            resp.raise_for_status()
            candidates = resp.json().get("candidates", [])
            return candidates[0]["content"]["parts"][0]["text"].strip()
        except (httpx.HTTPError, IndexError, KeyError, ValueError) as exc:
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
        prompt = (
            f"Answer strictly using ONLY the meeting transcript excerpts below in {lang_hint}. "
            f"Every claim MUST include its exact timecode citation like {format_timecode(contexts[0].start_sec)}. "
            f"Do not invent facts.\n\nQuestion: {question}\n\nExcerpts:\n{context_block}"
        )
        return self._generate(prompt, temperature=temperature)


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
