"""Claude token counts, estimated as characters / 2.6.

The ratio comes from one measurement: Claude Code counted about 840k tokens in a
2.2M-character context, which is characters / 2.63. It varies with the text, so counts are
approximate. Anthropic's token counting API would give exact counts, but needs credentials.
"""

METHOD = "estimated as characters / 2.6"


def estimate(text: str) -> int:
    return len(text) * 10 // 26
