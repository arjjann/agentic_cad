"""Helpers shared by the nodes."""

from typing import Callable, Optional
from .state import MODEL, State

_progress_callback: Optional[Callable[[str], None]] = None

def set_progress(callback):
    """Set the progress callback and return the previous callback."""
    global _progress_callback

    previous = _progress_callback
    _progress_callback = callback

    return previous

def get_llm():
    """Create the Gemini model used by the agents."""
    # from langchain_google_genai import ChatGoogleGenerativeAI
    
    import os
    from langchain_openai import ChatOpenAI
    from langchain_ollama import ChatOllama

    # return ChatGoogleGenerativeAI(
    #     model=MODEL,
    #     temperature=0,
    #     max_tokens=4000,
    # )
    provider = os.getenv("LLM_PROVIDER", "ollama").lower()

    if provider== "ollama" :
        return ChatOllama(
                model=MODEL,
                temperature=0,
        )
    elif provider== "litellm":
        return ChatOpenAI(
            model=os.getenv("LITELLM_MODEL", "openrouter-model"),
            base_url="http://localhost:4000/v1",
            api_key=os.environ["LITELLM_MASTER_KEY"],
            temperature=0,
            max_tokens=1024,
        )
    else:
        raise ValueError(f"Unsupporterd LLM provider:{provider}: error in common.py")




def log(state: State, msg: str) -> list:
    """Report progress and return the extended execution history."""

    if _progress_callback is not None:
        _progress_callback(msg)
    else:
        print(msg)

    return state.get("history", []) + [msg]