"""Chat (Phase-2 Wave 7): the talk-to-your-corpus surface.

The package sits at the tools tier: ``api → chat → tools/handlers →
storage``. Three rungs ship wired: ``claude-agent-sdk`` (the owner's
subscription, one owner on one machine), ``ollama`` (the ask machinery
multi-turn), and ``anthropic-api`` (a paid API key, the plain tool
loop). Every rung yields the same chat event family and receipt.

The imports stay lazy on purpose: ``config_defaults_features`` imports
``chat.config_defaults`` during config assembly, so this module must not
import ``chat.settings`` (which reads ``config``) at import time.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from corpus_kb.errors import ConfigError

if TYPE_CHECKING:
    import asyncpg

    from corpus_kb.chat.session import ChatManager, ChatSession
    from corpus_kb.chat.settings import ChatSettings

__all__ = ["ChatSettings", "create_session", "get_manager", "read_chat_settings"]

_MANAGER: ChatManager | None = None


def read_chat_settings(config: dict[str, object]) -> ChatSettings:
    """The typed ``chat:`` settings (the reader lives in settings.py)."""
    from corpus_kb.chat.settings import read_chat_settings as _read

    return _read(config)


def enabled_rung(config: dict[str, object]) -> str:
    """The configured rung, refusing only while chat is off.

    One truth for every surface: the routes call this BEFORE any pool
    work, so a disabled feature costs no connection attempt.
    """
    settings = read_chat_settings(config)
    if not settings.enabled:
        raise ConfigError(
            "Chat is disabled. Set chat.enabled to true in config.yaml. Then restart the server.",
            remediation="Set chat.enabled: true. Then restart the server.",
        )
    return settings.backend


async def create_session(
    config: dict[str, object],
    pg_pool: asyncpg.Pool,
    resume: str | None = None,
) -> ChatSession:
    """Build and register one session on the configured rung."""
    from corpus_kb.chat import anthropic_rung, claude_rung, ollama_rung

    settings = read_chat_settings(config)
    backend = enabled_rung(config)
    if backend == "claude-agent-sdk":
        session = await claude_rung.build_session(settings, config, pg_pool, resume)
    elif backend == "anthropic-api":
        session = anthropic_rung.build_session(settings, config, pg_pool, resume)
    elif backend == "ollama":
        session = ollama_rung.build_session(settings, config, pg_pool, resume)
    else:
        raise ConfigError(
            f"chat.backend {settings.backend!r} is unknown. "
            "Use claude-agent-sdk, anthropic-api, or ollama.",
            remediation="Set chat.backend to a wired rung. Then restart the server.",
        )
    return await _manager(settings).create(session)


def _manager(settings: ChatSettings) -> ChatManager:
    """The process-wide manager, sized from the config once."""
    global _MANAGER
    if _MANAGER is None:
        from corpus_kb.chat.session import ChatManager

        _MANAGER = ChatManager(settings.max_sessions, settings.session_ttl_s)
    return _MANAGER


def get_manager() -> object | None:
    """The live manager, or None before the first session create."""
    return _MANAGER


async def close_all_sessions() -> list[str]:
    """Interrupt and close every live session (the server shutdown path).

    Returns the closed session ids; empty before the first session.
    """
    manager = _MANAGER
    if manager is None:
        return []
    return await manager.close_all()
