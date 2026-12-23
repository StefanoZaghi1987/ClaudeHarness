"""The address of a repository: its canonical form and the form that git fetches."""
import os
import re
from typing import Optional

from .base import _UNUSABLE_RE, canonical_path

GITHUB_URL = 'https://github.com/%s'

_DRIVE_RE = re.compile(r'[A-Za-z]:[\\/]')
_SCHEME_RE = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*)://')
_SCP_RE = re.compile(r'[^/:@]+@[^/:]+:.+')
_HOST_PATH_RE = re.compile(r'[A-Za-z0-9.-]+(/.+)?')
_SHA_RE = re.compile(r'[0-9a-fA-F]{7,40}')


def _is_local(s: str) -> bool:
    """An absolute local path: /... everywhere; X:/..., X:\\... and \\\\... on Windows, where a
    backslash is a separator (on POSIX it is a file name character, and X: a directory)."""
    if os.name == 'nt':
        return s[:1] in ('/', '\\') or _DRIVE_RE.match(s) is not None
    return s[:1] == '/'


def _lower_host(authority: str) -> str:
    user, at, host = authority.rpartition('@')
    return user + '@' + host.lower() if at else authority.lower()


def _url(scheme: str, authority: str, path: str) -> Optional[str]:
    # git and ssh read a user or a host that starts with - as an option.
    if any(part.startswith('-') for part in authority.split('@')):
        return None
    path = path.rstrip('/')
    if path.endswith('.git'):
        path = path[:-4]
    return scheme + '://' + _lower_host(authority) + ('/' + path if path else '')


def canonical_url(s: str) -> Optional[str]:
    """§5.1 Canonical URL, the key and the recorded form of a repository: host/path becomes
    https://host/path, user@host:path becomes ssh://user@host/path, the scheme and the host are
    in lower case, a trailing / and .git go, and an absolute local path becomes its canonical real
    path. None for any other scheme and any other form, for a user or a host that starts with -, and
    for a character that no address can hold."""
    if _UNUSABLE_RE.search(s):
        return None
    if _is_local(s):
        real = canonical_path(s)    # a link can lead to a name that is not UTF-8
        return None if _UNUSABLE_RE.search(real) else real
    m = _SCHEME_RE.match(s)
    if m is not None:
        if m.group(1).lower() not in ('https', 'ssh'):
            return None
        authority, _, path = s[m.end():].partition('/')
        return _url(m.group(1).lower(), authority, path)
    if _SCP_RE.fullmatch(s):
        user, _, rest = s.partition('@')
        host, _, path = rest.partition(':')
        return _url('ssh', user + '@' + host, path)
    if _HOST_PATH_RE.fullmatch(s):
        host, _, path = s.partition('/')
        return _url('https', host, path)
    return None


def fetch_address(s: str) -> str:
    """P17: the URL as the manifest or the catalog writes it, with https:// added to a host/path
    form only, so an scp-like user@host:path keeps its home-relative path."""
    if not _is_local(s) and _SCHEME_RE.match(s) is None and _SCP_RE.fullmatch(s) is None \
            and _HOST_PATH_RE.fullmatch(s):
        return 'https://' + s
    return s


def _unsupported(s: str) -> str:
    """Why canonical_url() refuses s: the transport it names, or the address itself."""
    m = re.match(r'[A-Za-z][A-Za-z0-9+.-]*(?=://|:)', s)
    scheme = m.group(0).lower() if m else ''
    if scheme in ('https', 'ssh') or s.startswith('-') or _is_local(s) or _UNUSABLE_RE.search(s):
        return 'the address of the repository is not usable'
    return 'transport %s' % (scheme or 'unknown')
