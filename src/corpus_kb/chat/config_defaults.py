"""The ``chat`` config defaults, in one leaf module.

``config_defaults_features`` imports this block so its file stays under
the 250-line soft limit, and ``config.yaml`` carries the same leaves (the
lockstep test keeps the two in agreement). No import of ``config`` here:
this module is a leaf, so the defaults assembly never cycles.
"""

from __future__ import annotations

CHAT_CONFIG_DEFAULTS: dict[str, object] = {
    "enabled": False,
    # Rung ladder: claude-agent-sdk | anthropic-api | ollama.
    "backend": "claude-agent-sdk",
    # The one-owner assertion for the claude-agent-sdk rung.
    "single_owner": True,
    # Live sessions at one time. One Claude session holds about 1 GiB RAM.
    "max_sessions": 1,
    # Idle seconds before a session closes. Transcripts stay on disk.
    "session_ttl_s": 1800,
    "claude": {
        # The work-account pin: a Claude login apart from any personal one.
        "config_dir": "~/.claude-corpus",
        # The Claude Code CLI path. Empty = the SDK finds claude on PATH
        # or its bundled binary; set it when neither exists (ARM64 Windows).
        "cli_path": "",
        # Empty = the Claude CLI default model.
        "model": "",
        "max_turns": 20,
        # The agent may call the corpus search tool and nothing else.
        "allowed_tools": ["mcp__corpus__search"],
        "disallowed_tools": [
            "Bash",
            "Write",
            "Edit",
            "MultiEdit",
            "NotebookEdit",
            "NotebookRead",
            "Read",
            "Glob",
            "Grep",
            "LS",
            "WebFetch",
            "WebSearch",
            "Task",
            "TodoWrite",
            "SlashCommand",
            "KillShell",
            "BashOutput",
        ],
        # Filled ONLY from CORPUS_KB_CHAT_CLAUDE_OAUTH_TOKEN, never from a file.
        "oauth_token": "",
    },
    "anthropic": {
        # Cap on model turns per question. The loop stops with a warning
        # instead of running paid calls forever.
        "max_turns": 20,
    },
    "ollama": {
        # Past turns the ollama rung sends with each new question.
        "history_turns": 6,
    },
}
