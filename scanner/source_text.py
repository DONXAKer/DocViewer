"""Lexical masks with identical character offsets and line numbers."""

import re

TOKENS = re.compile(
    r'''(?P<literal>""".*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)'''
    r"|/\*.*?\*/|//[^\n]*",
    re.DOTALL,
)


def masked_source(text, *, keep_literals=False):
    def blank(match):
        if keep_literals and match["literal"] is not None:
            return match[0]
        return re.sub(r"[^\n]", " ", match[0])

    return TOKENS.sub(blank, text)
