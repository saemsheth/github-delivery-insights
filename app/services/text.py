"""Cleaning of PR and issue text."""

import json
import re

# Applied in order: comments and code blocks first, so their contents are never read.
_NOISE = [
    re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL),
    re.compile(r"^[ \t>]*(```|~~~).*?(?:^[ \t>]*\1[ \t]*$|\Z)", re.DOTALL | re.MULTILINE),
    # Each stops at the next opening tag of its kind. Without that, thousands of unclosed
    # tags each rescan the rest of the text: seconds for one hostile PR description.
    re.compile(r"<pre\b(?:(?!<pre\b).)*?</pre>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<code\b(?:(?!<code\b).)*?</code>", re.DOTALL | re.IGNORECASE),
    re.compile(r"(`+)(?:(?!\1)[^\n])+\1"),
    re.compile(r"(?:https?://|www\.)[^\s<>()\[\]\"']+"),
]


# An HTML or Markdown link. Its text names whatever the link points to, which is often another
# repository: Dependabot quotes other projects' release notes as `<a href=...>#798</a>`.
_LINKS = [
    re.compile(r"<a\b(?:(?!<a\b).)*?</a>", re.DOTALL | re.IGNORECASE),
    re.compile(r"\[(?:[^\[\]]|\[[^\[\]]*\])*\]\((?:[^()]|\([^()]*\))*\)"),
]


def strip_links(text: str) -> str:
    """Remove links along with their text."""
    for pattern in _LINKS:
        text = pattern.sub(" ", text)
    return text


def strip_code_and_urls(text: str) -> str:
    """Remove HTML comments, code blocks, code spans and URLs."""
    for pattern in _NOISE:
        text = pattern.sub(" ", text)
    return text


EXCERPT_LENGTH = 300

# Removed from excerpts as well as code and URLs: task-list lines and HTML tags.
_CHECKLIST = re.compile(r"^[ \t>]*[-*+][ \t]*\[[ xX]\].*$", re.MULTILINE)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")


def excerpt(body: str) -> str:
    """The start of a PR description, as prose: what the model reads to find the cause."""
    text = _TAG.sub(" ", _CHECKLIST.sub(" ", strip_code_and_urls(body)))
    return " ".join(text.split())[:EXCERPT_LENGTH]


def untrusted(data: object) -> str:
    """Wrap other people's text for a prompt, as JSON that cannot close the wrapper.

    `<` is written as a JSON escape, so no text inside can contain `</untrusted>`.
    """
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return f"<untrusted>\n{encoded}\n</untrusted>"
