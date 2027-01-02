"""Approved Markdown sections, reloaded when files change."""

from dataclasses import dataclass
from collections import Counter
from datetime import datetime, timezone
from functools import cached_property
import logging
from math import log1p
from pathlib import Path
import re
import time
import tomllib

from ..conversation.context import estimate_tokens


LOGGER = logging.getLogger(__name__)
VISIBILITIES = frozenset({"public", "lead", "lead_plus", "core", "recruiter", "cwl_helper", "examiner"})
STATUSES = frozenset({"approved", "draft", "retired"})
SECTION_TOKEN_TARGET = 1_500
HEADING_SEPARATOR = " › "


def _words(text):
    """Normalize whole words and regular English plurals without dependencies."""
    words = []
    for word in re.findall(r"\w+", text.casefold()):
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith(("sses", "shes", "ches", "xes", "zes")):
            word = word[:-2]
        elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
            word = word[:-1]
        words.append(word)
    return tuple(words)


def _stem(word):
    """Fold -ing, -ed and a final -e, so post, posts, posted and posting are one word."""
    for suffix in ("ing", "ed"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            word = word[:-len(suffix)]
            if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


_LONG_LINE = 240


def _lines(body):
    """Each non-empty line of a section; a long paragraph line is cut into sentences."""
    for line in body.splitlines():
        line = line.strip()
        if len(line) > _LONG_LINE:
            yield from (sentence for sentence in re.split(r"(?<=[.!?])\s+", line) if sentence)
        elif line:
            yield line


_STOP_WORDS = frozenset(_words(
    "a about above after again against all am an and any are as at be because been before "
    "being below between both but by can could did do does doing down during each few for "
    "from further had has have having he her here hers herself him himself his how i if in "
    "into is it its itself just me more most my myself no nor not of off on once only or "
    "other our ours ourselves out over own same she should so some such than that the their "
    "theirs them themselves then there these they this those through to too under until up "
    "very was we were what when where which while who whom why will with would you your "
    "yours yourself yourselves s t don doesn didn isn aren wasn weren won wouldn couldn "
    "shouldn hasn haven hadn mustn d ll m re ve"
))


def _bm25(frequency, length, average_length):
    """Saturate term frequency and normalize field length (k1=1.2, b=0.75)."""
    return 2.2 * frequency / (frequency + 1.2 * (0.25 + 0.75 * length / average_length))


def _literal(text):
    return " ".join(text.strip().strip("`").casefold().split())


def _inline_code(text):
    return frozenset(_literal(item) for item in text.split("`")[1:-1:2] if item.strip())


def _heading_at(title, depth):
    return HEADING_SEPARATOR.join(title.split(HEADING_SEPARATOR, depth)[:depth])


@dataclass(frozen=True)
class KnowledgeSection:
    title: str
    body: str
    visibility: str = "public"
    file_name: str = ""
    always_loaded: bool = False
    part: int = 1
    parts: int = 1
    applicability: str = ""

    @property
    def file_path(self):
        """A heading qualified by the file shown above it in the index."""
        return self.file_name + HEADING_SEPARATOR + self.title

    # Only cache text-derived features on this revision of a section. Which
    # sections match, their scores and their positions depend on the audience.
    @cached_property
    def heading_only(self):
        """A separate search document for finding private topics without their text."""
        return KnowledgeSection(self.title, "", self.visibility, self.file_name)

    @cached_property
    def search_fields(self):
        words = _words(self.title)
        title = Counter(word for word in words if word not in _STOP_WORDS)
        body = Counter(word for word in _words(self.body) if word not in _STOP_WORDS)
        return words, title, body

    @cached_property
    def heading_literals(self):
        leaf = self.title.rsplit(HEADING_SEPARATOR, 1)[-1]
        return frozenset((_literal(leaf), *_inline_code(leaf)))

    @cached_property
    def body_literals(self):
        return _inline_code(self.body)

    @cached_property
    def search_lines(self):
        lines = [(line, frozenset(_stem(word) for word in _words(line)), _inline_code(line), None)
                 for line in _lines(self.body)]
        if self.body and HEADING_SEPARATOR in self.title:
            # Include a command named only in its heading. Count the bot
            # name for context only if this same query matches the leaf.
            leaf = self.title.rsplit(HEADING_SEPARATOR, 1)[-1]
            lines.append((leaf, frozenset(_stem(word) for word in self.search_fields[0]),
                          self.heading_literals - self.body_literals,
                          frozenset(_stem(word) for word in _words(leaf))))
        return tuple(lines)


@dataclass(frozen=True, slots=True)
class KnowledgeCatalog:
    observed_at: str
    active_sections: tuple[KnowledgeSection, ...]
    store_status: str = "available"

    def matching_titles(self, sections, titles):
        """Open full paths, or a leaf title identifying one visible section path."""
        # Index only the supplied sections so hidden paths cannot affect a visible match.
        paths = {}
        leaves = {}
        for section in sections:
            path = section.title.casefold()
            paths.setdefault(path, []).append(section)
            paths.setdefault(section.file_path.casefold(), []).append(section)
            leaf = path.rsplit(HEADING_SEPARATOR, 1)[-1]
            leaves.setdefault(leaf, set()).add((section.file_name, path))

        selected = {}
        for title in dict.fromkeys(value.casefold() for value in titles):
            if title not in paths:
                matches = leaves.get(title, ())
                if len(matches) != 1:
                    continue
                _, title = next(iter(matches))
            for section in paths[title]:
                selected[section] = None
        return tuple(selected)

    def directory(self, sections, parent):
        """List the visible topics in a file, or the children of one full path."""
        key = parent.casefold()
        entries = {}
        parents = set()
        for section in sections:
            path = section.title
            if section.file_name.casefold() == key:
                depth = 2
            elif path.casefold().startswith(key + HEADING_SEPARATOR):
                depth = parent.count(HEADING_SEPARATOR) + 2
            elif section.file_path.casefold().startswith(key + HEADING_SEPARATOR):
                depth = parent.count(HEADING_SEPARATOR) + 1
            else:
                continue
            title = _heading_at(path, depth)
            if HEADING_SEPARATOR in path:
                parents.add((section.file_name, _heading_at(path, 1)))
            row = entries.setdefault((section.file_name, title), {
                "title": title, "has_text": False, "has_children": False, "visibility": section.visibility})
            row["has_text" if title == path else "has_children"] = True
        for key in entries.keys() & parents:
            entries[key]["has_children"] = True
        return tuple(entries.values())

    def select(self, sections, *, titles=(), query="", descendants=False):
        """Open exact headings. A search may span a whole file or heading branch."""
        sections = tuple(sections)
        if not titles:
            return self.search(sections, query=query, limit=None), (
                "lexical_ranked" if query.strip() else "browse")
        exact = self.matching_titles(sections, titles)
        keys = {value.casefold() for value in titles}
        prefixes = tuple(key + HEADING_SEPARATOR for key in keys) if query.strip() or descendants else ()
        contained = tuple(section for section in sections if section.file_name.casefold() in keys
                          or section.title.casefold().startswith(prefixes)
                          or section.file_path.casefold().startswith(prefixes))
        selected = tuple(dict.fromkeys((*exact, *contained)))
        if query.strip() and contained:
            # A parent can have its own introduction. Rank it on the same
            # terms as its children instead of always putting it first.
            return self.search(selected, query=query, limit=None), "lexical_ranked"
        return selected, "exact_titles"

    def search(self, sections, *, query="", limit=8):
        phrase = _words(query)
        sections = tuple(sections)
        if not phrase:
            return sections[:limit]
        words = set(phrase) - _STOP_WORDS
        literal = _literal(query)
        documents = [(section, *section.search_fields) for section in sections]
        if not documents:
            return ()
        average_title = sum(title.total() for _, _, title, _ in documents) / len(documents) or 1
        average_body = sum(body.total() for _, _, _, body in documents) / len(documents) or 1
        frequencies = Counter(word for _, _, title, body in documents for word in words
                              if word in title or word in body)
        weights = {word: log1p((len(documents) - count + 0.5) / (count + 0.5))
                   for word, count in frequencies.items()}
        ranked = []
        for index, (section, title_words, title, body) in enumerate(documents):
            title_length, body_length = title.total(), body.total()
            score = sum(weight * (
                3 * _bm25(title[word], title_length, average_title)
                + _bm25(body[word], body_length, average_body))
                for word, weight in weights.items() if word in title or word in body)
            # Preserve short command names even if they contain stop words.
            heading = phrase == title_words or literal in section.heading_literals
            exact = literal in section.body_literals
            if heading or exact or score:
                ranked.append((-heading, -exact, -score, index, section))
        return tuple(item[-1] for item in sorted(ranked)[:limit])

    def matching_lines(self, sections, searches):
        """Matching text and headings as (section, line), best first.

        Inline command names match literally, even if a word would otherwise be
        ignored. Other hits need two terms, or one for a single-word search.
        """
        sections = tuple(sections)
        queries = []
        literals = set()
        for search in dict.fromkeys(searches):
            literals.add(_literal(search))
            terms = frozenset(_stem(word) for word in _words(search) if word not in _STOP_WORDS)
            queries.append((search, terms))
        searched = frozenset().union(*(terms for _, terms in queries))
        rank = {}
        for search, _ in queries:
            for position, section in enumerate(self.search(sections, query=search, limit=None)):
                rank[section] = min(rank.get(section, position), position)
        found = []
        for order, section in enumerate(sections):
            for number, (line, present, code, leaf) in enumerate(section.search_lines):
                exact = not code.isdisjoint(literals)
                counts = [(len(terms & present), min(2, len(terms))) for _, terms in queries
                          if terms and (leaf is None or not terms.isdisjoint(leaf))]
                if exact or any(count >= needed for count, needed in counts):
                    best = max((count for count, _ in counts), default=0)
                    found.append((-exact, -best, -len(searched & present), rank.get(section, len(sections)),
                                  order, number, section, line))
        found.sort(key=lambda item: item[:-2])
        return tuple(item[-2:] for item in found)

    def visible_sections(self, levels=()):
        return tuple(section for section in self.active_sections
                     if section.visibility == "public" or section.visibility in levels)

    def log_reload(self, counts):
        notes, index = select_visible_notes(self.visible_sections(VISIBILITIES))
        core = "\n\n".join(format_note_section(note) for note in notes)
        LOGGER.info("Community knowledge loaded: %d files, %d sections; "
                    "up to %d core sections (%d tokens) + %d index tokens",
                    len(counts), sum(counts.values()), len(notes),
                    estimate_tokens(core), estimate_tokens(index))


def select_visible_notes(sections, variant="core"):
    """The notes carried in full and the top two levels of each visible file."""
    if variant == "all":
        return list(sections), ""
    return ([section for section in sections if section.file_name.startswith(("core", "clan-profiles", "culture"))],
            _note_index(sections))


def format_note_section(note):
    return f"### {note.title} ({note.file_name})\n{note.body}"


def _note_index(sections):
    files = {}
    for section in sections:
        title = _heading_at(section.title, 2)
        titles = files.setdefault(section.file_name, {})
        titles[title] = titles.get(title, False) or title != section.title
    if not files:
        return ""
    lines = ["Notes by file. In search_approved_knowledge, open titles or search any depth. "
             "For a branch (+), pass its full path without the + as directory to list topics or as titles with a query."]
    for name, titles in files.items():
        lines.append(f"{name}:")
        lines.extend(f"- {title}{' +' if branch else ''}" for title, branch in titles.items())
    return "\n".join(lines)


class KnowledgeStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self._checked_at = float("-inf")
        self._signature = None
        self._catalog = KnowledgeCatalog(datetime.now(timezone.utc).isoformat(), (), "unavailable")

    def load(self):
        now = time.monotonic()
        if now - self._checked_at < 60:
            return self._catalog
        self._checked_at = now
        try:
            if not self.directory.is_dir():
                raise OSError("Knowledge directory is unavailable")
            paths = sorted(self.directory.glob("*.md"), key=lambda path: path.name.casefold())
            signature = tuple(
                (path.name, path.stat().st_mtime_ns, path.stat().st_size) for path in paths
            )
        except OSError:
            LOGGER.exception("Cannot inspect community knowledge files")
            self._signature = None
            self._catalog = KnowledgeCatalog(datetime.now(timezone.utc).isoformat(), (), "unavailable")
            return self._catalog
        if signature == self._signature:
            return self._catalog
        sections, counts, incomplete = [], {}, False
        for path in paths:
            counts[path.name] = 0
            try:
                if path.is_symlink() or path.stat().st_size > 1024 * 1024:
                    raise ValueError("Knowledge file exceeds its size bound or is a symlink")
                parsed = tuple(_parse(path))
                sections.extend(parsed)
                counts[path.name] = len(parsed)
            except (OSError, UnicodeError, ValueError):
                incomplete = True
                LOGGER.exception("Cannot read community knowledge: %s", path.name)
        catalog = KnowledgeCatalog(datetime.now(timezone.utc).isoformat(), tuple(sections),
                                   "partial" if incomplete else "available")
        catalog.log_reload(counts)
        self._signature = signature
        self._catalog = catalog
        return self._catalog


def _parse(path):
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    metadata = {}
    if text.startswith("+++\n"):
        marker = re.search(r"^\+\+\+\s*$", text[4:], re.MULTILINE)
        if marker is None:
            raise ValueError("Knowledge front matter is not closed")
        metadata = tomllib.loads(text[4:4 + marker.start()])
        text = text[4 + marker.end():].lstrip("\n")
    visibility = metadata.get("visibility", "public")
    status = metadata.get("status", "approved")
    always_loaded = metadata.get("always_loaded", False)
    if visibility not in VISIBILITIES or status not in STATUSES:
        raise ValueError("Invalid knowledge visibility or status")
    if type(always_loaded) is not bool:
        raise ValueError("Knowledge always_loaded must be a boolean")
    if status != "approved":
        return ()
    sections = []
    headings = []
    body = []
    fence = None

    def flush():
        content = "\n".join(body).strip()
        if not content:
            return
        title = HEADING_SEPARATOR.join(heading for _, heading in headings) or path.stem
        first_line = content.splitlines()[0]
        applicability = first_line.removeprefix('Applies to:').strip() if first_line.startswith('Applies to:') else ''
        chunks = _section_parts(title, content)
        sections.extend(KnowledgeSection(title, chunk, visibility, path.name, always_loaded,
                                         index, len(chunks), applicability)
                        for index, chunk in enumerate(chunks, 1))

    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            body.append(line)
            continue
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line) if fence is None else None
        if heading:
            flush()
            level = len(heading[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, heading[2]))
            body = []
        else:
            body.append(line)
    flush()
    return tuple(sections)


def _section_parts(title, body):
    """Keep paragraphs and fenced blocks whole, allowing one oversized block."""
    paragraphs, lines, fence = [], [], None
    for line in body.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
        if not line.strip() and fence is None:
            if lines:
                paragraphs.append("\n".join(lines))
                lines = []
        else:
            lines.append(line)
    if lines:
        paragraphs.append("\n".join(lines))
    chunks, current = [], ""
    for paragraph in paragraphs:
        combined = current + "\n\n" + paragraph if current else paragraph
        if current and estimate_tokens(title + "\n" + combined) > SECTION_TOKEN_TARGET:
            chunks.append(current)
            current = paragraph
        else:
            current = combined
    if current:
        chunks.append(current)
    return tuple(chunks)
