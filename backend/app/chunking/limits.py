"""The sizes of an embedding input in tokens, with its header and the special tokens."""

# What the embedding model ``BAAI/bge-small-en-v1.5`` accepts. It cuts off the rest silently.
MAX_TOKENS = 512

MIN_TARGET_TOKENS = 64

# A first guess that leaves room for a question during reranking. M4 measures better values.
DEFAULT_TARGET_TOKENS = 384
