"""
Shared LLM enrichment via Azure OpenAI.
Each pipeline provides its own system prompt and message formatter.
"""

import os
import time


def enrich_with_llm(anomalies, system_prompt, format_message_fn, batch_size=10):
    """
    Enrich anomalies with LLM recommendations.

    Parameters:
        anomalies: list of anomaly dicts
        system_prompt: system prompt string for the LLM
        format_message_fn: callable(anomaly_dict) -> str, formats the user message
        batch_size: how many to process before printing progress

    Returns:
        anomalies list with 'llm_recommendation' field added
    """
    provider = os.getenv("LLM_PROVIDER", "").lower()
    if provider != "azure_openai":
        print("         Skipping LLM — no Azure OpenAI configured")
        for a in anomalies:
            a["llm_recommendation"] = ""
        return anomalies

    api_key = os.getenv("AZURE_OPENAI_API_KEY", "")
    endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "")
    deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "")
    api_version = os.getenv("AZURE_OPENAI_API_VERSION", "")

    if not api_key or not endpoint:
        print("         Skipping LLM — API key or endpoint missing")
        for a in anomalies:
            a["llm_recommendation"] = ""
        return anomalies

    from openai import AzureOpenAI

    client = AzureOpenAI(
        api_key=api_key,
        api_version=api_version,
        azure_endpoint=endpoint,
    )

    enriched = 0
    for start in range(0, len(anomalies), batch_size):
        batch = anomalies[start:start + batch_size]
        for a in batch:
            user_msg = format_message_fn(a)
            try:
                resp = client.chat.completions.create(
                    model=deployment,
                    temperature=0.3,
                    max_tokens=150,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_msg},
                    ],
                )
                a["llm_recommendation"] = resp.choices[0].message.content.strip()
                enriched += 1
            except Exception as e:
                a["llm_recommendation"] = f"LLM error: {e}"

        done = min(start + batch_size, len(anomalies))
        if done % 50 == 0 or done >= len(anomalies):
            print(f"         {done}/{len(anomalies)} done")

    print(f"         LLM enriched {enriched}/{len(anomalies)} anomalies")
    return anomalies
