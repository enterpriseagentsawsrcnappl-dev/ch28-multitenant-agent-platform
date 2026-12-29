"""Model adapter. The assistant only needs `answer(question, passages)`, so tests run offline.

OfflineModel is deterministic (extractive, no generation). BedrockModel calls Amazon Bedrock
through the Converse API when TENANT_MODEL_PROVIDER=bedrock. The model never sees a tenant ID
as an instruction: the tenant is fixed by the verified token before any model call.
"""

from __future__ import annotations

from typing import Any, Protocol

from app.config import Settings


class AnswerModel(Protocol):
    name: str

    def answer(self, question: str, passages: list[dict[str, Any]]) -> str: ...


class OfflineModel:
    name = "offline-extractive-v1"

    def answer(self, question: str, passages: list[dict[str, Any]]) -> str:
        if not passages:
            return "I could not find this in your business unit's documents."
        top = passages[0]
        return f"{top['title']}: {top['body'][:240]}"


class BedrockModel:  # pragma: no cover - needs AWS credentials; not exercised by unit tests
    """Answers from the tenant's passages with a Bedrock model. Used only when configured."""

    name = "bedrock"

    def __init__(self, settings: Settings) -> None:
        import boto3

        self._client = boto3.client("bedrock-runtime", region_name=settings.aws_region)
        self._model_id = settings.bedrock_model_id

    def answer(self, question: str, passages: list[dict[str, Any]]) -> str:
        context = "\n".join(f"[{p['id']}] {p['body']}" for p in passages)
        prompt = f"Answer only from the context. If it is not there, say so.\n\nQuestion: {question}\n\nContext:\n{context}"
        resp = self._client.converse(
            modelId=self._model_id,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 300, "temperature": 0},
        )
        return resp["output"]["message"]["content"][0]["text"].strip()


def build_model(settings: Settings) -> AnswerModel:
    if settings.model_provider == "bedrock":
        return BedrockModel(settings)
    return OfflineModel()
