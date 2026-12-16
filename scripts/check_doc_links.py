"""Check the links and the anchors of the Markdown files of the repository.

Every `*.md` file that git tracks is rendered to HTML with cmarkgfm, the parser of GitHub Flavored Markdown that
GitHub is built on and that PyPI renders a README with, and the links, headings and anchors are read from that HTML:
what is a link, a heading or code is what the renderer made one. Nothing here reads Markdown, nor HTML that somebody
wrote, and no connection is ever opened.

The check protects the files of this repository; it does not imitate GitHub. It takes the few ways to write a link or
an anchor that these files need and reports anything else, also what GitHub would make sense of. The rules:

1. Files are written in Markdown. The only raw HTML is `<a name="NAME"></a>`, with nothing inside and not in the text
   of a link, and `<!-- a comment -->`, with nothing after it on its line if the line starts with it, and nothing that
   ends it early for a browser (`<!-->`, `--!>`). NAME has only letters, numbers (such as `½` too), combining marks,
   `-` and `_`, and does not start with `user-content-`, which GitHub adds itself.
   No file starts with a line `---`: GitHub takes what follows for YAML and shows a table. Every heading has text that
   makes an anchor, in characters that the Unicode data of the Python that runs the check knows.
2. What a link or an image names exists, and it is written in one of these ways:
   - a relative link, `<path>`, `<path>#<anchor>` or `#<anchor>`, read from the directory of its file; `..` goes up.
     Not in a file under `.github/`: a template is not shown as a page of the repository.
   - an address of this repository. It is one when its host is `github.com`, `githubusercontent.com` or any host under
     these two, and `pypy-riley/idemptx` is in its path, whatever its scheme. Then it is letter for letter in one of
     these forms, with a `#<anchor>` if need be:
       https://github.com/pypy-riley/idemptx                              the README.md at the top
       https://github.com/pypy-riley/idemptx/blob/<ref>/<path>            a file
       https://github.com/pypy-riley/idemptx/tree/<ref>[/<path>]          a directory, or the top
       https://raw.githubusercontent.com/pypy-riley/idemptx/<ref>/<path>  a file; no #fragment
       https://github.com/pypy-riley/idemptx.git                          the address to clone; nothing after it
       https://github.com/pypy-riley/idemptx/<kind>[/<path>][?<query>]    <kind> is one of `ELSEWHERE`
     What is on `main` is looked up. Another <ref>, a tag, a commit or a branch, is not. `HEAD`, `refs`, `blob` and
     `tree` are none, in uppercase or lowercase, nor is `main` in any but lowercase, nor a name with a dot at its start
     or end, or two in a row. Only <kind> takes a `?`, with any <query> after it.
   - any other address: `http:`, `https:` or `//` and a host, or `mailto:` and an address without a `/`. It is not
     looked up, but one on the hosts above has no `.` or `..` in its path, which may lead to this repository.
   The host of an address, of another site too, has only ASCII letters, digits, `.` and `-`, since a browser makes
   github.com of `%67ithub.com` or of one with a fullwidth dot. An internationalized domain name is in its punycode
   form.
   Each name in the <path> and the <ref> of the first two has only ASCII letters, digits, `.`, `_` and `-`: no `%`, no
   `?`, no `./`, and no `/` at the start, at the end or twice. A file exists when git tracks it, in the same case, and
   it is in the working tree; a directory when such a file is in it. A #fragment, its percent-encoding undone, is an
   anchor of the Markdown file that the link names, or of the README.md of the directory; of any other file, lines
   (`#L3`, `#L3-L7`).
3. The text outside links and code has no `http://`, `https://`, `ftp://` or `www.` in it, in uppercase or lowercase:
   that is an address that the renderer made no link of, after a `[` that nothing closes for example, and GitHub may.
4. Every anchor in scripts/published_anchors.json is still an anchor of its file: other sites link to them. A section
   that moves keeps its anchor, as a heading or as an `<a name="..."></a>` with a link to where the section went. The
   list only grows, which is for people to see to: the check cannot tell that an anchor was taken out of it.
5. README.md has no relative link: PyPI shows it too, where such a link breaks.
6. Every README.<language>.md has the addresses of `docs/` on `main` that README.md has, each one letter for letter,
   in the same order, a link where README.md has a link and an image where it has an image.
7. A link of README.md that is only a `#fragment` names a heading: PyPI removes the `name` of an `<a name="...">`. A
   whole address may name one: it leads to GitHub, which keeps it, wherever the link is shown.

Known limits:

- What GitHub adds to GitHub Flavored Markdown, and these files do not use, is not looked at: footnotes, math, alerts
  (`> [!NOTE]`), `:emoji:` names and the like.
- An address of this repository on another site, such as a mirror, a CDN or an online editor, is not looked at.
- What another <ref> than `main` and what a <kind> has is not looked up.
- Text that a mistake kept from being a link (a missing bracket, a space before the parenthesis) is no link to check.
  Rule 3 notices it when it leaves an address in the text, rules 4 and 6 when it was something they count.
- Only Markdown is read: no comments in the code, YAML or pyproject.toml. What the text of a link says is not.

A problem is reported with the line where its paragraph, heading, list item or table cell starts, or that of the raw
HTML. Usage, from the root of the repository (needs cmarkgfm: `poetry install --with doc-links`):

    make check-links
    poetry run python scripts/check_doc_links.py --root <another checkout>
    poetry run python scripts/check_doc_links.py --anchors README.<language>.md

The last one checks nothing: it prints the anchors of a file, to add to scripts/published_anchors.json.
"""

import argparse
import json
import posixpath
import re
import subprocess
import sys
import unicodedata
import urllib.parse
from collections.abc import Iterable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple

import cmarkgfm
from cmarkgfm.cmark import Options

ROOT = Path(__file__).resolve().parent.parent
PUBLISHED_ANCHORS = Path(__file__).resolve().with_name('published_anchors.json')
SOURCE_NAME = 'README.md'
TRANSLATION_PREFIX, MARKDOWN_SUFFIX = 'README.', '.md'
TEMPLATES = '.github/'
DOCS = 'docs'
REPOSITORY, BRANCH = 'pypy-riley/idemptx', 'main'
ON_GITHUB, RAW = f'https://github.com/{REPOSITORY}', f'https://raw.githubusercontent.com/{REPOSITORY}'
# What follows the repository in its addresses that are accepted and not looked up. CONTRIBUTING.md lists them too.
ELSEWHERE = ('actions', 'commit', 'compare', 'issues', 'pull', 'pulls', 'releases', 'security', 'tags')
WRITTEN_OUT = ('http://', 'https://', 'ftp://', 'www.')  # what GitHub may make a link of, wherever it is in a text

# How an address of this repository is recognized, whatever else is in it: a host that is one of the two domains or is
# under one, and then the two names. A host, and a name, ends where a character follows that it cannot have.
OWNER, NAME = REPOSITORY.split('/')
GITHUB = re.compile(r'(?<![a-z0-9_-])github(?:usercontent)?\.com(?!\.?[a-z0-9_-])')
THIS_REPOSITORY = re.compile(rf'(?<![a-z0-9._-]){OWNER}[^a-z0-9._-]+{NAME}(?:\.git)?(?!\.?[a-z0-9_-])')
DOTS = re.compile(r'/\.\.?(?:/|\Z)')  # what comes after may be this repository too
HOST = re.compile(r'[a-z0-9.-]+')  # any other character is an error: a browser may make github.com of it

# The addresses that rule 2 takes, without their ?query and #fragment. None of these patterns reads Markdown.
PART = r'(?!\.\.?(?:/|\Z))[A-Za-z0-9._-]+'
PATH = rf'{PART}(?:/{PART})*'
REF = rf'{BRANCH}|(?!(?i:{BRANCH}|head|refs|blob|tree)(?:/|\Z))[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*'
RELATIVE = re.compile(rf'(?:{PART}|\.\.)(?:/(?:{PART}|\.\.))*')
FILE = re.compile(rf'(?:{re.escape(ON_GITHUB)}/blob|{re.escape(RAW)})/({REF})/({PATH})')
DIRECTORY = re.compile(rf'{re.escape(ON_GITHUB)}/tree/({REF})(?:/({PATH}))?')
NOT_LOOKED_UP = re.compile(rf'{re.escape(ON_GITHUB)}/(?:{"|".join(ELSEWHERE)})(?:/{PATH})?')
MAIL = re.compile(r'mailto:[^/]+', re.IGNORECASE)
LINES = re.compile(r'L([1-9][0-9]{0,8})(?:-L([1-9][0-9]{0,8}))?')
WHOLE_ADDRESS = f'{ON_GITHUB}/blob/{BRANCH}/<file> or {ON_GITHUB}/tree/{BRANCH}/<directory>'
NAMES_HAVE = 'each name has only ASCII letters, digits, ".", "_" and "-", without "%" or "?", and is not "."'
FROM_HERE = 'write the path from the directory of this file, without "/" or "./" before it (README.md, ../src)'
NO_SLASH = 'leave out the "/" at the end of the path'

# The renderer writes OMITTED for each piece of raw HTML unless it is told to keep it. ITEM is what it may stand for.
OMITTED = '<!-- raw HTML omitted -->'
ITEM = re.compile(r'<a name="([^"]*)"></a>|<!--(?!-?>)(?:(?!--!>).)*?-->', re.DOTALL)
ITEMS = re.compile(rf'[ \t]*(?:{ITEM.pattern})+(?:[ \t]*(?=\n))?', re.DOTALL)
TAG = re.compile(r'(?:<|&lt;)[^<>]*>')  # all that is read of other raw HTML, to show it in the message
DROPPED = re.compile(r'(href|src)="(?:javascript|vbscript|file|data):[^"\s]*"', re.IGNORECASE)
END = '\0'  # the renderer never writes one
OWN_PREFIX = 'user-content-'

HEADINGS = ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
# What GitHub keeps of a heading's text is what Ruby calls a word character: besides the categories below, the zero
# width joiners (inside some emoji) and the few symbols that Unicode lists as alphabetic (circled and squared letters).
WORD_CATEGORIES = ('Ll', 'Lm', 'Lo', 'Lt', 'Lu', 'Mc', 'Me', 'Mn', 'Nd', 'Nl', 'Pc')
JOINERS = '\u200c\u200d'
ALPHABETIC_SYMBOLS = (range(0x24B6, 0x24EA), range(0x1F130, 0x1F14A), range(0x1F150, 0x1F16A), range(0x1F170, 0x1F18A))


def slug(text: str) -> str:
    """Return the anchor GitHub makes from the text of a heading, before it numbers the ones that repeat."""
    # Each character on its own: GitHub's lowercase of a capital sigma is the same wherever it stands in a word.
    lowered = ''.join(character.lower() for character in text)
    return ''.join(character for character in lowered if _kept(character)).replace(' ', '-')


def _kept(character: str) -> bool:
    return (
        character in '- '
        or unicodedata.category(character) in WORD_CATEGORIES
        or character in JOINERS
        or any(ord(character) in symbols for symbols in ALPHABETIC_SYMBOLS)
    )


def render(markdown: str, options: int = 0) -> str:
    """Return the HTML of a Markdown text, then END, with the line of each block in `data-sourcepos`.

    The renderer writes no address with a scheme of DROPPED unless it keeps raw HTML: here it never does.
    """
    rendered: str = cmarkgfm.github_flavored_markdown_to_html(markdown, options | Options.CMARK_OPT_SOURCEPOS)
    return DROPPED.sub(r'\1=""', rendered) + END


def decoded(address: str) -> str:
    """Return an address as THIS_REPOSITORY and DOTS take it. No address is looked up in this form."""
    return urllib.parse.unquote(address).lower()


class Link(NamedTuple):
    line: int | None
    address: str
    image: bool

    def __str__(self) -> str:
        return f'the {"image" if self.image else "link"} "{self.address}"'


class Page(HTMLParser):
    """What a rendered Markdown file has: its links, in their order; its anchors, those of its headings (`headings`)
    and its `<a name>` (`names`), all of them in their order in `in_order`; and, in `problems`, what breaks rules 1
    and 3, each with its line.

    Only HTML that the renderer wrote itself is parsed. The file is rendered twice, and where the first HTML has
    OMITTED, the second has the raw HTML: it is ITEMS, or it is a problem and is not read.
    """

    def __init__(self, markdown: str) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[Link] = []
        self.headings: set[str] = set()
        self.names: set[str] = set()
        self.in_order: list[str] = []
        self.problems: list[tuple[int | None, str]] = []
        self._lines = markdown.split('\n')
        self._line: int | None = None
        self._open: list[str] = []  # the links and the code that are not closed yet
        self._heading: list[str] = []
        self._numbered: dict[str, int] = {}
        if self._lines[0].rstrip() == '---':
            self.problems.append(
                (1, 'starts with "---", which GitHub reads as YAML: start with a heading, or with ***.')
            )
        self._read(render(markdown), render(markdown, Options.CMARK_OPT_UNSAFE))
        self.close()

    def _read(self, rendered: str, kept: str) -> None:
        first, *rest = re.split(f'((?:{OMITTED})+)', rendered)
        self.feed(first)
        at = len(first)
        for omitted, piece in zip(rest[::2], rest[1::2]):
            items = ITEMS.match(kept, at)
            names = [item[1] for item in ITEM.finditer(items[0])] if items else []  # None for a comment
            # The renderer writes OMITTED for each of the two tags of an <a name>, and once for a comment.
            count = sum(1 if name is None else 2 for name in names)
            if items and omitted == OMITTED * count and kept.startswith(piece, items.end()):
                end = items.end()
                for name in names:
                    if name is not None:
                        self._name(name)
            else:
                tag = TAG.match(kept, at)
                end = kept.index(piece, tag.end() if tag else at)
                raw = kept[at:end].replace('&lt;', '<')
                self._raw_html(
                    raw,
                    'is raw HTML other than <a name="..."></a>, with nothing inside, and <!-- a comment -->, with '
                    'nothing after it on its line: '
                    + (
                        'write <a name="..."></a> for id="...".'
                        if raw.startswith('<a id=')
                        else 'write it in Markdown.'
                    ),
                )
            self.feed(piece)
            at = end + len(piece)

    @property
    def anchors(self) -> set[str]:
        return self.headings | self.names

    def _problem(self, message: str) -> None:
        self.problems.append((self._line, message))

    def _raw_html(self, raw: str, problem: str) -> None:
        # The HTML does not say where raw HTML is: look for its line from the block it is in, or the one before, on.
        first, *more = raw.strip().split('\n')
        start = self._line or 1
        lines = (number for number, line in enumerate(self._lines[start - 1 :], start) if first in line)
        shown = first[:60] + ('...' if more or first[60:] else '')
        self.problems.append((next(lines, self._line), f'{shown} {problem}'))

    def _name(self, name: str) -> None:
        raw = f'<a name="{name}"></a>'
        if 'a' in self._open:
            self._raw_html(raw, 'is in the text of a link, which it would end: put it before the link.')
        elif name.startswith(OWN_PREFIX):
            self._raw_html(raw, f'has a name that starts with {OWN_PREFIX}, which GitHub adds itself: leave that out.')
        elif not name or not all(each in '-_' or unicodedata.category(each)[0] in 'LMN' for each in name):
            self._raw_html(raw, 'has a name that is not made of letters, numbers, combining marks, "-" and "_" only.')
        else:
            self._add(self.names, name)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        position = attributes.get('data-sourcepos')
        if position:
            self._line = int(position.partition(':')[0])
        if tag in ('a', 'img'):
            address = attributes.get('href' if tag == 'a' else 'src') or ''
            self.links.append(Link(self._line, address, image=tag == 'img'))
        if tag in ('a', 'code', 'pre'):
            self._open.append(tag)
        elif tag in HEADINGS:
            self._heading = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ('a', 'code', 'pre'):
            self._open.pop()
        elif tag in HEADINGS:
            self._end_heading(''.join(self._heading))

    def handle_data(self, data: str) -> None:
        self._heading.append(data)
        for word in () if self._open else data.split():
            if any(start in word.lower() for start in WRITTEN_OUT):
                self._problem(
                    f'"{word}" has an address that did not become a link, and GitHub may still make one of it: write '
                    '[text](https://...) or <https://...>, or put it in backticks.'
                )

    def _end_heading(self, text: str) -> None:
        unknown = next((character for character in text if unicodedata.category(character) == 'Cn'), None)
        base = anchor = slug(text)
        if unknown:
            self._problem(
                f'the heading "{text}" has U+{ord(unknown):04X}, which the Unicode {unicodedata.unidata_version} data '
                'of this Python does not know: what anchor GitHub makes of it cannot be told, so leave it out.'
            )
        elif not base:
            self._problem(f'the heading "{text}" has no text that makes an anchor: add words to it.')
        else:
            while anchor in self._numbered:
                self._numbered[base] += 1
                anchor = f'{base}-{self._numbered[base]}'
            self._numbered[anchor] = 0
            self._add(self.headings, anchor)

    def _add(self, anchors: set[str], anchor: str) -> None:
        if anchor not in self.anchors:
            self.in_order.append(anchor)
        anchors.add(anchor)


class Refused(Exception):
    """Why a link is a problem: what follows the link in the message."""


class Target(NamedTuple):
    """What a link names in the repository: `path` from the top ('' is the top itself), a file or a directory, or either
    if `kind` is '', and its fragment, with its percent-encoding undone."""

    path: str
    fragment: str | None
    kind: str = ''


def target(address: str, source: str) -> Target | None:
    """Return what the link `address` of the file `source` names in the repository, or None for what is not looked up.

    Raises Refused if the address is not written in a way that rule 2 takes, or is one that `source` may not have.
    """
    if not address:
        raise Refused('is empty, or has a scheme that GitHub drops: write a path, #<anchor> or https://...')
    # Cut first, at the first `#` and then at the first `?`: every pattern is for what is left, the whole of it.
    before, has_fragment, after = address.partition('#')
    body, has_query, rest = before.partition('?')
    fragment, query = after if has_fragment else None, rest if has_query else None
    try:
        parts = urllib.parse.urlsplit(body)
        host = parts.hostname
    except ValueError as exc:
        raise Refused(f'has an address that cannot be read: {exc}.') from None
    if not parts.scheme and not body.startswith('//'):
        return _relative(body, query, fragment, source)
    # Then whether it is this repository, whatever its scheme, and only then whether it is another address to take.
    if GITHUB.search(parts.netloc.lower()):
        if THIS_REPOSITORY.search(decoded(body)):
            return _on_github(body, query, fragment)
        if DOTS.search(decoded(body)):
            raise Refused('has "." or ".." in its path, which may lead to this repository: write the path without.')
    if host and not HOST.fullmatch(host):
        raise Refused(
            'has a host with other characters than ASCII letters, digits, "." and "-": write it in ASCII, an '
            'internationalized domain name in its punycode form (xn--...).'
        )
    if MAIL.fullmatch(body) or (parts.scheme in ('', 'http', 'https') and host):
        return None
    raise Refused(
        'has another scheme than http:, https: and mailto:, or no host, or a "/" after mailto. Write '
        'https://<host>/... or mailto:<name>@<host>.'
    )


def _relative(path: str, query: str | None, fragment: str | None, source: str) -> Target:
    if source.startswith(TEMPLATES):
        raise Refused(f'is relative, but a template is not shown where its file is: write {WHOLE_ADDRESS}.')
    if source == SOURCE_NAME and (path or query is not None):
        raise Refused(f'is relative, and breaks on PyPI, which shows README.md too: write {WHOLE_ADDRESS}.')
    anchor = _anchor(fragment)
    if not path and query is None and anchor:
        return Target(source, anchor)
    if not RELATIVE.fullmatch(path) or query is not None:
        advice = [NAMES_HAVE]
        if path.endswith('/'):
            advice.insert(0, NO_SLASH)
        if path.startswith(('/', './')) or path == '.':
            advice.insert(0, FROM_HERE)
        raise Refused(f'is not a relative link in the standard form, <path> or <path>#<anchor>: {"; ".join(advice)}.')
    clean = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    if clean == '..' or clean.startswith('../'):
        raise Refused('leads out of the repository: to another site, write the whole address, https://...')
    return Target('' if clean == '.' else clean, anchor)


def _on_github(body: str, query: str | None, fragment: str | None) -> Target | None:
    """Return what an address of this repository names on `main`, or None if it is not looked up."""
    if body == f'{ON_GITHUB}.git' and query is None and fragment is None:
        return None
    anchor = _anchor(fragment)
    if NOT_LOOKED_UP.fullmatch(body) and query != '':
        return None
    if body == ON_GITHUB and query is None:
        return Target(SOURCE_NAME, anchor, 'file')  # the front page shows the README.md at the top
    file, directory = FILE.fullmatch(body), DIRECTORY.fullmatch(body)
    found = file or directory
    if not found or query is not None or (anchor is not None and body.startswith(RAW)):
        raise Refused(
            f'is not in a standard form of an address of this repository: {f"{NO_SLASH}; " if body[-1] == "/" else ""}'
            f'write {ON_GITHUB}, {WHOLE_ADDRESS}, or {RAW}/{BRANCH}/<file> without a #fragment; {NAMES_HAVE} or ".."; '
            f'a tag, a commit or a branch may stand for {BRANCH}. Others that are taken are {ON_GITHUB}.git, and '
            f'{ON_GITHUB}/ with {", ".join(ELSEWHERE)} after it.'
        )
    ref, path = found.groups()
    return Target(path or '', anchor, 'file' if file else 'directory') if ref == BRANCH else None


def _anchor(fragment: str | None) -> str | None:
    """Return a #fragment with its percent-encoding undone."""
    if fragment is None:
        return None
    try:
        anchor = urllib.parse.unquote(fragment, errors='strict')
    except UnicodeDecodeError:
        anchor = '%'
    if '%' in anchor:
        raise Refused('has a "%" in its #fragment that is not the percent-encoding of UTF-8: write the anchor itself.')
    if not anchor:
        raise Refused('has nothing after its "#": write #<anchor>, such as that of the first heading, or no "#".')
    return anchor


def tracked_files(root: Path) -> list[str]:
    """Return the files of `root` that git tracks, each as its path from `root` with `/`, as git spells it."""
    listed = subprocess.run(['git', 'ls-files', '-z'], cwd=root, capture_output=True, check=True).stdout
    return [name for name in listed.decode('utf-8', 'surrogateescape').split('\0') if name]


def with_directories(files: Iterable[str]) -> set[str]:
    """Return the paths of `files` and of the directories they are in, but the top."""
    return {name[:end] for name in files for end, character in enumerate(name + '/') if character == '/'}


class Checker:
    """Checks the Markdown files among `tracked`, the files of `root`, against the rules of this module.

    `problems` has what it found, and `links`, `checked` and `anchors` count the links it read, those among them that
    name something in the repository, and the anchors of the files.
    """

    def __init__(self, root: Path, tracked: Iterable[str], published: Mapping[str, Sequence[str]]) -> None:
        self.root = root
        tracked = set(tracked)
        self.files = {name for name in tracked if (root / name).is_file()}
        self.missing = tracked - self.files
        self.directories = {''} | (with_directories(self.files) - self.files)
        self.published = published
        self.markdown = sorted(name for name in self.files if name.endswith(MARKDOWN_SUFFIX))
        self.pages = {name: Page((root / name).read_text(encoding='utf-8-sig')) for name in self.markdown}
        self.docs_links: dict[str, list[Link]] = {name: [] for name in self.markdown}
        self.problems: list[str] = []
        self.links = sum(len(page.links) for page in self.pages.values())
        self.anchors = sum(len(page.anchors) for page in self.pages.values())
        self.checked = 0

    def run(self) -> list[str]:
        for name in sorted(self.missing):
            if name.endswith(MARKDOWN_SUFFIX):
                self.problem(name, None, 'git tracks this file, but it is not in the working tree, and is not checked.')
        for name, page in self.pages.items():
            for line, message in page.problems:
                self.problem(name, line, message)
            for link in page.links:
                try:
                    self.check_link(name, link)
                except Refused as reason:
                    self.problem(name, link.line, f'{link} {reason}')
        self.check_published_anchors()
        self.check_translated_docs_links()
        return self.problems

    def problem(self, name: str, line: int | None, message: str) -> None:
        self.problems.append(f'{name}:{line}: {message}' if line else f'{name}: {message}')

    def check_link(self, name: str, link: Link) -> None:
        """Raises Refused if the link of the file `name` is a problem."""
        found = target(link.address, name)
        if found is None:
            return
        self.checked += 1
        if link.address.startswith('https:') and f'{found.path}/'.startswith(f'{DOCS}/'):
            self.docs_links[name].append(link)
        self.check_exists(found)
        if found.fragment is None:
            return
        self.check_fragment(found.path, found.fragment)
        if name == SOURCE_NAME and link.address.startswith('#') and found.fragment not in self.pages[name].headings:
            raise Refused(
                'names an <a name="...">, which PyPI removes: a link of README.md that is only a #fragment names a '
                'heading.'
            )

    def check_exists(self, found: Target) -> None:
        path = found.path
        if path not in self.files and path not in self.directories:
            if path in with_directories(self.missing):
                raise Refused(f'names {path}, which git tracks, but which is not in the working tree: restore it.')
            raise Refused(
                f'names {path}, which is neither a file nor a directory that git tracks (the case of each letter '
                'counts).'
            )
        kind = 'file' if path in self.files else 'directory'
        if found.kind not in ('', kind):
            raise Refused(
                f'names a {found.kind}, but {path or "the top of the repository"} is a {kind}: the address of a file '
                f'has blob/{BRANCH} in it, the one of a directory has tree/{BRANCH}.'
            )

    def check_fragment(self, path: str, fragment: str) -> None:
        page_name = posixpath.join(path, SOURCE_NAME) if path in self.directories else path
        if page_name in self.pages:
            if fragment not in self.pages[page_name].anchors:
                raise Refused(f'names an anchor that {page_name} does not have: #{fragment}.')
            return
        if path in self.directories:
            raise Refused(
                f'names the anchor #{fragment} of {path or "the top"}, which has no {SOURCE_NAME} to have it.'
            )
        lines = LINES.fullmatch(fragment)
        if lines is None:
            raise Refused(
                f'has #{fragment}, but {path} is not a Markdown file: only a line or a range of lines of it can be '
                'named (#L3, #L3-L7).'
            )
        count = len((self.root / path).read_bytes().splitlines())
        if max(int(number) for number in lines.groups() if number) > count:
            raise Refused(f'names #{fragment}, but {path} has {count} lines.')

    def check_published_anchors(self) -> None:
        for name, anchors in self.published.items():
            if name in self.missing:
                continue  # a problem of its own already
            if name not in self.pages:
                self.problem(
                    name,
                    None,
                    f'{PUBLISHED_ANCHORS.name} lists its anchors, but it is not a Markdown file of the repository: '
                    'other sites link to it.',
                )
                continue
            for anchor in anchors:
                if anchor not in self.pages[name].anchors:
                    self.problem(
                        name,
                        None,
                        f'the anchor #{anchor} is gone, and links to it from other sites no longer find their '
                        f'section. Keep its heading, or put <a name="{anchor}"></a> before a link to where the '
                        'section is now.',
                    )

    def check_translated_docs_links(self) -> None:
        expected = self.docs_links.get(SOURCE_NAME)
        if expected is None:
            return
        for name, found in self.docs_links.items():
            if '/' in name or not name.startswith(TRANSLATION_PREFIX) or name == SOURCE_NAME:
                continue
            # Without the lines: the same address, as a link or as an image, at the same place in the order.
            if [link[1:] for link in found] == [link[1:] for link in expected]:
                continue
            at = next(
                (index for index, pair in enumerate(zip(found, expected)) if pair[0][1:] != pair[1][1:]),
                min(len(found), len(expected)),
            )
            here = str(found[at]) if at < len(found) else 'nothing'
            there = f'{expected[at]} (line {expected[at].line})' if at < len(expected) else 'nothing'
            self.problem(
                name,
                found[at].line if at < len(found) else None,
                f'its links to {DOCS}/ on {BRANCH} are not those of {SOURCE_NAME}, in the same order: it has '
                f'{len(found)} and {SOURCE_NAME} has {len(expected)}, and its number {at + 1} is {here} where '
                f'{SOURCE_NAME} has {there}.',
            )


def load_published(path: Path) -> dict[str, list[str]]:
    """Read the list of published anchors: an object with, for each file, the list of its anchors."""
    published = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(published, dict) or not all(
        isinstance(anchors, list) and all(isinstance(anchor, str) and anchor for anchor in anchors)
        for anchors in published.values()
    ):
        raise ValueError('it must be an object that gives each file the list of its anchors')
    return published


def as_json(anchors: Sequence[str]) -> str:
    """Return a list of anchors as it is written in the list of published anchors: what does not show is escaped."""
    text = json.dumps(list(anchors), ensure_ascii=False, indent=2)
    return ''.join(each if each == '\n' or _shows(each) else json.dumps(each)[1:-1] for each in text)


def _shows(character: str) -> bool:
    # A variation selector, which follows some emoji, is a mark that stays in an anchor.
    return character.isprintable() and 'VARIATION SELECTOR' not in unicodedata.name(character, '')


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description='Check the links and the anchors of the Markdown files.')
    parser.add_argument('--root', type=Path, default=root, help='the checkout to check (default: this repository)')
    parser.add_argument(
        '--anchors',
        metavar='FILE',
        type=Path,
        help=f'print the anchors of a Markdown file, as {PUBLISHED_ANCHORS.name} lists them, and check nothing',
    )
    args = parser.parse_args(argv)

    if args.anchors is not None:
        try:
            print(as_json(Page(args.anchors.read_text(encoding='utf-8-sig')).in_order))
        except (OSError, UnicodeDecodeError) as exc:
            print(f'error: cannot read {args.anchors}: {exc}', file=sys.stderr)
            return 2
        return 0
    try:
        tracked = tracked_files(args.root)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f'error: cannot list the files that git tracks in {args.root}: {exc}', file=sys.stderr)
        return 2
    try:
        published = load_published(PUBLISHED_ANCHORS)
    except (OSError, ValueError) as exc:
        print(f'error: cannot read {PUBLISHED_ANCHORS}: {exc}', file=sys.stderr)
        return 2
    checker = Checker(args.root, tracked, published)
    problems = checker.run()
    if problems:
        for problem in problems:
            print(f'error: {problem}', file=sys.stderr)
        print(f'\n{len(problems)} problem(s) with the links and the anchors of the documentation.', file=sys.stderr)
        return 1
    print(
        f'{len(checker.markdown)} Markdown files: {checker.links} links, {checker.checked} of them to this repository '
        f'and checked; {checker.anchors} anchors, {sum(len(anchors) for anchors in published.values())} of them '
        'published and still there.'
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
