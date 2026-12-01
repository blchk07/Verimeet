from __future__ import annotations

import hashlib
import math
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

import httpx
import numpy as np
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError
from app.models.knowledge import TranscriptSegment

EMBEDDING_DIM = 384
_WORD_RE = re.compile(r"[^\W_]{2,}", re.UNICODE)


class EmbeddingProvider(Protocol):
    """Interface for text embedding backends producing 384-dim L2-normalized vectors."""

    provider_name: str

    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """Compute cos(q, d) = (q . d) / (||q|| * ||d||) (MF-6, formula 2.3)."""
    a = np.asarray(vec_a, dtype=np.float64)
    b = np.asarray(vec_b, dtype=np.float64)
    if a.size == 0 or b.size == 0 or a.size != b.size:
        return 0.0
    norm_a = float(np.linalg.norm(a))
    norm_b = float(np.linalg.norm(b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    score = float(np.dot(a, b) / (norm_a * norm_b))
    return round(max(-1.0, min(1.0, score)), 6)


def _resize_and_normalize(vec: Sequence[float], target_dim: int = EMBEDDING_DIM) -> list[float]:
    arr = np.asarray(vec, dtype=np.float64)
    if arr.size == 0:
        return [0.0] * target_dim
    if arr.size > target_dim:
        arr = arr[:target_dim]
    elif arr.size < target_dim:
        arr = np.pad(arr, (0, target_dim - arr.size))
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return [round(float(x), 6) for x in arr]


class LocalHashedTfidfEmbedder:
    """Deterministic offline 384-dim embedder using word + char n-gram feature hashing."""

    provider_name = "local_tfidf"

    def _extract_features(self, text: str) -> Counter[tuple[str, float]]:
        features: Counter[tuple[str, float]] = Counter()
        words = _WORD_RE.findall(text.casefold())
        for word in words:
            features[(f"w:{word}", 2.0)] += 1
            if len(word) >= 3:
                for n in (3, 4):
                    if len(word) >= n:
                        for i in range(len(word) - n + 1):
                            features[(f"g{n}:{word[i : i + n]}", 0.65)] += 1
        return features

    def embed_one(self, text: str) -> list[float]:
        vec = np.zeros(EMBEDDING_DIM, dtype=np.float64)
        features = self._extract_features(text)
        for (token, base_weight), count in features.items():
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
            sign = 1.0 if (digest[4] & 1) else -1.0
            tf = 1.0 + math.log(count)
            vec[bucket] += sign * base_weight * tf

        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec /= norm
        return [round(float(x), 6) for x in vec]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(text) for text in texts]


class OpenAICompatibleEmbedder:
    """Embedding client for OpenAI-compatible /v1/embeddings endpoints."""

    provider_name = "openai_compatible"

    def __init__(self, api_key: str, base_url: str, model: str = "text-embedding-3-small") -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            resp = httpx.post(
                f"{self.base_url}/embeddings",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"input": texts, "model": self.model, "dimensions": EMBEDDING_DIM},
                timeout=settings.llm_timeout_sec,
            )
            resp.raise_for_status()
            data = resp.json()["data"]
            data_sorted = sorted(data, key=lambda item: item["index"])
            return [_resize_and_normalize(item["embedding"]) for item in data_sorted]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise AppError("provider_error", status_code=502) from exc


class GeminiEmbedder:
    """Embedding client for Google Gemini text-embedding-004 REST API."""

    provider_name = "gemini"

    def __init__(self, api_key: str, model: str = "text-embedding-004") -> None:
        self.api_key = api_key
        self.model = model

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:batchEmbedContents"
        )
        requests = [
            {
                "model": f"models/{self.model}",
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": EMBEDDING_DIM,
            }
            for text in texts
        ]
        try:
            resp = httpx.post(
                url,
                params={"key": self.api_key},
                json={"requests": requests},
                timeout=settings.llm_timeout_sec,
            )
            resp.raise_for_status()
            embeddings = resp.json()["embeddings"]
            return [_resize_and_normalize(item["values"]) for item in embeddings]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise AppError("provider_error", status_code=502) from exc


def get_embedding_provider() -> EmbeddingProvider:
    """Instantiate configured embedding backend with safe local fallback."""
    mode = settings.embedding_provider.strip().lower()
    if mode == "openai_compatible" and settings.llm_api_key:
        return OpenAICompatibleEmbedder(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
        )
    if mode == "gemini" and settings.llm_api_key:
        return GeminiEmbedder(api_key=settings.llm_api_key)
    return LocalHashedTfidfEmbedder()


def index_meeting_segments(
    db: Session,
    meeting_id: uuid.UUID,
    provider: EmbeddingProvider | None = None,
) -> int:
    """Compute and store 384-dim semantic embeddings for all transcript segments of a meeting."""
    segments = list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.meeting_id == meeting_id)
            .order_by(TranscriptSegment.segment_index.asc())
        )
    )
    if not segments:
        return 0

    embedder = provider or get_embedding_provider()
    vectors = embedder.embed_texts([seg.text for seg in segments])
    for seg, vec in zip(segments, vectors):
        seg.embedding = vec
        db.add(seg)

    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        raise AppError("db_error", status_code=500) from exc

    return len(segments)
