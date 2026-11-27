"""A token estimate for a composed prompt that has not been sent.

Only for showing a size before anything is generated. Every count that gets
stored comes from the provider's own usage report, because that is the number
actually billed. This one is never written anywhere.
"""

from functools import cache

import tiktoken

from app.context.base import ComposedContext

# The encoding OpenAI's current models use. tiktoken downloads it the first
# time and caches it on disk, so the very first call needs the network.
ENCODING_NAME = "o200k_base"


@cache
def _encoding():
    return tiktoken.get_encoding(ENCODING_NAME)


def estimate_tokens(context: ComposedContext) -> int:
    """Tokens in the system prompt and in every turn's text.

    The provider adds a few tokens of framing around each turn, which this
    leaves out, so it reads slightly low. Good for comparing strategies, not
    for costing a run.
    """
    encoding = _encoding()
    texts = [context.system, *(turn.content for turn in context.messages)]

    # disallowed_special=() because tiktoken raises on text like "<|endoftext|>"
    # by default, and a user can paste that into a message.
    return sum(len(encoding.encode(text, disallowed_special=())) for text in texts)
