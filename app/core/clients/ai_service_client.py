"""Client for the AI service (LLM gateway): POST /v1/chat, the same contract commons uses."""
import uuid
from typing import Any, Dict, List

import requests

from app.config import settings
from app.constants import constants as const
from app.constants import endpoints


class AIServiceError(Exception):
    """The AI service call failed: timeout, connection error, error status or a body that is not JSON."""


def chat(messages: List[Dict[str, str]], tools: List[Dict[str, Any]], tool_choice: Dict[str, Any],
         timeout_seconds: float) -> Dict[str, Any]:
    """Send one chat request and return the response body.

    One try only, no retry: search waits for this call.
    """
    request_id = str(uuid.uuid4())
    url = f"{settings.AI_SERVICE_BASE_URL.rstrip('/')}{endpoints.AI_SERVICE_CHAT_PATH}"
    # Timeouts are also sent to the gateway, so it stops waiting for the provider when we do.
    params = {
        "max_tokens": const.ACRONYM_LLM_MAX_TOKENS,
        "connect_timeout": timeout_seconds,
        "read_timeout": timeout_seconds,
    }
    llm_temperature = settings.ACRONYM_LLM_TEMPERATURE.strip()
    # Empty means not sent: Claude Haiku 5.5 and newer reject any request that has temperature.
    if llm_temperature != "":
        params["temperature"] = float(llm_temperature)
    payload = {
        "provider": settings.AI_SERVICE_PROVIDER,
        "model": settings.AI_SERVICE_MODEL,
        "messages": messages,
        "tools": tools,
        "tool_choice": tool_choice,
        "params": params,
        # Asks for reasoning off, as commons does: it only adds time for a short structured answer.
        # The AI service ignores this option today; it is sent so it works once supported.
        "provider_options": {"reasoning": {"max_tokens": 0}},
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.AI_SERVICE_TOKEN}",
        "X-Tenant-Id": settings.AI_SERVICE_TENANT_ID,
        "X-Request-Id": request_id,
    }

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=timeout_seconds)
    except requests.exceptions.Timeout as e:
        raise AIServiceError(f"AI service timed out after {timeout_seconds} s [request_id={request_id}]") from e
    except requests.exceptions.RequestException as e:
        raise AIServiceError(f"Could not reach the AI service: {e} [request_id={request_id}]") from e

    if response.status_code != 200:
        error_text = (response.text or "").strip()[:200]
        raise AIServiceError(
            f"AI service returned {response.status_code}: {error_text} [request_id={request_id}]"
        )

    try:
        return response.json()
    except ValueError as e:
        raise AIServiceError(f"AI service returned a body that is not JSON [request_id={request_id}]") from e
