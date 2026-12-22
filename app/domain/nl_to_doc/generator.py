import logging

from app.core.config import settings

logger = logging.getLogger(__name__)

_client = None


def _get_client():
    global _client
    if _client is None:
        from openai import AzureOpenAI
        _client = AzureOpenAI(
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=settings.AZURE_OPENAI_API_VERSION,
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
        )
    return _client


SYSTEM_PROMPT = """You are a precise document analyst. You answer questions strictly based on the provided document context.

Rules:
- Answer only from the provided context. Do not use outside knowledge.
- Cite sources inline using the citation IDs already present in the context (e.g. [C1], [C3]).
- If the context contains tables, use them directly in your answer when relevant.
- If the answer is not found in the context, say: "The provided documents do not contain enough information to answer this question."
- Be concise but complete. Do not pad the answer.
- Do not mention "the context" or "the document summaries" — just answer naturally with inline citations."""


def generate_answer(question: str, context: str, model: str = None) -> str:
    client = _get_client()
    deployment = model or settings.AZURE_OPENAI_DEPLOYMENT
    response = client.chat.completions.create(
        model=deployment,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
        ],
        temperature=0.1,
        max_tokens=1500,
    )
    return response.choices[0].message.content.strip()


async def generate_answer_stream(question: str, context: str, model: str = None):
    """Async generator that yields text tokens from the LLM answer stream."""
    import asyncio
    client = _get_client()
    deployment = model or settings.AZURE_OPENAI_DEPLOYMENT

    def _stream():
        return client.chat.completions.create(
            model=deployment,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
            ],
            temperature=0.1,
            max_tokens=1500,
            stream=True,
        )

    stream = await asyncio.to_thread(_stream)
    for chunk in stream:
        delta = chunk.choices[0].delta if chunk.choices else None
        if delta and delta.content:
            yield delta.content
