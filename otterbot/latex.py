"""
Read a paper from its LaTeX source: the full text (for the extraction agent and for
quote verification) and its tables (for deterministic value extraction).

This is a pragmatic parser for the table styles astronomers actually use
(AASTeX deluxetable, tabular, longtable, booktabs), not a TeX engine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

MAX_INPUT_DEPTH = 5


@dataclass
class Table:
    id: str  # "T1", "T2", ... in document order
    caption: str
    label: str | None
    header: list[list[str]]  # header rows, cells cleaned
    rows: list[list[str]]  # data rows, cells cleaned
    groups: list[str | None]  # per data row: the last full-width label row above
    source: str  # file name
    line: int  # line in `source` where the table starts
    notes: str = ""
    url: str | None = None  # where a downloaded data file came from

    @property
    def columns(self) -> list[str]:
        """One label per column, joining multi-row headers"""
        n = max([len(r) for r in self.rows + self.header] or [0])
        cols = []
        for j in range(n):
            parts = [h[j] for h in self.header if j < len(h) and h[j]]
            cols.append(" ".join(parts).strip())
        return cols

    def describe(self, max_rows: int = 8) -> str:
        """Compact text rendering for the extraction agent"""
        lines = [f"[{self.id}] {self.caption}".strip()]
        if self.label:
            lines.append(f"label: {self.label}")
        lines.append(f"source: {self.source} line {self.line}")
        if self.url:
            lines.append(f"downloaded from: {self.url}")
        lines.append(f"rows: {len(self.rows)}")
        lines.append(
            "columns: " + " | ".join(f"{j}:{c}" for j, c in enumerate(self.columns))
        )
        for i, (r, g) in enumerate(zip(self.rows[:max_rows], self.groups)):
            prefix = f"  row {i}" + (f" [group: {g}]" if g else "")
            lines.append(f"{prefix}: " + " | ".join(r))
        if len(self.rows) > max_rows:
            lines.append(f"  ... {len(self.rows) - max_rows} more rows")
        if self.notes:
            lines.append(f"notes: {self.notes}")
        return "\n".join(lines)


# The order sections are given to the extraction agent in, best first; every
# other kind (front, intro, references, other) comes after these. Sections of
# the same priority keep document order.
SECTION_PRIORITY = {
    "tables": 1,
    "methods": 2,
    "appendix": 3,
    "results": 4,
    "analysis": 4,
    "discussion": 4,
    "conclusions": 5,
}


@dataclass
class Section:
    title: str  # the heading as written ("" before the first heading)
    kind: str  # tables, methods, appendix, results, analysis, conclusions, ...
    text: str  # '<file>:<line>: text' lines, as in Paper.text
    number: int  # position in the document

    @property
    def priority(self) -> int:
        return SECTION_PRIORITY.get(self.kind, len(SECTION_PRIORITY) + 1)

    @property
    def name(self) -> str:
        return self.title or _KIND_NAMES.get(self.kind, self.kind)


_KIND_NAMES = {
    "front": "front matter",
    "tables": "LaTeX tables",
    "references": "references",
}


@dataclass
class Paper:
    text: str  # cleaned body text, one source line per line
    tables: list[Table] = field(default_factory=list)
    main_file: str = ""
    abstract: str = ""  # from the source, so triage needs no ADS abstract
    sections: list[Section] = field(default_factory=list)  # the text, split up


# ---------------------------------------------------------------------------
# source assembly


def strip_comments(s: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", s)


def find_main_tex(src: Path) -> Path | None:
    cands = [p for p in src.rglob("*.tex") if "\\documentclass" in _read(p)]
    if not cands:
        texs = sorted(src.rglob("*.tex"), key=lambda p: p.stat().st_size)
        return texs[-1] if texs else None
    # prefer the one with \begin{document} and the most content
    cands.sort(key=lambda p: ("\\begin{document}" in _read(p), p.stat().st_size))
    return cands[-1]


def _read(p: Path) -> str:
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def assemble(main: Path, root: Path, depth: int = 0) -> list[tuple[str, int, str]]:
    """
    Inline \\input / \\include. Returns (file, line number, text) for every line,
    so later steps can cite where text came from.
    """
    out = []
    here = main.relative_to(root).as_posix()
    for i, line in enumerate(_read(main).splitlines(), start=1):
        line = strip_comments(line)
        m = re.search(r"\\(?:input|include)\s*\{?\s*([^}\s]+)\s*\}?", line)
        if m and depth < MAX_INPUT_DEPTH:
            name = m.group(1)
            target = (main.parent / name).resolve()
            if not target.suffix:
                target = target.with_suffix(".tex")
            if target.is_relative_to(root.resolve()) and target.exists():
                out.append((here, i, line[: m.start()]))
                out += assemble(target, root, depth + 1)
                out.append((here, i, line[m.end() :]))
                continue
        out.append((here, i, line))
    return out


# ---------------------------------------------------------------------------
# macros

_NEWCOMMAND = re.compile(
    r"\\(?:re)?newcommand\*?\s*\{?\s*\\([A-Za-z]+)\s*\}?\s*(?:\[0\])?\s*\{"
)
_DEF = re.compile(r"\\def\s*\\([A-Za-z]+)\s*\{")


def _braced(s: str, start: int) -> tuple[str, int] | None:
    """s[start] == '{'; return (contents, index after closing brace)"""
    depth = 0
    for k in range(start, len(s)):
        if s[k] == "{" and (k == 0 or s[k - 1] != "\\"):
            depth += 1
        elif s[k] == "}" and s[k - 1] != "\\":
            depth -= 1
            if depth == 0:
                return s[start + 1 : k], k + 1
    return None


def find_macros(src: str) -> dict[str, str]:
    """Zero-argument macros: \\newcommand{\\at}{AT\\,2019dsg}, \\def\\at{...}"""
    macros = {}
    for rx in (_NEWCOMMAND, _DEF):
        for m in rx.finditer(src):
            body = _braced(src, m.end() - 1)
            if body is not None and "#" not in body[0]:
                macros[m.group(1)] = body[0]
    return macros


def expand_macros(s: str, macros: dict[str, str], passes: int = 3) -> str:
    if not macros:
        return s
    rx = re.compile(r"\\(" + "|".join(map(re.escape, macros)) + r")(?![A-Za-z])")
    for _ in range(passes):
        new = rx.sub(lambda m: macros[m.group(1)], s)
        if new == s:
            break
        s = new
    return s


# ---------------------------------------------------------------------------
# cell and text cleaning

_DROP_CMDS = (
    "tablenotemark",
    "footnotemark",
    "label",
    "phantom",
    "hphantom",
    "vphantom",
    "hspace",
    "vspace",
    "cite",
    "citep",
    "citet",
    "ref",
)
_KEEP_ARG_CMDS = (
    "textbf",
    "textit",
    "emph",
    "mathrm",
    "mathbf",
    "text",
    "textrm",
    "rm",
    "it",
    "bf",
    "textsc",
    "mbox",
    "colhead",
    "multirow",
    "makecell",
    "underline",
    "texttt",
)
_SYMBOLS = {
    r"\pm": "±",
    r"\mp": "∓",
    r"\lesssim": "<",
    r"\gtrsim": ">",
    r"\leq": "<",
    r"\geq": ">",
    r"\le": "<",
    r"\ge": ">",
    r"\textless": "<",
    r"\textgreater": ">",
    r"\sigma": "σ",
    r"\nu": "ν",
    r"\lambda": "λ",
    r"\mu": "μ",
    r"\alpha": "α",
    r"\delta": "δ",
    r"\Delta": "Δ",
    r"\odot": "☉",
    r"\times": "×",
    r"\cdot": "·",
    r"\AA": "Å",
    r"\%": "%",
    r"\&": "&",
    r"\_": "_",
    r"\nodata": "",
    r"\dots": "",
    r"\ldots": "",
    r"\cdots": "",
}


def clean(s: str) -> str:
    """LaTeX fragment -> plain text"""
    # \multirow{3}*{x}, \multirow{3}{*}{x}, \multirow[t]{3}{2cm}{x} -> {x}
    s = re.sub(
        r"\\multirow\s*(\[[^\]]*\])?\s*\{[^{}]*\}\s*(\[[^\]]*\])?\s*(\*|\{[^{}]*\})"
        r"\s*(\[[^\]]*\])?\s*",
        "",
        s,
    )
    s = re.sub(r"\\substack\{\s*([+-][^{}\\]*)\\\\\s*([+-][^{}]*)\}", r" +\1/\2", s)
    s = s.replace("\\,", " ").replace("\\;", " ").replace("\\!", "").replace("~", " ")
    s = s.replace("\\ ", " ")
    for k, v in sorted(_SYMBOLS.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(re.escape(k) + r"(?![A-Za-z])", v, s)
    # superscript/subscript asymmetric errors: ^{+0.1}_{-0.2} -> +0.1/-0.2
    s = re.sub(r"\^\{\s*([+-][^{}]*)\}\s*_\{\s*([+-][^{}]*)\}", r" +\1/\2", s)
    s = re.sub(r"_\{\s*([+-][^{}]*)\}\s*\^\{\s*([+-][^{}]*)\}", r" +\2/\1", s)
    s = s.replace("+ +", "+").replace("++", "+")
    # footnote superscripts without digits: ^{\dagger*}, ^a, ^{b,c}
    s = re.sub(r"\^\{[^{}0-9]*\}", "", s)
    # degree and prime signs, before other superscripts are dropped
    s = re.sub(r"\^?\{?\\circ\}?", "°", s)
    s = re.sub(r"\^?\{?\\prime\\prime\}?", "''", s)
    s = re.sub(r"\^?\{?\\prime\}?", "'", s)
    s = re.sub(r"\^(\\[A-Za-z]+|[a-zA-Z*])", "", s)
    for c in _DROP_CMDS:
        s = re.sub(r"\\" + c + r"\*?\s*(\[[^\]]*\])?\s*\{[^{}]*\}", "", s)
    for _ in range(3):
        for c in _KEEP_ARG_CMDS:
            s = re.sub(r"\\" + c + r"\s*(\{[^{}]*\}\s*)*?\{([^{}]*)\}", r"\2", s)
    s = re.sub(r"\{\\(?:bf|it|rm|em|sc|tt)\s+([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|cline\{[^}]*\})", "", s)
    s = re.sub(r"\\[A-Za-z]+\*?", "", s)  # any remaining command names
    s = s.replace("$", "").replace("{", "").replace("}", "").replace("^", "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


# ---------------------------------------------------------------------------
# tables

_ENV = re.compile(r"\\begin\{(deluxetable\*?|table\*?|longtable\*?|sidewaystable\*?)\}")


def _env_body(text: str, start: int, name: str) -> tuple[str, int]:
    end_tag = f"\\end{{{name}}}"
    end = text.find(end_tag, start)
    if end < 0:
        return text[start:], len(text)
    return text[start:end], end + len(end_tag)


def _split_rows(body: str) -> list[str]:
    """Split on \\\\ row breaks that are not inside braces (e.g. \\substack)"""
    body = re.sub(r"\\tablebreak", "", body)
    rows, depth, cur, k = [], 0, "", 0
    while k < len(body):
        ch = body[k]
        if ch == "{" and (k == 0 or body[k - 1] != "\\"):
            depth += 1
        elif ch == "}" and (k == 0 or body[k - 1] != "\\"):
            depth -= 1
        if depth <= 0 and body.startswith("\\\\", k):
            rows.append(cur)
            cur = ""
            k += 2
            m = re.match(r"\s*\[[^\]]*\]", body[k:])  # \\[2pt]
            if m:
                k += m.end()
            continue
        cur += ch
        k += 1
    rows.append(cur)
    return rows


def _split_cells(row: str) -> list[str]:
    cells, depth, cur = [], 0, ""
    for k, ch in enumerate(row):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        if ch == "&" and depth == 0 and (k == 0 or row[k - 1] != "\\"):
            cells.append(cur)
            cur = ""
        else:
            cur += ch
    cells.append(cur)
    return cells


def _expand_multicolumn(cells: list[str]) -> tuple[list[str], bool]:
    """Expand \\multicolumn{n}{..}{x} into n cells. Returns (cells, is_full_width)"""
    out, spans = [], []
    for c in cells:
        m = re.match(r"\s*\\multicolumn\{(\d+)\}\{[^}]*\}\{(.*)\}\s*$", c, re.S)
        if m:
            n = int(m.group(1))
            out += [m.group(2)] + [""] * (n - 1)
            spans.append(n)
        else:
            out.append(c)
            spans.append(1)
    return out, len(cells) == 1 and spans[0] > 1


_RULES = re.compile(r"\\(hline|toprule|midrule|bottomrule|cline\{[^}]*\})")


def _parse_rows(raw_rows: list[str]):
    """Clean rows; full-width multicolumn rows become group labels"""
    rows, groups, group = [], [], None
    for raw in raw_rows:
        raw = _RULES.sub("", raw)
        if not raw.strip() or not clean(raw).strip():
            continue
        cells, full = _expand_multicolumn(_split_cells(raw))
        cleaned = [clean(c) for c in cells]
        if full:
            group = cleaned[0]
            continue
        rows.append(cleaned)
        groups.append(group)
    return rows, groups


def _deluxetable(body: str):
    cap = re.search(r"\\tablecaption\s*\{", body)
    caption = clean(_braced(body, cap.end() - 1)[0]) if cap else ""
    head = re.search(r"\\tablehead\s*\{", body)
    header = []
    if head:
        hb = _braced(body, head.end() - 1)[0]
        if "\\colhead" in hb:
            # \colhead{a} & \colhead{b} \\ (possibly several rows)
            for hrow in _split_rows(hb):
                cells, _ = _expand_multicolumn(_split_cells(hrow))
                if any(clean(c) for c in cells):
                    header.append([clean(c) for c in cells])
        else:
            for hrow in _split_rows(hb):
                cells, _ = _expand_multicolumn(_split_cells(hrow))
                if any(clean(c) for c in cells):
                    header.append([clean(c) for c in cells])
    m0 = body.find("\\startdata")
    m1 = body.find("\\enddata")
    data = (
        body[m0 + len("\\startdata") : m1 if m1 > 0 else len(body)] if m0 >= 0 else ""
    )
    rows, groups = _parse_rows(_split_rows(data))
    notes = ""
    for nm in re.finditer(
        r"\\(?:tablecomments|tablenotetext|tablerefs)\s*(\{[^}]*\})?\s*\{", body
    ):
        b = _braced(body, nm.end() - 1)
        if b:
            notes += " " + clean(b[0])
    return caption, header, rows, groups, notes.strip()


_LT_MARK = re.compile(r"\\(endfirsthead|endhead|endfoot|endlastfoot)\b")


def _longtable_sections(inner: str) -> str:
    r"""
    A longtable repeats its header on every page and may have footers:
    ``first header \endfirsthead  repeated header \endhead  footer \endfoot
    data``. Keep the first header and the data, joined by a header break.
    """
    marks = list(_LT_MARK.finditer(inner))
    if not marks:
        return inner
    names = [m.group(1) for m in marks]
    head_mark = "endfirsthead" if "endfirsthead" in names else "endhead"
    hm = marks[names.index(head_mark)] if head_mark in names else None
    header = inner[: hm.start()] if hm else ""
    data = inner[marks[-1].end() :]
    return header + "\n\\midrule\n" + data


def _tabular(body: str):
    cap = re.search(r"\\caption\s*(\[[^\]]*\])?\s*\{", body)
    caption = clean(_braced(body, cap.end() - 1)[0]) if cap else ""
    tm = re.search(r"\\begin\{(tabular\*?|tabularx|longtable)\}", body)
    inner = body
    if tm:
        inner = body[tm.end() :]
        # skip the column spec argument(s)
        inner = re.sub(
            r"^\s*(\{[^{}]*\}\s*)?\{([^{}]|\{[^{}]*\})*\}", "", inner, count=1
        )
        endm = re.search(r"\\end\{" + re.escape(tm.group(1)) + r"\}", inner)
        inner = inner[: endm.start()] if endm else inner
    inner = re.sub(r"\\caption\s*\{.*?\}\s*\\\\", "", inner, flags=re.S)
    inner = _longtable_sections(inner)
    # header = everything before the first \midrule (booktabs) or the
    # second \hline, if present
    split_at = None
    mm = re.search(r"\\midrule", inner)
    if mm:
        split_at = mm.start()
    else:
        hl = [m.start() for m in re.finditer(r"\\hline", inner)]
        if len(hl) >= 2:
            split_at = hl[1]
    if split_at is not None:
        head_rows, data_rows = (
            _split_rows(inner[:split_at]),
            _split_rows(inner[split_at:]),
        )
    else:
        head_rows, data_rows = [], _split_rows(inner)
        # first row is a header if it has no digits
        first = [r for r in data_rows if clean(r)]
        if first and not re.search(r"\d", clean(first[0])):
            head_rows, data_rows = (
                [first[0]],
                data_rows[data_rows.index(first[0]) + 1 :],
            )
    header = []
    for h in head_rows:
        h = _RULES.sub("", h)
        cells, _ = _expand_multicolumn(_split_cells(h))
        if any(clean(c) for c in cells):
            header.append([clean(c) for c in cells])
    rows, groups = _parse_rows(data_rows)
    notes = ""
    tn = re.search(r"\\begin\{tablenotes\}(.*?)\\end\{tablenotes\}", body, re.S)
    if tn:
        notes = clean(tn.group(1))
    return caption, header, rows, groups, notes


def parse_tables(lines: list[tuple[str, int, str]], macros: dict) -> list[Table]:
    text = "\n".join(t for _, _, t in lines)
    offsets, pos = [], 0
    for _, _, t in lines:
        offsets.append(pos)
        pos += len(t) + 1

    def where(index: int):
        lo, hi = 0, len(offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if offsets[mid] <= index:
                lo = mid
            else:
                hi = mid - 1
        return lines[lo][0], lines[lo][1]

    tables, k = [], 0
    pos = 0
    while True:
        m = _ENV.search(text, pos)
        if not m:
            break
        name = m.group(1)
        body, pos = _env_body(text, m.end(), name)
        body = expand_macros(body, macros)
        if name.startswith("deluxetable"):
            cap, header, rows, groups, notes = _deluxetable(body)
        else:
            if not re.search(
                r"\\begin\{(tabular|longtable)", body
            ) and not name.startswith("longtable"):
                continue
            cap, header, rows, groups, notes = _tabular(
                body
                if not name.startswith("longtable")
                else "\\begin{longtable}" + body
            )
        if not rows:
            continue
        lab = re.search(r"\\label\{([^}]*)\}", body)
        k += 1
        src, line = where(m.start())
        tables.append(
            Table(
                id=f"T{k}",
                caption=cap,
                label=lab.group(1) if lab else None,
                header=header,
                rows=rows,
                groups=groups,
                source=src,
                line=line,
                notes=notes,
            )
        )
    return tables


def _document_lines(lines: list[tuple[str, int, str]]):
    """The (file, line, raw text) lines of the document body, with preamble titles"""
    in_doc = False
    have_begin = any("\\begin{document}" in t for _, _, t in lines)
    for f, i, t in lines:
        if "\\begin{document}" in t:
            in_doc = True
            continue
        if "\\end{document}" in t:
            break
        if have_begin and not in_doc:
            # keep the AASTeX front matter (title/abstract live after begin{document}
            # normally, but keep preamble titles too)
            if "\\title" not in t:
                continue
        yield f, i, t


def body_text(lines: list[tuple[str, int, str]], macros: dict) -> str:
    """The paper text, cleaned, as '<file>:<line>: text' lines (blank lines dropped)"""
    out = []
    for f, i, t in _document_lines(lines):
        c = clean(expand_macros(t, macros))
        if c:
            out.append(f"{f}:{i}: {c}")
    return "\n".join(out)


_SECTION = re.compile(r"\\section\*?\s*(?:\[[^\]]*\])?\s*\{")
_APPENDIX = re.compile(r"\\appendix(?![a-zA-Z])|\\begin\{appendix\}")
_BIBLIOGRAPHY = re.compile(r"\\begin\{thebibliography\}")
_TABLE_END = re.compile(
    r"\\end\{(deluxetable\*?|table\*?|longtable\*?|sidewaystable\*?)\}"
)
# heading -> kind, first match wins
_HEADING_KINDS = [
    ("references", re.compile(r"^(references|bibliography)$", re.I)),
    ("intro", re.compile(r"introduc", re.I)),
    (
        "methods",
        re.compile(
            r"observ|\bdata\b|reduction|method|photometr|follow.?up|instrument|"
            r"monitoring|campaign|imaging",
            re.I,
        ),
    ),
    ("results", re.compile(r"result", re.I)),
    ("analysis", re.compile(r"analys", re.I)),
    ("discussion", re.compile(r"discuss", re.I)),
    ("conclusions", re.compile(r"conclu|summary", re.I)),
]


def heading_kind(title: str) -> str:
    for kind, rx in _HEADING_KINDS:
        if rx.search(title):
            return kind
    return "other"


def split_sections(lines: list[tuple[str, int, str]], macros: dict) -> list[Section]:
    """
    The body text cut at each \\section, with each part's kind from its heading.
    Table environments are taken out of the section they sit in and gathered into
    one "tables" section; everything after \\appendix is "appendix", and the
    bibliography is "references".
    """
    parts: list[list] = [["", "front", []]]  # title, kind, text lines
    tables: list[str] = []
    in_appendix = False
    table_env = None  # the table environment we are inside, if any

    for f, i, t in _document_lines(lines):
        c = clean(expand_macros(t, macros))
        line = f"{f}:{i}: {c}" if c else None
        if table_env is None and (m := _ENV.search(t)):
            table_env = m.group(1)
        if table_env is not None:
            if line:
                tables.append(line)
            end = _TABLE_END.search(t)
            if end and end.group(1) == table_env:
                table_env = None
            continue
        if _APPENDIX.search(t):
            in_appendix = True
        if m := _SECTION.search(t):
            got = _braced(t, m.end() - 1)
            title = clean(expand_macros(got[0] if got else t[m.end() :], macros))
            kind = "appendix" if in_appendix else heading_kind(title)
            if kind == "references":
                in_appendix = False
            parts.append([title, kind, []])
        elif _BIBLIOGRAPHY.search(t):
            in_appendix = False
            parts.append(["", "references", []])
        elif in_appendix and parts[-1][1] != "appendix":
            parts.append(["", "appendix", []])  # \\appendix before any heading
        if line:
            parts[-1][2].append(line)

    sections = []
    if tables:
        sections.append(Section("", "tables", "\n".join(tables), 0))
    for title, kind, text in parts:
        if text:
            sections.append(Section(title, kind, "\n".join(text), len(sections) + 1))
    return sections


def find_abstract(src: str, macros: dict) -> str:
    """The abstract environment, or A&A's \\abstract{..}{..}..., as plain text"""
    m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", src, re.S)
    if m:
        body = m.group(1)
    else:
        # A&A: \abstract{context}{aims}{methods}{results}{conclusions}
        m = re.search(r"\\abstract(?![a-zA-Z])", src)
        parts, k = [], m.end() if m else len(src)
        while (g := re.match(r"\s*\{", src[k:])) and len(parts) < 5:
            got = _braced(src, k + g.end() - 1)
            if got is None:
                break
            parts.append(got[0])
            k = got[1]
        body = " ".join(parts)
    return re.sub(r"\s+", " ", clean(expand_macros(body, macros))).strip()


def read_paper(src_dir: Path) -> Paper | None:
    """The paper's text and tables: LaTeX tables, then machine-readable files"""
    from .datafiles import read_datafiles

    src_dir = Path(src_dir).resolve()
    data_tables, data_text = read_datafiles(src_dir)
    main = find_main_tex(src_dir)
    if main is None:
        if not data_tables:
            return None
        text = "\n".join(data_text)
        return Paper(text=text, tables=data_tables, sections=_notes(text, 1))
    lines = assemble(main, src_dir)
    macros = find_macros("\n".join(t for _, _, t in lines))
    sections = split_sections(lines, macros)
    return Paper(
        text="\n".join([body_text(lines, macros), *data_text]),
        tables=parse_tables(lines, macros) + data_tables,
        main_file=main.relative_to(src_dir).as_posix(),
        abstract=find_abstract("\n".join(t for _, _, t in lines), macros),
        sections=sections + _notes("\n".join(data_text), len(sections) + 1),
    )


def _notes(text: str, number: int) -> list[Section]:
    """Title and note lines of machine-readable tables, which describe tables"""
    if not text:
        return []
    return [Section("machine-readable table notes", "tables", text, number)]
