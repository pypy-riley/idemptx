"""Tests of scripts/check_doc_links.py, on small trees of Markdown files.

They need cmarkgfm, which `make install` leaves out (`poetry install --with doc-links`). Without it they are skipped,
unless IDEMPTX_REQUIRE_CMARKGFM=1, which the Lint job of CI sets, makes that an error.
"""

import importlib.util
import json
import os
import subprocess
import unicodedata
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'check_doc_links.py'
if importlib.util.find_spec('cmarkgfm') is None and os.environ.get('IDEMPTX_REQUIRE_CMARKGFM', '') in ('', '0'):
    pytest.skip('cmarkgfm is not installed: poetry install --with doc-links', allow_module_level=True)
_spec = importlib.util.spec_from_file_location('check_doc_links', SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

REPOSITORY = 'https://github.com/pypy-riley/idemptx'
MAIN = f'{REPOSITORY}/blob/main'
RAW = 'https://raw.githubusercontent.com/pypy-riley/idemptx/main'
UNTRACKED = 'which is neither a file nor a directory that git tracks (the case of each letter counts).'

# The files around the one a test writes: what its links can name.
TREE = {
    'README.md': '# Project\n\n## Usage\n\n<a name="old"></a>Moved.\n',
    'docs/README.md': '# Documentation\n\n## Pages\n',
    'docs/guide.md': '# Guide\n\n## Öffnen 開く\n',
    'src/app.py': 'one\ntwo\nthree\n',
}


def problems(root: Path, files: dict[str, str], published=None, untracked=()) -> list[str]:
    """Write `files` under `root` and return what the check finds, with all of them tracked but `untracked`."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding='utf-8')
    return checker.Checker(root, [name for name in files if name not in untracked], published or {}).run()


def page_problems(root: Path, markdown: str, name: str = 'docs/page.md') -> list[str]:
    return problems(root, {**TREE, name: markdown})


def page(markdown: str):
    return checker.Page(markdown)


def addresses(markdown: str) -> list[str]:
    return [link.address for link in page(markdown).links]


# --- The anchor of a heading. Each expected anchor is the one GitHub gave that heading when it rendered it.


@pytest.mark.parametrize(
    ('text', 'anchor'),
    [
        ('🧹 idemptx', '-idemptx'),
        ('⚠\N{VARIATION SELECTOR-16}Limitations', '\N{VARIATION SELECTOR-16}limitations'),
        ('⚠\N{VARIATION SELECTOR-16} Limitations', '\N{VARIATION SELECTOR-16}-limitations'),
        ('Choosing key_ttl', 'choosing-key_ttl'),
        ('With @idempotent', 'with-idempotent'),
        ('Spaces   inside', 'spaces---inside'),
        ('v1.2+3/4 (x) [y] {z} a.b,c;d:e!f?g', 'v1234-x-y-z-abcdefg'),
        ("it's a 'test'", 'its-a-test'),
        ('--a--b-', '--a--b-'),
        ('100% a%20b', '100-a20b'),
        ('a & b < c', 'a--b--c'),
        ('Tab\there', 'tabhere'),
        ('Multi line\nsetext heading', 'multi-linesetext-heading'),
        ('中文 標題（全形）、標點。', '中文-標題全形標點'),  # noqa: RUF001
        ('キーの分離（スコープ）', 'キーの分離スコープ'),  # noqa: RUF001
        ('한국어 제목', '한국어-제목'),
        ('Änderungen für Größe', 'änderungen-für-größe'),
        ('¿Qué hace? ¡Ya!', 'qué-hace-ya'),
        # Numbers that are not decimal digits go (½, ², ①); letter numbers (Ⅳ), circled letters (Ⓐ) and
        # connector punctuation (the undertie, the fullwidth low line) stay; no dash but the hyphen-minus does.
        (
            'Café déjà_vu ½ ² Ⅳ ① Ⓐ ‿ \N{FULLWIDTH LOW LINE} ' 'x\N{NON-BREAKING HYPHEN}y a\N{EN DASH}b a\N{EM DASH}b',
            'café-déjà_vu---ⅳ--ⓐ-‿-\N{FULLWIDTH LOW LINE}-xy-ab-ab',
        ),
        ('a\N{NO-BREAK SPACE}b', 'ab'),
        ('a\N{IDEOGRAPHIC SPACE}b', 'ab'),
        ('a・b', 'ab'),
        ('aーb', 'aーb'),
        ('a🇹🇼b', 'ab'),
        ('a👍🏽b', 'ab'),
        ('a\N{ZERO WIDTH JOINER}b', 'a\N{ZERO WIDTH JOINER}b'),
        ('a👨\N{ZERO WIDTH JOINER}👩\N{ZERO WIDTH JOINER}👧b', 'a\N{ZERO WIDTH JOINER}\N{ZERO WIDTH JOINER}b'),
        (
            'a1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP}b',
            'a1\N{VARIATION SELECTOR-16}\N{COMBINING ENCLOSING KEYCAP}b',
        ),
        # Each letter in lowercase on its own: no final sigma, and a dotted capital I becomes two characters.
        ('ΟΔΟΣ', 'οδοσ'),
        ('aİb', 'ai\N{COMBINING DOT ABOVE}b'),
    ],
)
def test_the_anchor_of_a_heading_is_the_one_github_makes(text, anchor):
    assert checker.slug(text) == anchor


def test_headings_that_repeat_an_anchor_are_numbered_up_to_the_first_new_one():
    # GitHub: notes, notes-1, notes-2, notes-3, notes-4.
    found = page('## Notes\n\n## Notes-1\n\n## Notes\n\n## notes\n\n## Notes\n')

    assert found.headings == {'notes', 'notes-1', 'notes-2', 'notes-3', 'notes-4'}


def test_the_anchor_comes_from_the_text_of_the_heading_as_rendered():
    found = page(
        '# 🧹 Title `code` [link](x.md) ![img alt](i.png) &amp; :tada:\n\n'
        '## *emph* _under_ **bold** ~~strike~~ a_b_c\n\n'
        '## [See](https://example.org/(abc)/post)\n\n'
        '## Trailing hashes ##\n\n'
        '## Choosing `key_ttl`\n\n'
        '## <a name="named"></a>Named\n\n'
        '## Commented <!-- here -->\n\n'
        '## Q&ampA &amp; B\n'
    )

    assert found.headings == {
        '-title-code-link---tada',
        'emph-under-bold-strike-a_b_c',
        'see',
        'trailing-hashes',
        'choosing-key_ttl',
        'named',
        'commented-',
        'qampa--b',
    }


@pytest.mark.parametrize(
    'heading',
    [
        '## ![logo](https://example.org/logo.svg)',
        '## \N{PARTY POPPER}',
        '## \N{PARTY POPPER}\N{PARTY POPPER}',
        '## ...',
        '##',
        '## &nbsp;',
        '## <a name="old"></a>',
    ],
)
def test_a_heading_without_text_that_makes_an_anchor_is_a_problem(tmp_path, heading):
    # GitHub counts some of them for the numbers of the headings that follow, and not others.
    found = page_problems(tmp_path, f'# Page\n\n{heading}\n\n## Last\n')

    assert len(found) == 1
    assert found[0].startswith('docs/page.md:3: the heading "')
    assert found[0].endswith('" has no text that makes an anchor: add words to it.')


def test_some_emoji_alone_make_an_anchor_as_they_do_on_github():
    # A zero width joiner, a variation selector and a squared letter stay.
    family = '\N{MAN}\N{ZERO WIDTH JOINER}\N{GIRL}'
    found = page(f'## {family}\n\n## \N{WARNING SIGN}\N{VARIATION SELECTOR-16}\n\n## {chr(0x1F170)}\n')

    assert found.problems == []
    assert found.in_order == ['\N{ZERO WIDTH JOINER}', '\N{VARIATION SELECTOR-16}', chr(0x1F170)]


def test_the_number_of_a_heading_after_an_image_alone_is_not_worked_out(tmp_path):
    # GitHub gives the second heading the anchor #-1.
    markdown = '## ![logo](https://example.org/logo.svg)\n\n## \N{PARTY POPPER}\n\n[go](#-1)\n'

    assert [problem.split(' ')[0] for problem in page_problems(tmp_path, markdown)] == [
        'docs/page.md:1:',
        'docs/page.md:3:',
        'docs/page.md:5:',
    ]


def test_an_image_or_emoji_beside_text_in_a_heading_is_fine(tmp_path):
    markdown = '# \N{BROOM} Page\n\n## ![logo](https://example.org/logo.svg) Logo\n\n[page](#-page) [logo](#-logo)\n'

    assert page_problems(tmp_path, markdown) == []


def test_a_character_that_this_python_does_not_know_is_a_problem_in_a_heading(tmp_path):
    unknown = chr(0x10FFFF)  # no version of Unicode will ever assign it

    found = page_problems(tmp_path, f'## A{unknown}\n\n[go](#a) [go](#a{unknown})\n')

    assert len(found) == 3
    assert found[0].startswith(f'docs/page.md:1: the heading "A{unknown}" has U+10FFFF, which the Unicode ')
    assert found[1] == 'docs/page.md:3: the link "#a" names an anchor that docs/page.md does not have: #a.'


@pytest.mark.parametrize(('character', 'since'), [('\U0002ebf0', (15, 1)), ('\u1c89', (16, 0))])
def test_a_letter_that_a_later_unicode_added_is_a_problem_until_python_knows_it(tmp_path, character, since):
    known = tuple(int(number) for number in unicodedata.unidata_version.split('.')[:2]) >= since
    markdown = f'## A{character}\n\n[go](#a{character.lower()})\n'

    assert (page_problems(tmp_path, markdown) == []) == known
    # An anchor without the letter, which an older Python would make, is never taken for that of the heading.
    assert page_problems(tmp_path, markdown.replace(f'#a{character.lower()}', '#a')) != []


@pytest.mark.parametrize(
    'markdown',
    [
        '## Sample\n',
        '  ## Sample\n',
        'Sample\n------\n',
        '> ## Sample\n',
        '- ## Sample\n',
    ],
)
def test_what_the_renderer_makes_a_heading_has_an_anchor(markdown):
    assert page(markdown).headings == {'sample'}


@pytest.mark.parametrize(
    'markdown',
    [
        'Text.\n\n    ## Sample\n',
        '\t## Sample\n',
        '```\n## Sample\n```\n',
        '~~~markdown\n## Sample\n~~~\n',
        '<!-- ## Sample -->\n',
        '<!--\n\n## Sample\n\n-->\n',
        '##Sample\n',
        '\\## Sample\n',
        '`## Sample`\n',
        'Text\n## Sample in a paragraph is still a heading, so this has another text\n',
    ],
)
def test_what_the_renderer_makes_code_a_comment_or_text_has_no_anchor(markdown):
    assert 'sample' not in page(markdown).headings


@pytest.mark.parametrize('start', ['---\ntitle: Example\n---\n', '---  \nlayout: page\ntitle: About\n---\n', '---\n'])
def test_a_file_that_starts_with_three_hyphens_is_a_problem(tmp_path, start):
    # GitHub shows YAML as a table, and the renderer makes a heading of it.
    assert page_problems(tmp_path, f'{start}\n# Page\n')[0] == (
        'docs/page.md:1: starts with "---", which GitHub reads as YAML: start with a heading, or with ***.'
    )
    assert page_problems(tmp_path, '# Page\n\n---\n\nText.\n') == []


# --- Raw HTML: an <a name="..."></a> or a comment, and nothing else.


def test_a_name_is_an_anchor_wherever_the_renderer_keeps_it():
    found = page(
        '<a name="alone"></a>\n\n- <a name="item"></a>[link](a.md)\n\n> <a name="one"></a><a name="two"></a>Text\n'
        '<a name="three"></a>\n\n| A |\n|---|\n| <a name="cell"></a>x |\n\n## <a name="Heading-1_a"></a>Title\n\n'
        '<a name="範例"></a> <a name="é²½Ⅳ"></a> <a name="\N{VARIATION SELECTOR-16}grenzen"></a>\n\n'
        '<!-- <a name="commented"></a> --> \n\n    <a name="indented"></a>\n\n`<a name="code"></a>`\n\n'
        '```html\n<a name="fenced"></a>\n```\n\n\\<a name="escaped"></a\\>\n\n![<a name="alt"></a>](i.png)\n'
    )

    assert found.in_order == [
        'alone',
        'item',
        'one',
        'two',
        'three',
        'cell',
        'Heading-1_a',
        'title',
        '範例',
        'é²½Ⅳ',
        '\N{VARIATION SELECTOR-16}grenzen',
    ]
    assert found.headings == {'title'}
    assert [link.address for link in found.links] == ['a.md', 'i.png']


@pytest.mark.parametrize(
    'comment',
    [
        '<!-- one -- dash -->',
        '<!---->',
        '<!--\ntwo\n\n# Lines\n\n[gone](gone.md)\n-->',
        '  <!-- indented -->  ',
        '- item\n\n   <!-- in a list -->\n   more',
        '> <!-- in\n> a quote -->\n> Text',
        'Text <!-- one --><!-- two --> text',
        '<!-- open <!-- again -->',
        '<!-- <div> <script> &#127; <!DOCTYPE html> -->',
        f'<!-- {MAIN}/docs/gone.md -->',
        '[a <!-- b --> c](guide.md)',
        '<!-- raw HTML omitted -->',
    ],
)
def test_a_comment_is_not_read(tmp_path, comment):
    found = page_problems(tmp_path, f'# Page\n\n{comment}\n\n<a name="after"></a>[x](#after)\n')

    assert found == []


RAW_HTML = (
    'is raw HTML other than <a name="..."></a>, with nothing inside, and <!-- a comment -->, with nothing after it on '
    'its line: '
)
OTHER_HTML = f'{RAW_HTML}write it in Markdown.'


@pytest.mark.parametrize(
    'markdown',
    [
        # What these make is not the same for GitHub, a browser and a parser of HTML, or takes knowing HTML to tell.
        '<div>Text</div>',
        '<details>\n<summary>More</summary>\n\nText',
        '<h2>Guide</h2>',
        '<h2>Q&ampA</h2>',
        '<h3>Log&copyging</h3>',
        '<h3>Log&#138;ging</h3>',
        '<div><h2>Guide</div>more</h2>',
        '<div><h2/>Heading</h2></div>',
        '<br>',
        '<img src="logo.png">',
        '<a href="guide.md">guide</a>',
        '<a href="README.md&#9;">guide</a>',
        '<a href="guide.md\n">guide</a>',
        "<a name='old'></a>Text",
        '<a name=old></a>Text',
        '<A NAME="old"></A>Text',
        '<a name="old" href="guide.md"></a>Text',
        '<a name="old"/>Text',
        '<a name="old">Text',
        '<a name="old">Text</a>',
        '<a name="old"> </a>Text',
        '<a name="old"><!-- x --></a>Text',
        '<a name="old">\n\nText',
        '<select><a name="old"></a></select>',
        '<picture>\n\n### Logging\n\n[x](#logging)',
        '<table><tr><td>A</td></tr><a href="guide.md">B</a></table>',
        f'<div><code>x</div><div>{MAIN}/gone.md</div></code>',
        f'<div><code/> {MAIN}/gone.md</code></div>',
        '<div>https://github.com:443/pypy-riley/idemptx/blob/main/gone.md</div>',
        '<script>x</script>',
        '<title>',
        '<?php > ?>',
        '<![CDATA[ > ]]>',
        '<!DOCTYPE html>',
        # A line that starts with a comment is raw HTML to its end.
        '<!-- a --> text',
        '<!-- a --><!-- b -->',
        '<!-- a\n\nb --> ## Title',
        f'<!-- a --> {MAIN}/docs/gone.md',
        # A browser ends these before the `-->`, or never.
        '<!-- open',
        '<!--> a -->',
        '<!---> a -->',
        '<!-- a --!> b -->',
    ],
)
def test_any_other_raw_html_is_a_problem(tmp_path, markdown):
    found = page_problems(tmp_path, f'# Page\n\nText.\n\n{markdown}\n')

    # Nothing in the raw HTML is read, and a closing tag that is on its own is one more.
    assert found[0].startswith('docs/page.md:5: <')
    assert all(problem.endswith(OTHER_HTML) for problem in found)


@pytest.mark.parametrize(
    ('markdown', 'shown'),
    [
        ('A <a href="guide.md">guide</a>', ['<a href="guide.md">', '</a>']),
        ("<a name='old'></a> b", ["<a name='old'></a>"]),
        ('<details>\n<summary>More</summary>\n\nText', ['<details>...']),
        ('<div\nText', ['<div...']),
        ('a <title> b', ['<title>']),
        (f'<p>{"x" * 60}</p>', [f'<p>{"x" * 57}...']),
    ],
)
def test_the_problem_shows_the_start_of_the_raw_html(tmp_path, markdown, shown):
    assert page_problems(tmp_path, markdown) == [f'docs/page.md:1: {each} {OTHER_HTML}' for each in shown]


@pytest.mark.parametrize('markdown', ['<a id="old"></a>', '<a id="old"></a>Text', '## <a id="old"></a>Title'])
def test_the_problem_with_an_id_says_to_write_a_name(tmp_path, markdown):
    assert page_problems(tmp_path, f'# Page\n\n{markdown}\n') == [
        f'docs/page.md:3: <a id="old"></a> {RAW_HTML}write <a name="..."></a> for id="...".'
    ]


def test_what_follows_other_raw_html_is_still_read(tmp_path):
    markdown = (
        '# Page\n\n<div>\n\n<a name="one"></a>[gone](gone.md) <b>bold</b> <a name="two"></a>\n\n</div>\n\n'
        '## Last\n\n[one](#one) [two](#two) [last](#last)\n'
    )

    assert page_problems(tmp_path, markdown) == [
        f'docs/page.md:3: <div> {OTHER_HTML}',
        f'docs/page.md:5: <b> {OTHER_HTML}',
        f'docs/page.md:5: </b> {OTHER_HTML}',
        f'docs/page.md:7: </div> {OTHER_HTML}',
        f'docs/page.md:5: the link "gone.md" names docs/gone.md, {UNTRACKED}',
    ]


@pytest.mark.parametrize(
    'name',
    [
        '',
        'a b',
        'old ',
        'a+b',
        'a.b',
        'a\\b',
        '#old',
        'x&ampy',
        'x&#128;',
        'x&#0;',
        'x&#xD800;',
        'a&#9;b',
        'a&nbsp;b',
        'x\N{EURO SIGN}',
        'x\N{ZERO WIDTH JOINER}',
        'x\N{PARTY POPPER}',
        f'x{chr(0x378)}',
    ],
)
def test_a_name_has_letters_numbers_marks_hyphens_and_underscores_only(tmp_path, name):
    found = page_problems(tmp_path, f'# Page\n\n<a name="{name}"></a>Text.\n')

    assert found == [
        f'docs/page.md:3: <a name="{name}"></a> has a name that is not made of letters, numbers, combining marks, "-" '
        'and "_" only.'
    ]


@pytest.mark.parametrize('name', ['user-content-example', 'user-content-'])
def test_a_name_with_the_prefix_that_github_adds_is_a_problem(tmp_path, name):
    markdown = f'# Page\n\n<a name="{name}"></a>Text.\n'

    assert page_problems(tmp_path, markdown) == [
        f'docs/page.md:3: <a name="{name}"></a> has a name that starts with user-content-, which GitHub adds itself: '
        'leave that out.'
    ]
    # In the text of a heading, it is text like any other.
    assert page('## user-content-example\n').headings == {'user-content-example'}


def test_a_name_in_the_text_of_a_link_is_a_problem(tmp_path):
    found = page_problems(tmp_path, '# Page\n\n[the <a name="old"></a> guide](guide.md)\n')

    assert found == [
        'docs/page.md:3: <a name="old"></a> is in the text of a link, which it would end: put it before the link.'
    ]


# --- What is a link.


def test_links_are_read_wherever_the_renderer_makes_one_in_their_order():
    found = addresses(
        '[inline](a.md) [titled](b.md "see here") [single](c.md \'see here\') [angle](<d e.md>)\n'
        '[reference][ref] [collapsed][] [shortcut] <https://example.com/auto> https://example.com/bare\n'
        'www.example.com ![image](i.png)\n\n'
        '> In a quote: [quoted].\n>\n> [quoted]: quoted.md\n\n'
        '- In a list: [item](item.md)\n\n'
        '| A | B |\n|---|---|\n| [cell](cell.md) | `x` |\nno pipe | [second](second.md)\n\n'
        '[ref]: ref.md "see here"\n[collapsed]: collapsed.md\n[shortcut]: <shortcut.md>\n'
    )

    assert found == [
        'a.md',
        'b.md',
        'c.md',
        'd%20e.md',
        'ref.md',
        'collapsed.md',
        'shortcut.md',
        'https://example.com/auto',
        'https://example.com/bare',
        'http://www.example.com',
        'i.png',
        'quoted.md',
        'item.md',
        'cell.md',
        'second.md',
    ]


@pytest.mark.parametrize(
    'markdown',
    [
        'Text.\n\n    [code](gone.md)\n',
        '\t[code](gone.md)\n',
        '```\n[code](gone.md)\n```\n',
        '> ```\n> [code](gone.md)\n> ```\n',
        'Inline `[code](gone.md)` and ``<a href="gone.md">``.\n',
        '<!-- [comment](gone.md) -->\n',
        '<!--\n[comment](gone.md)\n-->\n',
        '\\[escaped](gone.md)\n',
        '[unused]: gone.md\n',
        'An [undefined] reference and [another][undefined].\n',
    ],
)
def test_code_comments_and_text_have_no_links(tmp_path, markdown):
    assert addresses(markdown) == []
    assert page_problems(tmp_path, markdown) == []


def test_an_image_is_a_link_that_is_told_from_one():
    found = page('[text](a.md) ![alt](b.png) [![badge](c.svg)](d.md)\n').links

    assert [(link.address, link.image) for link in found] == [
        ('a.md', False),
        ('b.png', True),
        ('d.md', False),
        ('c.svg', True),
    ]


def test_a_problem_names_its_file_and_the_line_where_its_block_starts(tmp_path):
    found = page_problems(
        tmp_path,
        '# Page\n\nA paragraph\nwith [a](a.md).\n\n- item\n- [b](b.md)\n\n| A |\n|---|\n| [c](c.md) |\n\n## [e](e.md)\n',
    )

    assert [problem.split(' ')[0] for problem in found] == [
        'docs/page.md:3:',
        'docs/page.md:7:',
        'docs/page.md:11:',
        'docs/page.md:13:',
    ]
    assert found[0] == f'docs/page.md:3: the link "a.md" names docs/a.md, {UNTRACKED}'


def test_a_problem_with_raw_html_names_its_own_line(tmp_path):
    markdown = '<div>\n\n# Page\n\n```\n<hr>\n```\n\nOne\ntwo<br>\n\nThree\n\n<hr>\n\n- four\n  five <i>\n'

    assert [problem.split(' ')[0] for problem in page_problems(tmp_path, markdown)] == [
        'docs/page.md:1:',
        'docs/page.md:10:',
        'docs/page.md:14:',
        'docs/page.md:17:',
    ]


# --- What a link names exists, and the link is written in one of the standard ways.


@pytest.mark.parametrize(
    'link',
    [
        'guide.md',
        'guide.md#guide',
        'guide.md#öffnen-開く',
        'guide.md#%C3%B6ffnen-%E9%96%8B%E3%81%8F',
        'guide.md#%c3%b6ffnen-開く',
        '../README.md',
        '../README.md#old',
        '../src',
        '../docs#pages',
        '../docs/../src/app.py',
        '..',
        '..#usage',
        '#local-section',
        '#named',
        '../src/app.py#L3',
        '../src/app.py#L1-L3',
        f'{REPOSITORY}',
        f'{REPOSITORY}#usage',
        f'{REPOSITORY}#old',
        f'{MAIN}/docs/guide.md',
        f'{MAIN}/docs/guide.md#öffnen-開く',
        f'{MAIN}/src/app.py#L2-L3',
        f'{REPOSITORY}/tree/main',
        f'{REPOSITORY}/tree/main#old',
        f'{REPOSITORY}/tree/main/docs',
        f'{REPOSITORY}/tree/main/docs#pages',
        f'{RAW}/src/app.py',
    ],
)
def test_a_link_to_what_exists_is_fine(tmp_path, link):
    markdown = f'# Page\n\n## Local section\n\n<a name="named"></a>[text]({link}) ![image]({link})\n'

    assert page_problems(tmp_path, markdown) == []


@pytest.mark.parametrize(
    ('link', 'reason'),
    [
        ('gone.md', f'names docs/gone.md, {UNTRACKED}'),
        ('Guide.md', f'names docs/Guide.md, {UNTRACKED}'),
        ('../Docs/guide.md', f'names Docs/guide.md, {UNTRACKED}'),
        ('README.MD', f'names docs/README.MD, {UNTRACKED}'),
        ('../../outside.md', 'leads out of the repository: to another site, write the whole address, https://...'),
        ('../..', 'leads out of the repository: to another site, write the whole address, https://...'),
        ('guide.md#nope', 'names an anchor that docs/guide.md does not have: #nope.'),
        ('guide.md#Guide', 'names an anchor that docs/guide.md does not have: #Guide.'),
        ('guide.md#%C3%96ffnen-%E9%96%8B%E3%81%8F', 'names an anchor that docs/guide.md does not have: #Öffnen-開く.'),
        ('guide.md#L1', 'names an anchor that docs/guide.md does not have: #L1.'),
        ('#nope', 'names an anchor that docs/page.md does not have: #nope.'),
        ('..#nope', 'names an anchor that README.md does not have: #nope.'),
        ('../src#usage', 'names the anchor #usage of src, which has no README.md to have it.'),
        ('../src/app.py#L4', 'names #L4, but src/app.py has 3 lines.'),
        ('../src/app.py#L2-L9', 'names #L2-L9, but src/app.py has 3 lines.'),
        ('../src/app.py#L0', 'has #L0, but src/app.py is not a Markdown file: only a line or a range of lines'),
        ('../src/app.py#main', 'has #main, but src/app.py is not a Markdown file: only a line or a range of lines'),
        ('../src/app.py#L1-3', 'can be named (#L3, #L3-L7).'),
        ('../src/app.py#L' + '9' * 5000, 'can be named (#L3, #L3-L7).'),
        (f'{MAIN}/docs/gone.md', f'names docs/gone.md, {UNTRACKED}'),
        (f'{MAIN}/docs/Guide.md', f'names docs/Guide.md, {UNTRACKED}'),
        (f'{MAIN}/docs/guide.md#nope', 'names an anchor that docs/guide.md does not have: #nope.'),
        (f'{MAIN}/docs', 'names a file, but docs is a directory'),
        (f'{MAIN}/src/app.py#L9', 'names #L9, but src/app.py has 3 lines.'),
        (f'{REPOSITORY}/tree/main/gone', f'names gone, {UNTRACKED}'),
        (f'{REPOSITORY}/tree/main/docs/guide.md', 'names a directory, but docs/guide.md is a file'),
        (f'{REPOSITORY}/tree/main/docs#nope', 'names an anchor that docs/README.md does not have: #nope.'),
        (f'{REPOSITORY}/tree/main/src#usage', 'names the anchor #usage of src, which has no README.md to have it.'),
        (f'{REPOSITORY}#nope', 'names an anchor that README.md does not have: #nope.'),
        (f'{RAW}/src/gone.py', f'names src/gone.py, {UNTRACKED}'),
        (f'{RAW}/src', 'names a file, but src is a directory'),
    ],
)
def test_a_link_to_what_does_not_exist_is_a_problem(tmp_path, link, reason):
    assert_refused(tmp_path, link, reason)


def assert_refused(root: Path, link: str, reason: str) -> None:
    found = page_problems(root, f'# Page\n\nText with [text](<{link}>).\n')

    assert len(found) == 1
    assert found[0].startswith('docs/page.md:3: the link "')
    assert reason in found[0]


NAMES = 'each name has only ASCII letters, digits, ".", "_" and "-", without "%" or "?", and is not "."'
NOT_RELATIVE = 'is not a relative link in the standard form, <path> or <path>#<anchor>: '
FROM_HERE = 'write the path from the directory of this file, without "/" or "./" before it (README.md, ../src); '
NO_SLASH = 'leave out the "/" at the end of the path; '


@pytest.mark.parametrize(
    ('link', 'advice'),
    [
        ('./guide.md', FROM_HERE),
        ('./#pages', FROM_HERE + NO_SLASH),
        ('./', FROM_HERE + NO_SLASH),
        ('.', FROM_HERE),
        ('/README.md', FROM_HERE),
        ('/docs/guide.md#guide', FROM_HERE),
        ('/docs/', FROM_HERE + NO_SLASH),
        ('guide.md/', NO_SLASH),
        ('../src/', NO_SLASH),
        ('../docs/#pages', NO_SLASH),
        ('..//docs/guide.md', ''),
        ('../docs/./guide.md', ''),
        ('guide.md?plain=1', ''),
        ('guide.md?', ''),
        ('guide.md?#guide', ''),
        ('guide.md?a=../guide.md#guide', ''),
        ('?plain=1#page', ''),
        ('?', ''),
        ('%67uide.md', ''),
        ('..%2Fdocs%2Fguide.md', ''),
        ('guide .md', ''),
        ('&#32;guide.md', ''),  # the renderer takes a plain space away
        ('guide.md&#9;', ''),
        ('guide.md&#127;', ''),
        ('..\\docs\\guide.md', ''),
        ('文書.md', ''),
        ('guide(1).md', ''),
        ('git@github.com:pypy-riley/idemptx.git', ''),
    ],
)
def test_a_relative_link_in_another_form_is_a_problem(tmp_path, link, advice):
    assert_refused(tmp_path, link, f'{NOT_RELATIVE}{advice}{NAMES}.')


ANOTHER_FORM = 'is not in a standard form of an address of this repository: '
STANDARD_FORMS = (
    f'write {REPOSITORY}, {MAIN}/<file> or {REPOSITORY}/tree/main/<directory>, or {RAW}/<file> without a #fragment; '
    f'{NAMES} or ".."; a tag, a commit or a branch may stand for main. Others that are taken are {REPOSITORY}.git, and '
    f'{REPOSITORY}/ with actions, commit, compare, issues, pull, pulls, releases, security, tags after it.'
)
RAW_HOST = 'https://raw.githubusercontent.com/pypy-riley/idemptx'


@pytest.mark.parametrize(
    'link',
    [
        # Another spelling of the start.
        'http://github.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        'HTTPS://github.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://GitHub.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com/PyPy-Riley/idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy-riley/IdempTx',
        'https://www.github.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com:443/pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://someone@github.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com./pypy-riley/idemptx/blob/main/docs/guide.md',
        '//github.com/pypy-riley/idemptx/blob/main/docs/guide.md',
        '//raw.githubusercontent.com/pypy-riley/idemptx/main/src/app.py',
        'https://github.com//pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy-riley//idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy%2Driley/idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy-riley%2Fidemptx/blob/main/docs/guide.md',
        'https://RAW.githubusercontent.com/pypy-riley/idemptx/main/src/app.py',
        'http://raw.githubusercontent.com/pypy-riley/idemptx/main/src/app.py',
        # A path that leads out of the repository, or that is not the plain one.
        f'{MAIN}/../../../missing.md',
        f'{RAW}/../../missing.md',
        f'{REPOSITORY}/tree/main/../../../missing.md',
        f'{MAIN}/..%2f..%2f..%2fgone.md',
        f'{REPOSITORY}/../other/blob/main/gone.md',
        'https://github.com/x/../pypy-riley/idemptx/blob/main/gone.md',
        'https://github.com/./pypy-riley/idemptx',
        f'{REPOSITORY}/issues/../blob/main/gone.md',
        f'{REPOSITORY}/blob/./main/docs/guide.md',
        f'{MAIN}/docs/./guide.md',
        f'{REPOSITORY}/',
        f'{REPOSITORY}/#usage',
        f'{REPOSITORY}/issues/',
        f'{MAIN}/docs/guide.md/',
        f'{MAIN}//docs/guide.md',
        f'{REPOSITORY}/tree/main/',
        f'{REPOSITORY}/tree/main/docs/',
        f'{REPOSITORY}/tree/main/docs/#pages',
        f'{RAW}/src/app.py/',
        f'{MAIN}/%64ocs/guide.md',
        f'{MAIN}/docs%2Fguide.md',
        f'{MAIN}/docs/文書.md',
        # A ref that is none, or that is not the one it looks like.
        f'{REPOSITORY}/blob/main /docs/guide.md',
        f'{REPOSITORY}/blob/main\\docs/guide.md',
        f'{REPOSITORY}/blob/main%09/docs/guide.md',
        f'{REPOSITORY}/blob/main%00/docs/guide.md',
        f'{REPOSITORY}/blob/%6Dain/docs/guide.md',
        f'{REPOSITORY}/blob/main:/docs/guide.md',
        f'{REPOSITORY}/blob/main~/docs/guide.md',
        f'{REPOSITORY}/blob/main^/docs/guide.md',
        f'{REPOSITORY}/blob/main./docs/guide.md',
        f'{REPOSITORY}/blob/main../docs/guide.md',
        f'{REPOSITORY}/blob/Main/docs/guide.md',
        f'{REPOSITORY}/blob/HEAD/docs/guide.md',
        f'{REPOSITORY}/tree/HEAD',
        f'{REPOSITORY}/tree/refs',
        f'{REPOSITORY}/blob/refs/heads/main/docs/guide.md',
        f'{RAW_HOST}/HEAD/src/app.py',
        f'{RAW_HOST}/refs/heads/main/src/app.py',
        f'{RAW_HOST}/blob/main/src/app.py',
        f'{RAW_HOST}/tree/main/src/app.py',
        # No path where there must be one.
        MAIN,
        f'{MAIN}#usage',
        f'{REPOSITORY}/blob',
        f'{REPOSITORY}/blob/v0.4.1',
        f'{REPOSITORY}/tree',
        RAW_HOST,
        RAW,
        f'{RAW_HOST}/v0.4.1',
        # A query, and a fragment where nothing reads it.
        f'{REPOSITORY}?tab=readme-ov-file#usage',
        f'{REPOSITORY}?',
        f'{MAIN}/docs/guide.md?plain=1',
        f'{MAIN}/docs/guide.md?#guide',
        f'{RAW}/src/app.py?x=1',
        f'{REPOSITORY}/issues?',
        f'{RAW}/README.md#usage',
        f'{RAW}/src/app.py#L1',
        f'{REPOSITORY}.git/',
        f'{REPOSITORY}.git?query=1',
        f'{REPOSITORY}.git#usage',
        f'{REPOSITORY}.git/blob/main/docs/guide.md',
        # Another form of address.
        f'{REPOSITORY}/raw/main/docs/guide.md',
        f'{REPOSITORY}/blame/main/docs/guide.md',
        f'{REPOSITORY}/edit/main/docs/guide.md',
        f'{REPOSITORY}/commits/main/docs/guide.md',
        f'{REPOSITORY}/wiki',
        f'{REPOSITORY}/Issues/1',
    ],
)
def test_an_address_of_this_repository_in_another_form_is_a_problem(tmp_path, link):
    ends_with_slash = link.partition('#')[0].partition('?')[0].endswith('/')

    assert_refused(tmp_path, link, f'{ANOTHER_FORM}{NO_SLASH if ends_with_slash else ""}{STANDARD_FORMS}')


def refused(link: str) -> bool:
    try:
        checker.target(link, 'docs/page.md')
    except checker.Refused as reason:
        assert str(reason).startswith(ANOTHER_FORM)
        return True
    return False


@pytest.mark.parametrize('kind', checker.ELSEWHERE)
def test_what_follows_the_path_of_an_address_hides_nothing_of_it(tmp_path, kind):
    # `issues/..?q=x` leads to the front page: the path ends at the first `?` or `#`, whatever comes after.
    tails = ('', '?q=x', '?a/b', '??', '?q#x', '#x', '#x?q', '#?', '?q=/../a', '#/../a')
    paths = ('/.', '/..', '/a/.', '/a/..', '/./a', '/../a', '/../blob/main/gone.md', '/', '//a', '/%2e%2e', '/a%3Fb')

    assert [tail for tail in tails if refused(f'{REPOSITORY}/{kind}/a{tail}')] == []
    assert [path + tail for path in paths for tail in tails if not refused(f'{REPOSITORY}/{kind}{path}{tail}')] == []
    assert_refused(tmp_path, f'{REPOSITORY}/{kind}/..?q=test', ANOTHER_FORM)


@pytest.mark.parametrize('scheme', ['mailto:', 'MAILTO:', 'ftp:', 'ssh:', 'git:', 'x-unknown:', 'http:', ''])
def test_an_address_of_this_repository_is_one_whatever_its_scheme(tmp_path, scheme):
    hosts = ('github.com', 'raw.githubusercontent.com', 'www.github.com', 'github.com:443', 'someone@github.com')
    paths = ('', '/blob/main/docs/guide.md', '/blob/main/gone.md', '/issues', '/issues?q=x', '.git')

    links = [f'{scheme}//{host}/pypy-riley/idemptx{path}' for host in hosts for path in paths]
    assert [link for link in links if not refused(link)] == []
    assert_refused(tmp_path, f'{scheme}//github.com/pypy-riley/idemptx/blob/main/gone.md', ANOTHER_FORM)


@pytest.mark.parametrize(
    'link',
    [
        'https://raw.github.com/pypy-riley/idemptx/main/src/app.py',
        'https://gist.github.com/pypy-riley/idemptx',
        'https://codeload.github.com/pypy-riley/idemptx/zip/refs/heads/main',
        'https://api.github.com/repos/pypy-riley/idemptx/contents/gone.md',
        'https://githubusercontent.com/pypy-riley/idemptx/main/src/app.py',
        'https://media.githubusercontent.com/media/pypy-riley/idemptx/main/gone.png',
        'https://RAW.GitHub.com:443/PyPy-Riley/IdempTx/main/src/app.py?x#y',
        '//raw.github.com./pypy-riley/idemptx/main/src/app.py',
    ],
)
def test_an_address_of_this_repository_is_one_on_every_host_of_github(tmp_path, link):
    assert_refused(tmp_path, link, f'{ANOTHER_FORM}{STANDARD_FORMS}')


@pytest.mark.parametrize(
    'link',
    [
        # GitHub answers 404: these are mistakes in an address of this repository, not addresses of another one.
        'https://github.com/pypy-riley/idemptx\\blob/main/docs/guide.md',
        'https://github.com/pypy-riley\\idemptx/blob/main/docs/guide.md',
        'https://github.com\\pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com:pypy-riley/idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx%5Cblob/main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx /blob/main/docs/guide.md',
        'https://github.com/pypy-riley%20/idemptx/blob/main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx%00',
        'https://github.com/pypy-riley/idemptx%FF',
        'https://github.com/pypy-riley/idemptx%252Fblob/main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx%3Ftab=readme',
        'https://github.com/pypy-riley/idemptx:main',
        'https://github.com/pypy-riley/idemptx@main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx.',
        'https://github.com/pypy-riley/idemptx./blob/main/docs/guide.md',
        'https://github.com/pypy-riley/idemptx.git./docs',
        'https://github.com/pypy-riley/idemptx文/docs',
    ],
)
def test_what_is_around_the_names_does_not_make_it_another_repository(tmp_path, link):
    assert_refused(tmp_path, link, f'{ANOTHER_FORM}{STANDARD_FORMS}')


EMPTY = 'is empty, or has a scheme that GitHub drops: write a path, #<anchor> or https://...'
EMPTY_FRAGMENT = 'has nothing after its "#": write #<anchor>, such as that of the first heading, or no "#".'
ENCODED = 'has a "%" in its #fragment that is not the percent-encoding of UTF-8: write the anchor itself.'
NO_HOST = (
    'has another scheme than http:, https: and mailto:, or no host, or a "/" after mailto. Write https://<host>/... or '
    'mailto:<name>@<host>.'
)
DOTS = 'has "." or ".." in its path, which may lead to this repository: write the path without.'


@pytest.mark.parametrize(
    ('link', 'reason'),
    [
        ('', EMPTY),
        ('javascript:alert', EMPTY),
        ('file:///guide.md', EMPTY),
        ('data:image/png;base64,aa', EMPTY),
        ('#', EMPTY_FRAGMENT),
        ('guide.md#', EMPTY_FRAGMENT),
        (f'{REPOSITORY}#', EMPTY_FRAGMENT),
        ('guide.md#%C3', ENCODED),
        ('guide.md#100%', ENCODED),
        (f'{REPOSITORY}/blob/v0.4.1/README.md#%FF', ENCODED),
        # GitHub takes the address of these away, or a browser finds the host in what looks like the path.
        ('guide.md:3', NO_HOST),
        ('ftp://example.com/guide.md', NO_HOST),
        ('tel:123', NO_HOST),
        ('https://', NO_HOST),
        ('https://?q=x', NO_HOST),
        ('https://#x', NO_HOST),
        ('//', NO_HOST),
        # A mail address has no host before it, and no path.
        ('mailto:', NO_HOST),
        ('mailto://someone@example.com', NO_HOST),
        ('mailto:/github.com/pypy-riley/idemptx', NO_HOST),
        ('mailto:github.com/pypy-riley/idemptx', NO_HOST),
        ('mailto:https://github.com/pypy-riley/idemptx', NO_HOST),
        ('https:/github.com/pypy-riley/idemptx/blob/main/gone.md', NO_HOST),
        ('https:///github.com/pypy-riley/idemptx/blob/main/gone.md', NO_HOST),
        ('https:github.com/pypy-riley/idemptx/blob/main/gone.md', NO_HOST),
        ('///github.com/pypy-riley/idemptx/blob/main/gone.md', NO_HOST),
        ('https:\\\\github.com\\pypy-riley\\idemptx', NO_HOST),
        ('https://github.com/pypy-riley/x/%2E%2E/idemptx', DOTS),
        ('https://github.com/pypy-riley//../idemptx/blob/main/gone.md', DOTS),
        ('https://raw.github.com/pypy-riley/x/../idemptx/main/gone.md', DOTS),
        ('https://github.com/pypy-riley/..?q=x', DOTS),
        ('mailto://github.com/pypy-riley/./idemptx', DOTS),
    ],
)
def test_an_address_that_leads_nowhere_or_cannot_be_told_is_a_problem(tmp_path, link, reason):
    assert_refused(tmp_path, link, reason)


OTHER_CHARACTERS = (
    'has a host with other characters than ASCII letters, digits, "." and "-": write it in ASCII, an '
    'internationalized domain name in its punycode form (xn--...).'
)


@pytest.mark.parametrize(
    'host',
    [
        # A browser makes github.com of each of these.
        '%67ithub.com',
        'github%2Ecom',
        'github.c%6Fm',
        'github\N{IDEOGRAPHIC FULL STOP}com',
        'github\N{FULLWIDTH FULL STOP}com',
        '\N{FULLWIDTH LATIN SMALL LETTER G}ithub.com',
        'git\N{SOFT HYPHEN}hub.com',
        'raw%2Egithubusercontent.com',
        '例え.jp',
        'exa mple.com',
        'exam_ple.com',
        'example.com%5C',
        'a,b.com',
    ],
)
@pytest.mark.parametrize('path', ['', '/pypy-riley/idemptx/blob/main/docs/guide.md', '/gone.md?q=x#y'])
def test_a_host_with_other_characters_is_a_problem_on_every_site(tmp_path, host, path):
    for start in ('https://', 'http://', '//', 'https://someone@'):
        assert_refused(tmp_path, f'{start}{host}{path}', OTHER_CHARACTERS)


def test_an_address_that_cannot_be_read_is_a_problem():
    # The renderer encodes the brackets; another version may not.
    with pytest.raises(checker.Refused, match='has an address that cannot be read: '):
        checker.target('https://[github.com/pypy-riley/idemptx', 'docs/page.md')


# --- An address that the renderer left in the text.


def left_in_the_text(word: str) -> str:
    return (
        f'docs/page.md:3: "{word}" has an address that did not become a link, and GitHub may still make one of it: '
        'write [text](https://...) or <https://...>, or put it in backticks.'
    )


@pytest.mark.parametrize(
    ('address', 'reason'),
    [
        # What the link to the same address is refused for, or None: what is in the text is not looked at any further.
        ('https://github.com/a/..?q', DOTS),
        ('https://docs.github.com/a/.#b', DOTS),
        ('www.github\N{IDEOGRAPHIC FULL STOP}com/a/..?q', OTHER_CHARACTERS),
        ('https://docs.github.com/search?q=pypy-riley/idemptx', None),
        ('https://github.com/search?q=pypy-riley/idemptx', None),
        ('https://github.com/search#pypy-riley/idemptx', None),
        ('https://github.com/other/..?q=test', DOTS),
        ('https://github.com/other/.#frag', DOTS),
        ('https://github.com/other/..', DOTS),
        ('https://github.com/other/../x', DOTS),
        ('https://github.com/other/..?', DOTS),
        ('https://github.com/other/..#', DOTS),
        ('https://github.com/other/..,', None),
        ('https://github.com/other/project?name=../x', None),
        ('https://github.com/other/project?x=/../x', None),
        ('https://github.com/other/project#/../x', None),
        ('https://github.com/other/project?x=/pypy-riley/idemptx', None),
        ('https://www.example.com/search?q=github.com/pypy-riley/idemptx', None),
        ('https://example.com/github.com/pypy-riley/idemptx', None),
        ('https://notgithub.com/pypy-riley/idemptx', None),
        ('https://www.例え.jp/other/..?q=x', OTHER_CHARACTERS),
        ('https://docs.github.com/en/rest', None),
        ('https://github.com/pypy-riley/idemptxyz', None),
        ('https://github.com/pypy-riley/idemptx.github.io', None),
        (f'{MAIN}/docs/guide.md', None),
        (f'{MAIN}/gone.md', UNTRACKED),
        (f'{REPOSITORY}/tree/main#usage', None),
        (f'{REPOSITORY}.git', None),
        (f'{REPOSITORY}.git.', ANOTHER_FORM),
        (f'{REPOSITORY}.git@main', ANOTHER_FORM),
        (f'{REPOSITORY}.', ANOTHER_FORM),
        (f'{REPOSITORY}@main', ANOTHER_FORM),
        (f'{REPOSITORY}?tab=readme', ANOTHER_FORM),
        (f'{REPOSITORY}/..?q=x', ANOTHER_FORM),
        (f'{REPOSITORY}:/blob/main/gone.md', ANOTHER_FORM),
        ('https://github.com/pypy-riley/x/../idemptx', DOTS),
        ('https://api.github.com/repos/pypy-riley/idemptx/commits', ANOTHER_FORM),
        ('www.github.com/pypy-riley/idemptx.git#x', ANOTHER_FORM),
        ('https://www.github.com./pypy-riley/idemptx', ANOTHER_FORM),
    ],
)
def test_an_address_left_in_the_text_is_a_problem_whatever_a_link_to_it_is(tmp_path, address, reason):
    # After a bracket that nothing closes, the renderer makes no link of it; GitHub does of most of these.
    text = f'# Page\n\nSee [the guide at {address} for more.\n'
    assert addresses(text) == []
    assert page_problems(tmp_path, text) == [left_in_the_text(address)]

    link = f'http://{address}' if address.startswith('www.') else address
    if reason is None:
        assert page_problems(tmp_path, f'# Page\n\nText with [text](<{link}>).\n') == []
    else:
        assert_refused(tmp_path, link, reason)


@pytest.mark.parametrize(
    ('markdown', 'word'),
    [
        ('[x http://example.com', 'http://example.com'),
        ('[x HttpS://example.com', 'HttpS://example.com'),
        ('[x ftp://example.com', 'ftp://example.com'),
        ('[x WWW.example.com', 'WWW.example.com'),
        # Wherever it is in the word, with nothing after it too.
        (f'See [the guide at really?({MAIN}/docs/guide.md', f'really?({MAIN}/docs/guide.md'),
        ('「https://」', '「https://」'),
        ('From http:// on.', 'http://'),
        ('<www.example.com>', '<www.example.com>'),
        # What the renderer shows counts, not what the file has.
        ('https\\://example.com', 'https://example.com'),
        ('http&#58;//example.com', 'http://example.com'),
        ('## [x https://example.com', 'https://example.com'),
        ('- [x **https://example.com**', 'https://example.com'),
        ('> [x https://example.com', 'https://example.com'),
    ],
)
def test_each_start_of_an_address_in_the_text_is_a_problem(tmp_path, markdown, word):
    assert page_problems(tmp_path, f'# Page\n\n{markdown}\n') == [left_in_the_text(word)]


def test_each_address_left_in_the_text_is_a_problem_of_its_own(tmp_path):
    words = ['https://example.com/a', 'www.example.com', 'https://example.com/b']

    assert page_problems(tmp_path, f'# Page\n\n[x {" ".join(words)}\n') == [left_in_the_text(word) for word in words]


def test_an_address_that_the_renderer_makes_a_link_of_is_checked_as_one(tmp_path):
    for before in ('See ', 'really?(', '[closed] (', '**', '「'):
        assert addresses(f'{before}{MAIN}/docs/gone.md now\n') == [f'{MAIN}/docs/gone.md']

    found = page_problems(tmp_path, f'# Page\n\nSee really?({MAIN}/docs/gone.md and {MAIN}/docs/guide.md#guide.\n')
    assert len(found) == 1
    assert found[0].startswith(f'docs/page.md:3: the link "{MAIN}/docs/gone.md" names docs/gone.md, ')


@pytest.mark.parametrize(
    'markdown',
    [
        f'{MAIN}/docs/guide.md and <{MAIN}/docs/guide.md>',
        f'[{MAIN}/docs/guide.md](guide.md)',
        f'![{MAIN}/docs/gone.md](../README.md "{MAIN}/docs/gone.md")',
        f'`{MAIN}/docs/gone.md`',
        f'```\ngit clone {REPOSITORY}.git\n```',
        f'Text.\n\n    {MAIN}/docs/gone.md',
        f'<!--\n{MAIN}/docs/gone.md\n-->',
        # GitHub makes no link to a page of any of these.
        'See [github.com/pypy-riley/idemptx, //github.com/pypy-riley/idemptx and github.com/x/../y.',
        '## (github.com/pypy-riley/idemptx)',
        '[x git@github.com:pypy-riley/idemptx.git, ssh://github.com/pypy-riley/idemptx',
        '[x https:/example.com, https:example.com, http: // and www',
    ],
)
def test_an_address_in_a_link_in_code_or_in_a_comment_or_without_a_start_is_fine(tmp_path, markdown):
    assert page_problems(tmp_path, f'# Page\n\n{markdown}\n') == []


def test_a_missing_image_is_a_problem(tmp_path):
    found = page_problems(tmp_path, f'![logo](logo.png) ![logo]({RAW}/docs/logo.png)\n')

    assert found == [
        f'docs/page.md:1: the image "logo.png" names docs/logo.png, {UNTRACKED}',
        f'docs/page.md:1: the image "{RAW}/docs/logo.png" names docs/logo.png, {UNTRACKED}',
    ]


def test_only_a_file_that_git_tracks_and_that_is_there_exists(tmp_path):
    files = {
        **TREE,
        'docs/page.md': '[draft](draft.md) [directory](drafts)\n',
        'docs/draft.md': '# Draft\n',
        'docs/drafts/a.md': '# A\n',
    }

    assert problems(tmp_path, files) == []

    # In the directory, but git does not track them.
    found = problems(tmp_path, files, untracked=('docs/draft.md', 'docs/drafts/a.md'))
    assert [problem.split('"')[1] for problem in found] == ['draft.md', 'drafts']


def test_a_tracked_file_that_is_not_in_the_working_tree_is_a_problem(tmp_path):
    files = {
        **TREE,
        'LICENSE': 'MIT\n',
        'docs/drafts/a.md': '# A\n',
        'docs/page.md': f'[license](../LICENSE) [draft](drafts/a.md#a) [drafts]({REPOSITORY}/tree/main/docs/drafts)\n',
    }
    published = {'docs/drafts/a.md': ['a']}
    assert problems(tmp_path, files, published) == []

    (tmp_path / 'LICENSE').unlink()
    (tmp_path / 'docs/drafts/a.md').unlink()

    missing = 'which git tracks, but which is not in the working tree: restore it.'
    assert checker.Checker(tmp_path, list(files), published).run() == [
        'docs/drafts/a.md: git tracks this file, but it is not in the working tree, and is not checked.',
        f'docs/page.md:1: the link "../LICENSE" names LICENSE, {missing}',
        f'docs/page.md:1: the link "drafts/a.md#a" names docs/drafts/a.md, {missing}',
        f'docs/page.md:1: the link "{REPOSITORY}/tree/main/docs/drafts" names docs/drafts, {missing}',
    ]


@pytest.mark.parametrize(
    'link',
    ['../CONTRIBUTING.md', '/README.md', 'PULL_REQUEST_TEMPLATE.md', '#summary', '?expand=1', '../docs/'],
)
def test_a_relative_link_in_a_template_under_github_is_a_problem(tmp_path, link):
    found = page_problems(tmp_path, f'## Summary\n\n- [ ] [Read this]({link})\n', '.github/PULL_REQUEST_TEMPLATE.md')

    assert found == [
        f'.github/PULL_REQUEST_TEMPLATE.md:3: the link "{link}" is relative, but a template is not shown '
        f'where its file is: write {MAIN}/<file> or {REPOSITORY}/tree/main/<directory>.'
    ]


def test_an_address_in_a_template_is_checked_like_any_other(tmp_path):
    template = (
        f'[fine]({MAIN}/README.md#usage) [fine]({REPOSITORY}#usage) [gone]({MAIN}/gone.md) [x]({MAIN}/README.md#x)\n'
    )

    found = page_problems(tmp_path, template, '.github/ISSUE_TEMPLATE/report.md')

    assert [problem.split('" ')[1] for problem in found] == [
        f'names gone.md, {UNTRACKED}',
        'names an anchor that README.md does not have: #x.',
    ]


# --- The published anchors are still there.

PUBLISHED = {'README.md': ['project', 'usage', 'old'], 'docs/guide.md': ['guide']}


@pytest.mark.parametrize(
    'readme',
    [
        '# Project\n\n## Usage\n\n## Old\n',
        '# Project\n\n## Usage\n\n- <a name="old"></a>[Old](https://example.com/old)\n',
        '  # Project\n\nUsage\n-----\n\n> ## Old\n',
    ],
)
def test_published_anchors_that_are_headings_or_named_are_fine(tmp_path, readme):
    assert problems(tmp_path, {**TREE, 'README.md': readme}, PUBLISHED) == []


@pytest.mark.parametrize(
    ('readme', 'gone'),
    [
        ('# Project\n\n## Usage\n', ['old']),
        ('# Project\n\n## How to use it\n\n## Old\n', ['usage']),
        ('# Project\n\n## Usage\n\n## Usage\n\n## OLD ONE\n', ['old']),
        ('# Project\n\nText.\n\n    ## Usage\n\n## Old\n', ['usage']),
        ('# Project\n\n## Usage\n\nText.\n\n    <a name="old"></a>[Old](https://example.com/old)\n', ['old']),
        ('# Project\n\n## Usage\n\n\t<a name="old"></a>\n', ['old']),
        ('# Project\n\n## Usage\n\n<!-- <a name="old"></a> -->\n', ['old']),
        ('# Project\n\n<!--\n\n## Usage\n\n-->\n\n## Old\n', ['usage']),
        ('# Project\n\n## Usage\n\n`<a name="old"></a>`\n', ['old']),
        ('# Project\n\n## Usage\n\n<a name="Old"></a>\n', ['old']),
        ('```\n# Project\n\n## Usage\n\n## Old\n```\n', ['project', 'usage', 'old']),
    ],
)
def test_a_published_anchor_that_is_gone_is_a_problem(tmp_path, readme, gone):
    found = problems(tmp_path, {**TREE, 'README.md': readme}, PUBLISHED)

    assert found == [
        f'README.md: the anchor #{anchor} is gone, and links to it from other sites no longer find their section. '
        f'Keep its heading, or put <a name="{anchor}"></a> before a link to where the section is now.'
        for anchor in gone
    ]


def test_a_published_anchor_in_raw_html_that_is_not_taken_is_gone(tmp_path):
    # GitHub keeps no name in the <select>, and no anchor for the heading in the <picture>.
    readme = '# Project\n\n<picture>\n\n## Usage\n\n</picture>\n\n<select><a name="old"></a></select>\n'

    found = problems(tmp_path, {**TREE, 'README.md': readme}, PUBLISHED)

    assert [problem.split(' ')[0] for problem in found] == [
        'README.md:3:',
        'README.md:7:',
        'README.md:9:',
        'README.md:',
    ]
    assert 'the anchor #old is gone' in found[3]


def test_a_file_with_published_anchors_that_is_gone_is_a_problem(tmp_path):
    files = {name: text for name, text in TREE.items() if name != 'docs/guide.md'}

    assert problems(tmp_path, files, PUBLISHED) == [
        'docs/guide.md: published_anchors.json lists its anchors, but it is not a Markdown file of the repository: '
        'other sites link to it.'
    ]
    assert len(problems(tmp_path, TREE, PUBLISHED, untracked=('docs/guide.md',))) == 1


def test_the_list_of_published_anchors_of_the_repository_can_be_read():
    published = checker.load_published(checker.PUBLISHED_ANCHORS)

    assert {'README.md', 'docs/README.md'} <= set(published)
    assert all(len(set(anchors)) == len(anchors) for anchors in published.values())


@pytest.mark.parametrize('text', ['[]', '{"README.md": "usage"}', '{"README.md": [""]}', '{"README.md": [1]}', '{'])
def test_a_list_of_published_anchors_in_another_form_is_refused(tmp_path, text):
    (tmp_path / 'anchors.json').write_text(text, encoding='utf-8')

    with pytest.raises(ValueError):
        checker.load_published(tmp_path / 'anchors.json')


# --- README.md has no relative link.


@pytest.mark.parametrize(
    ('markdown', 'link'),
    [
        ('[guide](docs/guide.md)', 'link "docs/guide.md"'),
        ('[guide](docs/guide.md#guide)', 'link "docs/guide.md#guide"'),
        ("[guide](docs/README.md 'see here')", 'link "docs/README.md"'),
        ('[guide](<docs/guide.md> "see here")', 'link "docs/guide.md"'),
        ('[guide][ref]\n\n[ref]: docs/guide.md "see here"', 'link "docs/guide.md"'),
        ('> [guide]\n>\n> [guide]: /docs/guide.md', 'link "/docs/guide.md"'),
        ('[docs](./docs/)', 'link "./docs/"'),
        ('![screen](src/app.py)', 'image "src/app.py"'),
        ('[this file](README.md)', 'link "README.md"'),
        ('[this section](?#project)', 'link "?#project"'),
        ('[this section](?x#project)', 'link "?x#project"'),
        ('[gone](docs/gone.md)', 'link "docs/gone.md"'),
        ('| A |\n|---|\n| [guide](docs/guide.md) |', 'link "docs/guide.md"'),
    ],
)
def test_a_relative_link_in_readme_md_is_a_problem(tmp_path, markdown, link):
    found = page_problems(tmp_path, f'# Project\n\n{markdown}\n', 'README.md')

    assert len(found) == 1
    assert found[0].endswith(
        f': the {link} is relative, and breaks on PyPI, which shows README.md too: write '
        f'{MAIN}/<file> or {REPOSITORY}/tree/main/<directory>.'
    )


def test_only_the_readme_md_at_the_top_must_do_without_relative_links(tmp_path):
    readme = f'# Project\n\n## Usage\n\n[section](#usage) [code]({MAIN}/src/app.py) <https://example.com>\n'
    others = {
        'README.de.md': '# Projekt\n\n[Anleitung](docs/guide.md) ![Bild](src/app.py)\n',
        'docs/README.md': '# Documentation\n\n[guide](guide.md) [project](../README.md)\n',
        'examples/README.md': '# Examples\n\n[project](../README.md#usage)\n',
    }

    assert problems(tmp_path, {**TREE, 'README.md': readme, **others}) == []


# --- Every translation has the links to docs/ of README.md, in the same order.

DOCS_LINKS = (
    f'# Project\n\nSee [the guide]({MAIN}/docs/guide.md#guide) and [the pages]({REPOSITORY}/tree/main/docs).\n\n'
    f'[License]({MAIN}/LICENSE) [site](https://example.com) [section](#project)\n\n'
    f'- [The guide, again]({MAIN}/docs/guide.md)\n'
)
TRANSLATED = (
    f'# Projekt\n\nSiehe [die Anleitung]({MAIN}/docs/guide.md#guide) und [die Seiten]({REPOSITORY}/tree/main/docs).\n\n'
    f'[Lizenz]({MAIN}/LICENSE) [Seite](https://example.com) [Abschnitt](#projekt)\n\n'
    f'- [Noch einmal die Anleitung]({MAIN}/docs/guide.md)\n'
)


def translation_problems(root: Path, translated: str, readme: str = DOCS_LINKS) -> list[str]:
    return problems(root, {**TREE, 'LICENSE': 'MIT\n', 'README.md': readme, 'README.de.md': translated})


GUIDE = f'[die Anleitung]({MAIN}/docs/guide.md#guide)'
PAGES = f'[die Seiten]({REPOSITORY}/tree/main/docs)'
AGAIN = f'- [Noch einmal die Anleitung]({MAIN}/docs/guide.md)'


@pytest.mark.parametrize(
    'translated',
    [
        TRANSLATED,
        # Other words, other links to other places, and other ways to write the same links.
        TRANSLATED.replace('Siehe', f'Siehe [README]({MAIN}/README.md), [Beispiel](https://example.org) und'),
        TRANSLATED.replace(GUIDE, '[die Anleitung][guide]') + f'\n[guide]: {MAIN}/docs/guide.md#guide "Anleitung"\n',
        TRANSLATED.replace(GUIDE, '> [die Anleitung]\n>\n> [die Anleitung]: ' + GUIDE[16:-1] + '\n\nUnd'),
        TRANSLATED.replace(PAGES, f'<{REPOSITORY}/tree/main/docs>'),
        TRANSLATED.replace(PAGES, f'{REPOSITORY}/tree/main/docs (Seiten)'),
        TRANSLATED.replace(AGAIN, f'| A |\n|---|\n| [Anleitung]({MAIN}/docs/guide.md) |'),
        # A bracket is missing or a space too many, but the address is still there, written out: the renderer makes
        # a link of it, with the address as its text.
        TRANSLATED.replace(GUIDE, GUIDE[1:]),
        TRANSLATED.replace(GUIDE, GUIDE.replace('](', ']')),
        TRANSLATED.replace(GUIDE, GUIDE.replace('](', '] (')),
        # A relative link to docs/ is no address of main: it is checked like any relative link, and not counted.
        TRANSLATED + '\n[Anleitung](docs/guide.md)\n',
    ],
)
def test_a_translation_with_the_links_to_docs_of_readme_md_is_fine(tmp_path, translated):
    assert translation_problems(tmp_path, translated) == []


@pytest.mark.parametrize(
    'translated',
    [
        # A link is gone, or what was one is text, code or a comment.
        TRANSLATED.replace(GUIDE, 'die Anleitung'),
        TRANSLATED.replace(AGAIN, '- Noch einmal'),
        TRANSLATED.replace(GUIDE, f'`{GUIDE}`'),
        TRANSLATED.replace(GUIDE, '[die Anleitung] [guide]'),
        TRANSLATED.replace(AGAIN, f'<!-- {AGAIN} -->'),
        TRANSLATED.replace(AGAIN, f'<!--\n{AGAIN}\n-->'),
        TRANSLATED.replace(AGAIN, f'Text.\n\n    {AGAIN}'),
        TRANSLATED.replace(AGAIN, f'Text.\n\n\t{AGAIN}'),
        TRANSLATED.replace(AGAIN, f'```\n{AGAIN}\n```'),
        TRANSLATED.replace(AGAIN, f'[guide]: {MAIN}/docs/guide.md'),
        TRANSLATED.replace(AGAIN, '- [Noch einmal](docs/guide.md)'),
        TRANSLATED.replace(AGAIN, '- [Noch einmal](/docs/guide.md)'),
        # After a bracket that nothing closes, the address is text for the parser; raw HTML is not read.
        TRANSLATED.replace(GUIDE, GUIDE.replace('](', '(')),
        TRANSLATED.replace(AGAIN, f'<div align="center">{MAIN}/docs/guide.md</div>'),
        # One more.
        TRANSLATED + f'\n[Mehr]({REPOSITORY}/tree/main/docs)\n',
        TRANSLATED + f'\n<{REPOSITORY}/tree/main/docs>\n',
        TRANSLATED + f'\nSiehe {MAIN}/docs/guide.md.\n',
        TRANSLATED + f'\n![Bild]({RAW}/docs/guide.md)\n',
        TRANSLATED.replace(AGAIN, f'<a href="{MAIN}/docs/guide.md">Anleitung</a>'),
        # Another order.
        TRANSLATED.replace(GUIDE, 'GUIDE').replace(PAGES, GUIDE).replace('GUIDE', PAGES),
        # Another address: `tree` for `blob` and the other way round, a fragment that is gone or another, another
        # page, another spelling of the same address.
        TRANSLATED.replace('/blob/main/docs/guide.md#guide', '/tree/main/docs/guide.md#guide'),
        TRANSLATED.replace('/tree/main/docs)', '/blob/main/docs)'),
        TRANSLATED.replace('/tree/main/docs)', '/tree/main/docs/)'),
        TRANSLATED.replace('guide.md#guide', 'guide.md'),
        TRANSLATED.replace('guide.md#guide', 'guide.md#%C3%B6ffnen-%E9%96%8B%E3%81%8F'),
        TRANSLATED.replace(f'{MAIN}/docs/guide.md)', f'{MAIN}/docs/README.md)'),
        TRANSLATED.replace(f'{MAIN}/docs/guide.md)', 'https://GitHub.com/pypy-riley/idemptx/blob/main/docs/guide.md)'),
        TRANSLATED.replace(f'{MAIN}/docs/guide.md)', 'http://github.com/pypy-riley/idemptx/blob/main/docs/guide.md)'),
        TRANSLATED.replace(f'{MAIN}/docs/guide.md)', f'{MAIN}/docs/guide.md?plain=1)'),
    ],
)
def test_a_translation_with_other_links_to_docs_is_a_problem(tmp_path, translated):
    # What is written in another way than the standard one is a problem of its own as well.
    found = [problem for problem in translation_problems(tmp_path, translated) if 'its links to docs/' in problem]

    assert len(found) == 1
    assert found[0].startswith('README.de.md')
    assert 'its links to docs/ on main are not those of README.md, in the same order: it has ' in found[0]


@pytest.mark.parametrize(
    'translated',
    [
        # GitHub shows only the text of the first, moves the links of the second and makes one more link of the third.
        TRANSLATED.replace(GUIDE, f'<select>{GUIDE}</select>'),
        TRANSLATED.replace(AGAIN, f'<table><tr><td></td></tr><a href="{MAIN}/docs/guide.md">Anleitung</a></table>'),
        TRANSLATED + f'\n<div><code>x</div><div>{MAIN}/docs/guide.md</div></code>\n',
        TRANSLATED + '\n<div>https://github.com:443/pypy-riley/idemptx/blob/main/docs/guide.md</div>\n',
    ],
)
def test_links_to_docs_in_raw_html_are_a_problem(tmp_path, translated):
    assert any(OTHER_HTML in problem for problem in translation_problems(tmp_path, translated))


def test_the_problem_of_a_translation_says_where_its_links_to_docs_differ(tmp_path):
    lost = translation_problems(tmp_path, TRANSLATED.replace(GUIDE, 'die Anleitung'))
    more = translation_problems(tmp_path, TRANSLATED + f'\n[Mehr]({REPOSITORY}/tree/main/docs)\n')
    other = translation_problems(tmp_path, TRANSLATED.replace('/tree/main/docs)', '/blob/main/docs/README.md)'))

    assert lost == [
        'README.de.md:3: its links to docs/ on main are not those of README.md, in the same order: it has 2 and '
        f'README.md has 3, and its number 1 is the link "{REPOSITORY}/tree/main/docs" where README.md has the link '
        f'"{MAIN}/docs/guide.md#guide" (line 3).'
    ]
    assert more == [
        'README.de.md:9: its links to docs/ on main are not those of README.md, in the same order: it has 4 and '
        f'README.md has 3, and its number 4 is the link "{REPOSITORY}/tree/main/docs" where README.md has nothing.'
    ]
    assert other == [
        'README.de.md:3: its links to docs/ on main are not those of README.md, in the same order: it has 3 and '
        f'README.md has 3, and its number 2 is the link "{MAIN}/docs/README.md" where README.md has the link '
        f'"{REPOSITORY}/tree/main/docs" (line 3).'
    ]
    assert translation_problems(tmp_path, TRANSLATED.replace(AGAIN, '- Noch einmal')) == [
        'README.de.md: its links to docs/ on main are not those of README.md, in the same order: it has 2 and '
        f'README.md has 3, and its number 3 is nothing where README.md has the link "{MAIN}/docs/guide.md" (line 7).'
    ]


def test_a_link_to_docs_that_became_an_image_is_a_problem(tmp_path):
    found = translation_problems(tmp_path, TRANSLATED.replace(GUIDE, '!' + GUIDE))

    assert found == [
        f'README.de.md:3: its links to docs/ on main are not those of README.md, in the same order: it has 3 and '
        f'README.md has 3, and its number 1 is the image "{MAIN}/docs/guide.md#guide" where README.md has the link '
        f'"{MAIN}/docs/guide.md#guide" (line 3).'
    ]


def test_every_translation_at_the_top_is_compared_and_nothing_else(tmp_path):
    files = {
        **TREE,
        'LICENSE': 'MIT\n',
        'README.md': DOCS_LINKS,
        'README.de.md': TRANSLATED,
        'README.zh-TW.md': '# 專案\n',
        'README.ja.md': f'# プロジェクト\n\n[ガイド]({MAIN}/docs/guide.md)\n',
        'docs/README.de.md': '# Not a translation of the README at the top\n',
        'examples/README.md': '# Examples\n',
        'READMEs.md': '# Not a translation\n',
    }

    found = problems(tmp_path, files)

    assert [problem.split(' ')[0] for problem in found] == ['README.ja.md:3:', 'README.zh-TW.md:']
    assert 'it has 1 and README.md has 3, and its number 1 is the link' in found[0]
    assert 'it has 0 and README.md has 3, and its number 1 is nothing where README.md has the link' in found[1]


# --- A link of README.md to one of its own sections names a heading.


def test_a_link_of_readme_md_to_its_own_named_anchor_is_a_problem(tmp_path):
    found = page_problems(
        tmp_path, '# Project\n\n## Usage\n\n<a name="old"></a>[Usage](#usage) [Old](#old)\n', 'README.md'
    )

    assert found == [
        'README.md:5: the link "#old" names an <a name="...">, which PyPI removes: a link of README.md that is only a '
        '#fragment names a heading.'
    ]


def test_a_named_anchor_of_readme_md_may_be_linked_to_from_anywhere_else(tmp_path):
    files = {
        **TREE,
        'README.md': (
            # A whole address leads to GitHub, which keeps the name, also from PyPI.
            f'# Project\n\n## Usage\n\n<a name="old"></a>[On GitHub]({REPOSITORY}#old) [too]({MAIN}/README.md#old) '
            f'[and]({REPOSITORY}/tree/main#old)\n'
        ),
        'README.de.md': '# Projekt\n\n<a name="alt"></a>[Alt](#alt) [Old](README.md#old)\n',
        'docs/page.md': '# Page\n\n<a name="here"></a>[here](#here) [old](../README.md#old)\n',
    }

    assert problems(tmp_path, files) == []


# --- Not checked, on purpose.


@pytest.mark.parametrize(
    'link',
    [
        'https://example.com/gone.md#nope',
        'https://pypi.org/project/idemptx/#nope',
        'https://github.com/someone/idemptx/blob/main/gone.md',
        'https://github.com/pypy-riley/other/blob/main/gone.md',
        'https://gist.github.com/pypy-riley/0123456789',
        'https://user-images.githubusercontent.com/1/2.png',
        'https://github.com/someone/other/releases/tag/name@1.0%2B1',
        'https://github.com/search?q=pypy-riley/idemptx',
        'https://github.com/login?return_to=/pypy-riley/../idemptx',
        'https://github.com/pypy-riley/idemptx.github.io/blob/main/gone.md',
        'https://github.com/x-pypy-riley/idemptx/blob/main/gone.md',
        # Another site, whatever its address looks like: a mirror, an archive, a CDN, an editor.
        'https://mygithub.com/pypy-riley/idemptx/blob/main/gone.md',
        'https://github.com.example.org/pypy-riley/idemptx/blob/main/gone.md',
        'https://web.archive.org/web/2026/https://github.com/pypy-riley/idemptx/blob/main/gone.md',
        'https://cdn.jsdelivr.net/gh/pypy-riley/idemptx@main/gone.md',
        'https://github.dev/pypy-riley/idemptx',
        'https://raw.githubusercontent.com/pypy-riley/other/main/gone.py',
        '//example.com/gone.md',
        'mailto:someone@example.com',
        'mailto:someone@example.com?subject=a/b',
        'https://github.com/pypy-riley/idemptx-other/blob/main/gone.md',
        'https://github.com/pypy-riley',
        'https://example.com/a%20b/../c?d=e',
        'http://example.com',
        'https://EXAMPLE.com:8080/%E4%BE%8B/文',
        'https://xn--r8jz45g.jp/gone.md',
        'https://img.shields.io/github/actions/workflow/status/pypy-riley/idemptx/gone.yml?branch=main',
        f'{REPOSITORY}/actions/workflows/gone.yml?query=branch%3Amain+event%3Apush',
        f'{REPOSITORY}/actions',
        f'{REPOSITORY}/commit/0000000',
        f'{REPOSITORY}/compare/v0.5.0...v9.9.9',
        f'{REPOSITORY}/issues',
        f'{REPOSITORY}/issues/999999#issuecomment-1',
        f'{REPOSITORY}/issues?q=is%3Aissue,label:bug/x',
        f'{REPOSITORY}/issues?q=a/../b?c#d?e',
        f'{REPOSITORY}/pull/999999',
        f'{REPOSITORY}/pulls',
        f'{REPOSITORY}/releases/tag/v9.9.9',
        f'{REPOSITORY}/security/advisories/new',
        f'{REPOSITORY}/tags',
        f'{REPOSITORY}/blob/v0.4.1/gone.md#nope',
        f'{REPOSITORY}/blob/other-branch/gone.md',
        f'{REPOSITORY}/tree/v0.5.1/gone',
        f'{REPOSITORY}/tree/v0.5.1',
        f'{REPOSITORY}/tree/feature/docs',
        'https://raw.githubusercontent.com/pypy-riley/idemptx/v0.5.1/gone.py',
        f'{REPOSITORY}.git',
    ],
)
def test_other_sites_and_what_is_not_a_file_of_main_are_not_checked(tmp_path, link):
    assert page_problems(tmp_path, f'[text]({link}) ![image]({link}) <{link}>\n') == []
    assert checker.target(link, 'docs/page.md') is None


@pytest.mark.parametrize(
    'markdown',
    [
        '[Advanced usage(gone.md)',
        '[Advanced usage]gone.md)',
        '[Advanced usage] (gone.md)',
        'Advanced usage](gone.md)',
        '[Advanced usage](gone.md',
        '[Advanced usage](gone .md)',
        '[Advanced usage][gone]',
    ],
)
def test_text_that_a_mistake_kept_from_being_a_link_is_not_a_link_to_check(tmp_path, markdown):
    assert page_problems(tmp_path, f'# Page\n\n{markdown}\n') == []


def test_a_link_lost_to_a_mistake_is_noticed_only_where_links_or_anchors_are_counted(tmp_path):
    mistake = '# Page\n\n[The guide] (guide.md) and [the old section] (../README.md#old).\n'

    assert page_problems(tmp_path, mistake) == []
    # The same mistake in a link to docs/ of a translation, which rule 4 counts.
    assert len(translation_problems(tmp_path, TRANSLATED.replace(GUIDE, '[die Anleitung] [guide]'))) == 1
    # And in a published anchor, which rule 2 looks for.
    lost = {**TREE, 'README.md': '# Project\n\n## Usage\n\n<a name="old>Moved.\n'}
    assert len(problems(tmp_path, lost, {'README.md': ['old']})) == 1


def test_files_that_are_not_markdown_are_not_read(tmp_path):
    broken = f'See [the guide](gone.md), {MAIN}/docs/gone.md and ![this](gone.png).\n'
    files = {
        **TREE,
        'src/app.py': f'# {broken}',
        '.github/workflows/ci.yml': f'# {broken}',
        'pyproject.toml': f'# {broken}',
        'notes.txt': broken,
        'docs/page.markdown': broken,
        'docs/PAGE.MD': broken,
    }

    assert problems(tmp_path, files) == []
    assert checker.Checker(tmp_path, files, {}).markdown == [
        'README.md',
        'docs/README.md',
        'docs/guide.md',
    ]
    assert len(problems(tmp_path, {**files, 'notes.md': broken})) == 3


def test_what_the_text_of_a_link_says_is_not_checked(tmp_path):
    markdown = '[the README](guide.md#guide) [guide.md#nope](guide.md) [](guide.md) [https://example.com](guide.md)\n'

    assert page_problems(tmp_path, markdown) == []


def test_a_footnote_is_not_rendered_as_one_and_makes_no_link(tmp_path):
    # GitHub renders footnotes, with links between the reference and the note; PyPI does not.
    assert addresses('Text[^1].\n\n[^1]: The note.\n') == []


# --- The command.


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A git repository with TREE in it, tracked."""
    # Whatever directory the tests run under, git looks no higher than this one for a repository.
    monkeypatch.setenv('GIT_CEILING_DIRECTORIES', str(tmp_path.parent))
    for name, text in TREE.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding='utf-8')
    subprocess.run(['git', 'init', '--quiet', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '--all'], check=True)
    return tmp_path


@pytest.fixture
def published(tmp_path_factory, monkeypatch):
    """Replaces the list of published anchors of the repository with one for TREE; returns its path."""
    path = tmp_path_factory.mktemp('published') / 'published_anchors.json'
    path.write_text('{"README.md": ["project", "usage", "old"], "docs/guide.md": ["guide"]}', encoding='utf-8')
    monkeypatch.setattr(checker, 'PUBLISHED_ANCHORS', path)
    return path


def test_the_command_checks_the_files_that_git_tracks(checkout, published, capsys):
    (checkout / 'docs/page.md').write_text('# Page\n\n[guide](guide.md#guide) [draft](draft.md)\n', encoding='utf-8')
    (checkout / 'docs/draft.md').write_text('# Draft\n\n[nowhere](gone.md)\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(checkout), 'add', 'docs/page.md'], check=True)

    assert checker.tracked_files(checkout) == [
        'README.md',
        'docs/README.md',
        'docs/guide.md',
        'docs/page.md',
        'src/app.py',
    ]
    assert checker.main(['--root', str(checkout)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == (
        f'error: docs/page.md:3: the link "draft.md" names docs/draft.md, {UNTRACKED}\n'
        '\n1 problem(s) with the links and the anchors of the documentation.\n'
    )

    subprocess.run(['git', '-C', str(checkout), 'add', 'docs/draft.md'], check=True)
    assert checker.main(['--root', str(checkout)]) == 1
    assert 'error: docs/draft.md:3: the link "gone.md"' in capsys.readouterr().err


def test_the_command_says_what_it_checked(checkout, published, capsys):
    (checkout / 'docs/page.md').write_text(
        f'# Page\n\n[guide](guide.md#guide) [site](https://example.com) [old]({REPOSITORY}#old)\n', encoding='utf-8'
    )
    subprocess.run(['git', '-C', str(checkout), 'add', '--all'], check=True)

    assert checker.main(['--root', str(checkout)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ''
    assert captured.out == (
        '4 Markdown files: 3 links, 2 of them to this repository and checked; 8 anchors, 4 of them published and '
        'still there.\n'
    )


def test_the_command_fails_for_a_published_anchor_that_is_gone(checkout, published, capsys):
    (checkout / 'README.md').write_text('# Project\n\n## Usage\n', encoding='utf-8')

    assert checker.main(['--root', str(checkout)]) == 1
    assert 'error: README.md: the anchor #old is gone' in capsys.readouterr().err


def test_the_command_fails_outside_a_git_repository(tmp_path, monkeypatch, published, capsys):
    monkeypatch.setenv('GIT_CEILING_DIRECTORIES', str(tmp_path.parent))
    (tmp_path / 'README.md').write_text('# Project\n', encoding='utf-8')

    assert checker.main(['--root', str(tmp_path)]) == 2
    assert f'error: cannot list the files that git tracks in {tmp_path}' in capsys.readouterr().err


def test_the_command_fails_for_a_list_of_published_anchors_it_cannot_read(checkout, published, capsys):
    published.write_text('["README.md"]', encoding='utf-8')

    assert checker.main(['--root', str(checkout)]) == 2
    assert f'error: cannot read {published}: it must be an object' in capsys.readouterr().err

    published.unlink()
    assert checker.main(['--root', str(checkout)]) == 2
    assert f'error: cannot read {published}' in capsys.readouterr().err


def test_the_command_prints_the_anchors_of_a_file_in_their_order(tmp_path, capsys):
    (tmp_path / 'README.xx.md').write_text(
        '# 🧹 Projekt\n\n## ⚠\N{VARIATION SELECTOR-16}Grenzen\n\n- <a name="alt"></a>[Alt](https://example.com)\n\n'
        '## Notes\n\n## Notes\n\n<a name="alt"></a>\n\n    ## Code\n',
        encoding='utf-8',
    )

    assert checker.main(['--anchors', str(tmp_path / 'README.xx.md')]) == 0
    printed = capsys.readouterr().out
    assert printed == '[\n  "-projekt",\n  "\\ufe0fgrenzen",\n  "alt",\n  "notes",\n  "notes-1"\n]\n'

    # What it prints is what the list of published anchors takes for that file.
    (tmp_path / 'published.json').write_text(f'{{"README.xx.md": {printed}}}', encoding='utf-8')
    published = checker.load_published(tmp_path / 'published.json')
    assert published == {'README.xx.md': ['-projekt', '\N{VARIATION SELECTOR-16}grenzen', 'alt', 'notes', 'notes-1']}
    assert checker.Checker(tmp_path, ['README.xx.md'], published).run() == []


def test_the_command_escapes_what_does_not_show_as_json_does():
    anchors = [f'a{chr(0xE0100)}', f'b{chr(0xFE0F)}', 'c\N{ZERO WIDTH JOINER}', f'd{chr(0xE0001)}', '"範例"']

    printed = checker.as_json(anchors)

    assert json.loads(printed) == anchors
    assert '範例' in printed
    assert all(character.isprintable() or character == '\n' for character in printed)
    assert not any(chr(code) in printed for code in (0xE0100, 0xFE0F))


def test_the_command_fails_for_a_file_whose_anchors_it_cannot_read(tmp_path, capsys):
    assert checker.main(['--anchors', str(tmp_path / 'gone.md')]) == 2
    assert f'error: cannot read {tmp_path / "gone.md"}' in capsys.readouterr().err
