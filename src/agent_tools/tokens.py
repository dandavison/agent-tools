"""Claude token counts: counted with Anthropic's token counting API when the Anthropic SDK
finds credentials, otherwise estimated as characters / 2.6.

The SDK looks for ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, the profile ANTHROPIC_PROFILE
names, workload identity federation variables, and the active profile that `ant auth login`
writes to ~/.config/anthropic (or ANTHROPIC_CONFIG_DIR). There are no credentials only if it
finds none of these. Credentials that it finds but that do not work, such as a profile that
is logged out, fail the count rather than fall back to the estimate.

The 2.6 is from one measurement: Claude Code counted about 840k tokens in a 2.2M-character
context (characters / 2.63).

`anthropic` is imported only to count: importing it takes about 0.4s, which every agent
command would otherwise pay.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import anthropic

MODEL = "claude-opus-5-5"
ESTIMATE = "estimated as characters / 2.6"


class CountError(Exception):
    pass


@dataclass(frozen=True)
class Counter:
    """Counts with `client`, or estimates without one."""

    client: anthropic.Anthropic | None
    model: str

    @property
    def method(self) -> str:
        return f"counted with {self.model}" if self.client else ESTIMATE

    def count(self, text: str) -> int:
        """The tokens in `text` sent as one user message."""
        if self.client is None:
            return len(text) * 10 // 26
        import anthropic

        try:
            return self.client.messages.count_tokens(
                model=self.model, messages=[{"role": "user", "content": text}]
            ).input_tokens
        except anthropic.AnthropicError as e:
            raise CountError(f"counting tokens with {self.model} failed: {e}") from e


def counter(model: str = MODEL) -> Counter:
    """A counter using the credentials the SDK finds. Without any, it estimates, and says
    so on stderr."""
    import anthropic

    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as e:
        raise CountError(f"Anthropic credentials: {e}") from e
    if (
        client.api_key is None
        and client.auth_token is None
        and client.credentials is None
    ):
        print(
            f"agent: no Anthropic credentials, so tokens are {ESTIMATE}. To count them,"
            " set ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN, or run `ant auth login`.",
            file=sys.stderr,
        )
        return Counter(None, model)
    return Counter(client, model)
