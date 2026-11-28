"""Turn what a user pastes into an owner and repository name. Nothing here uses the network."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_LENGTH = 500

_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_NAME = re.compile(r"(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}")
# Whitespace and control characters, which `urlsplit` would silently drop, and backslashes,
# which browsers and parsers disagree about.
_FORBIDDEN = re.compile(r"[\s\x00-\x1f\x7f\\]")

_HINT = "enter owner/repo or an https://github.com/owner/repo link"


# The pasted text does not name a GitHub repository.
class InvalidRepoRef(ValueError):
    pass


# A repository's owner and name.
@dataclass(frozen=True)
class RepoRef:
    owner: str
    repo: str


def parse_repo_ref(text: str) -> RepoRef:
    """Parse `owner/repo` or a github.com link. Extra path after the repo is ignored.

    The names are returned in lower case, since GitHub ignores case.
    """
    text = text.strip()
    if not text or len(text) > MAX_LENGTH or _FORBIDDEN.search(text):
        raise InvalidRepoRef(f"Not a repository: {_HINT}")
    if "://" in text:
        segments = _link_segments(text)
    else:
        segments = text.removesuffix("/").split("/")
        if len(segments) != 2:
            raise InvalidRepoRef(f"Not a repository: {_HINT}")
    owner, name = segments[0], segments[1]
    if name.lower().endswith(".git"):
        name = name[: -len(".git")]
    if not _OWNER.fullmatch(owner):
        raise InvalidRepoRef("Invalid repository owner")
    if not _NAME.fullmatch(name):
        raise InvalidRepoRef("Invalid repository name")
    return RepoRef(owner.lower(), name.lower())


# Check that a link is really github.com and return its path parts.
def _link_segments(link: str) -> list[str]:
    try:
        parts = urlsplit(link)
    except ValueError as error:
        raise InvalidRepoRef(f"Not a valid link: {_HINT}") from error
    # The whole authority must be exactly the host: no credentials, port or look-alike domain.
    if parts.scheme != "https" or parts.netloc.lower() != "github.com":
        raise InvalidRepoRef(f"Only https://github.com links are accepted: {_HINT}")
    if parts.query:
        raise InvalidRepoRef(f"Remove the query string (the part after `?`): {_HINT}")
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2:
        raise InvalidRepoRef(f"The link does not name a repository: {_HINT}")
    return segments
