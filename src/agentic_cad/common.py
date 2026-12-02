
"""Helpers shared by the nodes."""

import os
from typing import Callable, Optional

from langchain_openai import ChatOpenAI

from .state import MODEL, State


class MissingCredentialsError(RuntimeError):
    """Raised when required LLM credentials are missing."""


_progress_callback: Optional[Callable[[str], None]] = None


def set_progress(callback):
    """Set the progress callback and return the previous callback."""
    global _progress_callback

    previous = _progress_callback
    _progress_callback = callback

    return previous


def get_llm():
    """Create the LiteLLM-backed model used by the agents."""

    provider = os.getenv("LLM_PROVIDER", "litellm").lower()

    if provider != "litellm":
        raise ValueError(
            f"Unsupported LLM provider: {provider}. "
            "This project is configured to use LiteLLM only."
        )

    api_key = os.getenv("LITELLM_MASTER_KEY")

    if not api_key:
        raise MissingCredentialsError(
            "LITELLM_MASTER_KEY is not configured."
        )

    return ChatOpenAI(
        model=os.getenv("LITELLM_MODEL", "openrouter-model"),
        base_url=os.getenv(
            "LITELLM_BASE_URL",
            "http://localhost:4000/v1",
        ),
        api_key=api_key,
        temperature=0,
        max_tokens=4096,
        timeout=120,
        max_retries=2,
    )


def log(state: State, msg: str) -> list:
    """Report progress and return the extended execution history."""

    if _progress_callback is not None:
        _progress_callback(msg)
    else:
        print(msg)

    return state.get("history", []) + [msg]
