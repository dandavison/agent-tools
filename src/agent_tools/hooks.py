"""Lifecycle hooks for coding agent harnesses."""

from pathlib import Path
from typing import Any

from agent_tools.config import Config, ConfigError

# Antigravity truncates a single injected systemMessage step around 49 KB.
MAX_STEP_BYTES = 40_000


def agy_session_start(payload: dict[str, Any], cfg: Config) -> dict[str, Any]:
    """Antigravity SessionStart hook: inject the matched identity's instructions files."""
    dirs = _payload_dirs(payload)
    if not dirs:
        raise ConfigError("SessionStart payload has neither cwd nor workspacePaths")

    instruction_paths: list[Path] = []
    seen: set[Path] = set()
    for directory in dirs:
        identity = cfg.identity_for(directory)
        if not identity:
            continue
        for path in identity.instructions:
            if path not in seen:
                seen.add(path)
                instruction_paths.append(path)

    if not instruction_paths:
        return {}

    steps: list[dict[str, Any]] = []
    for path in instruction_paths:
        if not path.is_file():
            raise ConfigError(f"instruction file not found: {path}")
        for chunk in _split_text(path.read_text(), MAX_STEP_BYTES):
            steps.append({"systemMessage": {"systemMessage": chunk}})
    return {"injectSteps": steps}


def _split_text(text: str, max_bytes: int) -> list[str]:
    if len(text.encode()) <= max_bytes:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for line in text.splitlines(keepends=True):
        line_bytes = len(line.encode())
        if current and current_bytes + line_bytes > max_bytes:
            chunks.append("".join(current))
            current = []
            current_bytes = 0
        current.append(line)
        current_bytes += line_bytes
    if current:
        chunks.append("".join(current))
    return chunks


def _payload_dirs(payload: dict[str, Any]) -> list[Path]:
    raw: list[str] = []
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd:
        raw.append(cwd)
    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list):
        raw.extend(p for p in workspace_paths if isinstance(p, str) and p)
    return [Path(p) for p in dict.fromkeys(raw)]
