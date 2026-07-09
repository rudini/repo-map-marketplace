#!/usr/bin/env python3
"""MCP server exposing get_repo_map: aider's repo-map algorithm, JS/TS only.

Reads a source tree (mounted read-only at REPOMAP_REPO_ROOT, default /repo),
extracts definition AND reference tags per file via tree-sitter, builds a
reference graph (files reference identifiers defined in other files), ranks
definitions with a personalized PageRank (networkx), then binary-searches the
largest set of ranked definitions that fits a token budget and renders them as
a collapsed tree. This mirrors https://aider.chat/docs/repomap.html
(see aider's RepoMap.get_ranked_tags). Parse results are cached in a sqlite db
under REPOMAP_CACHE_DIR (default /cache) keyed by path + mtime + size.
"""

import json
import math
import os
import posixpath
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import networkx as nx
import tree_sitter as ts
from mcp.server.fastmcp import FastMCP
from tree_sitter_language_pack import get_language

REPO_ROOT = Path(os.environ.get("REPOMAP_REPO_ROOT", "/repo")).resolve()
CACHE_DIR = Path(os.environ.get("REPOMAP_CACHE_DIR", "/cache")).resolve()
DEFAULT_MAX_TOKENS = 4096

IGNORED_DIRS = {
    ".git", "node_modules", "vendor", "dist", "build", "__pycache__",
    ".venv", "venv", ".mypy_cache", ".pytest_cache", "target", ".next",
    "coverage",
}

# Shared definition + reference tags valid in both the JS and TS grammars.
# (Heritage clauses differ between the two grammars, so they're appended below.)
_BASE_QUERY = r"""
(method_definition name: (property_identifier) @name.definition.method) @definition.method
(class_declaration name: (_) @name.definition.class) @definition.class
(class name: (_) @name.definition.class) @definition.class
(function_declaration name: (identifier) @name.definition.function) @definition.function
(generator_function_declaration name: (identifier) @name.definition.function) @definition.function
(lexical_declaration (variable_declarator name: (identifier) @name.definition.function value: [(arrow_function) (function_expression)])) @definition.function
(variable_declaration (variable_declarator name: (identifier) @name.definition.function value: [(arrow_function) (function_expression)])) @definition.function
(lexical_declaration (variable_declarator name: (identifier) @name.definition.constant value: [(object) (array)])) @definition.constant
(variable_declaration (variable_declarator name: (identifier) @name.definition.constant value: [(object) (array)])) @definition.constant
(call_expression function: (identifier) @name.reference.call) @reference.call
(call_expression function: (member_expression property: (property_identifier) @name.reference.call)) @reference.call
(new_expression constructor: (identifier) @name.reference.class) @reference.class
(pair value: (identifier) @name.reference.call) @reference.call
(import_specifier name: (identifier) @name.reference.import) @reference.import
(import_clause (identifier) @name.reference.import) @reference.import
(call_expression function: (import) arguments: (arguments (string (string_fragment) @name.reference.dynimport))) @reference.dynimport
"""

# JavaScript: base plus `extends` (JS grammar puts the parent directly under
# class_heritage; it has no `implements`).
_JS_QUERY = _BASE_QUERY + r"""
(class_heritage (identifier) @name.reference.class) @reference.class
"""

# TypeScript is a superset: base plus interfaces, type aliases, enums,
# signatures, abstract classes, type references, and TS-specific heritage
# clauses (extends_clause / implements_clause / extends_type_clause).
_TS_QUERY = _BASE_QUERY + r"""
(interface_declaration name: (type_identifier) @name.definition.interface) @definition.interface
(type_alias_declaration name: (type_identifier) @name.definition.type) @definition.type
(enum_declaration name: (identifier) @name.definition.enum) @definition.enum
(function_signature name: (identifier) @name.definition.function) @definition.function
(method_signature name: (property_identifier) @name.definition.method) @definition.method
(abstract_class_declaration name: (type_identifier) @name.definition.class) @definition.class
(type_annotation (type_identifier) @name.reference.type) @reference.type
(extends_clause (identifier) @name.reference.class) @reference.class
(implements_clause (type_identifier) @name.reference.type) @reference.type
(extends_type_clause (type_identifier) @name.reference.type) @reference.type
"""

# extension -> (tree-sitter-language-pack language name, tags query)
LANGUAGES = {
    ".js": ("javascript", _JS_QUERY),
    ".jsx": ("javascript", _JS_QUERY),
    ".mjs": ("javascript", _JS_QUERY),
    ".cjs": ("javascript", _JS_QUERY),
    ".ts": ("typescript", _TS_QUERY),
    ".mts": ("typescript", _TS_QUERY),
    ".cts": ("typescript", _TS_QUERY),
    ".tsx": ("tsx", _TS_QUERY),
}

_language_cache: dict[str, ts.Language] = {}
_parser_cache: dict[str, ts.Parser] = {}
_query_cache: dict[str, ts.Query] = {}


def _language_for(lang_name: str) -> ts.Language:
    if lang_name not in _language_cache:
        _language_cache[lang_name] = get_language(lang_name)
    return _language_cache[lang_name]


def _parser_for(lang_name: str) -> ts.Parser:
    if lang_name not in _parser_cache:
        _parser_cache[lang_name] = ts.Parser(_language_for(lang_name))
    return _parser_cache[lang_name]


def _query_for(lang_name: str, query_src: str) -> ts.Query:
    if lang_name not in _query_cache:
        _query_cache[lang_name] = _language_for(lang_name).query(query_src)
    return _query_cache[lang_name]


@dataclass(frozen=True)
class Tag:
    name: str
    role: str  # "def" | "ref"
    kind: str  # function | class | method | interface | type | enum | call
    line: int
    signature: str  # first line of the definition; "" for refs


def _first_line(text: str, limit: int = 160) -> str:
    """Signature text up to the opening brace/colon of the body, one line."""
    text = text.strip()
    cut = len(text)
    for stopper in ("{", ":\n", "\n"):
        idx = text.find(stopper)
        if idx != -1:
            cut = min(cut, idx)
    line = re.sub(r"\s+", " ", text[:cut]).strip().rstrip(":")
    if len(line) > limit:
        line = line[: limit - 1] + "…"
    return line


def extract_tags(source: bytes, lang_name: str, query_src: str) -> list[Tag]:
    parser = _parser_for(lang_name)
    tree = parser.parse(source)
    query = _query_for(lang_name, query_src)
    tags: list[Tag] = []
    for _pattern_idx, captures in query.matches(tree.root_node):
        name_key = next((k for k in captures if k.startswith("name.")), None)
        if not name_key:
            continue
        name_node = captures[name_key][0]
        role = "def" if ".definition." in name_key else "ref"
        kind = name_key.rsplit(".", 1)[1]
        name = source[name_node.start_byte : name_node.end_byte].decode("utf-8", "replace")
        if role == "def":
            span_key = next((k for k in captures if k.startswith("definition.")), None)
            span = captures[span_key][0] if span_key else name_node
            sig = _first_line(source[span.start_byte : span.end_byte].decode("utf-8", "replace"))
            line = span.start_point[0] + 1
        else:
            sig = ""
            line = name_node.start_point[0] + 1
        tags.append(Tag(name=name, role=role, kind=kind, line=line, signature=sig))
    return tags


class TagCache:
    """sqlite-backed cache of per-file tags, keyed by path + mtime + size."""

    def __init__(self, cache_dir: Path):
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = cache_dir / "repomap_cache.sqlite3"
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS tags ("
            "path TEXT PRIMARY KEY, mtime REAL, size INTEGER, data TEXT)"
        )
        self.conn.commit()

    def get(self, rel_path: str, mtime: float, size: int):
        row = self.conn.execute(
            "SELECT mtime, size, data FROM tags WHERE path = ?", (rel_path,)
        ).fetchone()
        if row and row[0] == mtime and row[1] == size:
            try:
                return [Tag(**t) for t in json.loads(row[2])]
            except TypeError:
                # ponytail: stale row from an older Tag schema; treat as a
                # cache miss so the caller re-extracts and put() overwrites it.
                return None
        return None

    def put(self, rel_path: str, mtime: float, size: int, tags: list[Tag]):
        self.conn.execute(
            "INSERT OR REPLACE INTO tags (path, mtime, size, data) VALUES (?, ?, ?, ?)",
            (rel_path, mtime, size, json.dumps([t.__dict__ for t in tags])),
        )
        self.conn.commit()


def iter_source_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")]
        for fname in filenames:
            if Path(fname).suffix in LANGUAGES:
                yield Path(dirpath) / fname


def build_repo_index(root: Path, cache: TagCache) -> dict[str, list[Tag]]:
    index: dict[str, list[Tag]] = {}
    for file_path in iter_source_files(root):
        rel = str(file_path.relative_to(root))
        try:
            stat = file_path.stat()
            cached = cache.get(rel, stat.st_mtime, stat.st_size)
            if cached is not None:
                index[rel] = cached
                continue
            source = file_path.read_bytes()
            lang_name, query_src = LANGUAGES[file_path.suffix]
            tags = extract_tags(source, lang_name, query_src)
            cache.put(rel, stat.st_mtime, stat.st_size, tags)
            index[rel] = tags
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            print(f"repo-map: skipping {rel}: {exc}", file=sys.stderr)
    return index


_IMPORT_EXTS = ("", ".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _resolve_import(referencer: str, spec: str, index: dict[str, list[Tag]]) -> str | None:
    """Resolve a relative import spec to a repo-relative file key in `index`.

    Only relative specs (./ or ../) map to repo files; bare specifiers are
    packages. Tries the path as-is, common TS/JS extensions, and index files.
    """
    if not spec.startswith("."):
        return None
    base = posixpath.normpath(posixpath.join(posixpath.dirname(referencer), spec))
    for ext in _IMPORT_EXTS:
        cand = base + ext
        if cand in index:
            return cand
    for ext in _IMPORT_EXTS[1:]:
        cand = posixpath.join(base, "index" + ext)
        if cand in index:
            return cand
    return None


def rank_tags(
    index: dict[str, list[Tag]],
    focus_files: list[str] | None,
    mentioned_idents: list[str] | None = None,
) -> list[tuple[str, Tag]]:
    """aider's get_ranked_tags: PageRank over a reference graph.

    Nodes are files; an edge referencer->definer carries weight
    mul * sqrt(num_refs) for each identifier the referencer uses that the
    definer defines. mul boosts mentioned idents (x10) and de-boosts private
    ("_") idents (x0.1). focus_files seed a personalized PageRank. Each node's
    rank is then split across its outgoing edges to score individual
    (file, ident) definitions, which are returned sorted by rank.
    """
    mentioned = set(mentioned_idents or ())
    defines: dict[str, set[str]] = defaultdict(set)       # ident -> defining files
    references: dict[str, list[str]] = defaultdict(list)  # ident -> referencing files
    definitions: dict[tuple[str, str], set[Tag]] = defaultdict(set)
    dyn_imports: list[tuple[str, str]] = []               # (referencer, import spec)

    for rel, tags in index.items():
        for tag in tags:
            if tag.role == "def":
                defines[tag.name].add(rel)
                definitions[(rel, tag.name)].add(tag)
            elif tag.kind == "dynimport":
                dyn_imports.append((rel, tag.name))
            else:
                references[tag.name].append(rel)

    # Dynamic import() carries a path, not an identifier, so it never joins the
    # ident graph on its own — lazy-loaded modules (Angular route loadComponent,
    # React lazy) would be invisible. Resolve each spec to a repo file and treat
    # the importer as referencing that file's definitions, so the imported
    # module and its symbols rank under whatever pulls them in.
    defs_by_file: dict[str, list[str]] = defaultdict(list)
    for (rel, ident) in definitions:
        defs_by_file[rel].append(ident)
    for referencer, spec in dyn_imports:
        target = _resolve_import(referencer, spec, index)
        if target:
            for ident in defs_by_file.get(target, ()):
                references[ident].append(referencer)

    # No references parsed at all: treat every definition as referenced by itself.
    if not any(references.values()):
        references = {ident: list(files) for ident, files in defines.items()}

    idents = set(defines) & set(references)

    graph = nx.MultiDiGraph()
    graph.add_nodes_from(index)
    for ident in idents:
        definers = defines[ident]
        if ident in mentioned:
            mul = 10.0
        elif ident.startswith("_"):
            mul = 0.1
        else:
            mul = 1.0
        for referencer, num_refs in Counter(references[ident]).items():
            weight = mul * math.sqrt(num_refs)
            for definer in definers:
                graph.add_edge(referencer, definer, weight=weight, ident=ident)

    focus_rel = {f.lstrip("/") for f in (focus_files or [])}
    personalization = {rel: 1.0 for rel in focus_rel if rel in graph}

    try:
        ranked = nx.pagerank(
            graph, weight="weight", personalization=personalization or None
        )
    except ZeroDivisionError:
        ranked = {rel: 1.0 / len(index) for rel in index} if index else {}

    # Distribute each node's rank across its outgoing edges onto definitions.
    ranked_def: dict[tuple[str, str], float] = defaultdict(float)
    for src in graph.nodes:
        out_edges = list(graph.out_edges(src, data=True))
        total = sum(data["weight"] for _, _, data in out_edges)
        if not total:
            continue
        src_rank = ranked.get(src, 0.0)
        for _, dst, data in out_edges:
            ranked_def[(dst, data["ident"])] += src_rank * data["weight"] / total

    ranked_tags: list[tuple[str, Tag]] = []
    seen: set[tuple[str, int, str]] = set()
    for (rel, ident), _score in sorted(
        ranked_def.items(), key=lambda kv: (-kv[1], kv[0])
    ):
        for tag in sorted(definitions.get((rel, ident), ()), key=lambda t: t.line):
            key = (rel, tag.line, tag.name)
            if key not in seen:
                seen.add(key)
                ranked_tags.append((rel, tag))
    return ranked_tags


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def render_tree(selected: list[tuple[str, Tag]]) -> str:
    """Render selected definitions grouped by file as a collapsed tree.

    Files appear in the order their first (highest-ranked) definition was
    selected; within a file, definitions are shown by line with "⋮" marking
    skipped regions — the compact tree aider produces via grep_ast.TreeContext.
    """
    order: list[str] = []
    per_file: dict[str, list[Tag]] = defaultdict(list)
    for rel, tag in selected:
        if rel not in per_file:
            order.append(rel)
        per_file[rel].append(tag)

    blocks = []
    for rel in order:
        tags = sorted(set(per_file[rel]), key=lambda t: t.line)
        lines = [f"{rel}:"]
        prev = None
        for tag in tags:
            if prev is None or tag.line > prev + 1:
                lines.append("⋮")
            lines.append(f"│{tag.signature}")
            prev = tag.line
        lines.append("⋮")
        blocks.append("\n".join(lines))
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def build_map(ranked_tags: list[tuple[str, Tag]], max_tokens: int) -> str:
    """Binary-search the largest prefix of ranked_tags that fits max_tokens."""
    if not ranked_tags:
        return ""
    lo, hi, best = 0, len(ranked_tags), ""
    while lo <= hi:
        mid = (lo + hi) // 2
        tree = render_tree(ranked_tags[:mid])
        if estimate_tokens(tree) <= max_tokens:
            best = tree
            lo = mid + 1
        else:
            hi = mid - 1
    return best or render_tree(ranked_tags[:1])


mcp = FastMCP("repo-map")


@mcp.tool()
def get_repo_map(project_root: str = ".", focus_files: list[str] | None = None, mentioned_idents: list[str] | None = None, max_tokens: int = DEFAULT_MAX_TOKENS) -> str:
    """Return a PageRank-ranked map of JS/TS classes/functions/signatures.

    project_root: subdirectory within the mounted repo to scope the map to
        (relative path, default "." for the whole repo). Absolute host paths
        are ignored since the container only ever sees the repo at its fixed
        mount point.
    focus_files: repo-relative paths to prioritize via personalized PageRank —
        definitions in and around these files rank higher.
    mentioned_idents: identifier names (class/function/method/type) you care
        about; each gets a 10x edge-weight boost in the ranking, pulling its
        definitions and the code around it toward the top of the map.
    max_tokens: approximate token budget for the returned map.
    """
    if not REPO_ROOT.is_dir():
        raise RuntimeError(
            f"repo-map: {REPO_ROOT} is not mounted or does not exist. "
            "Mount the target repository read-only at this path (see README)."
        )
    if not any(REPO_ROOT.iterdir()):
        raise RuntimeError(f"repo-map: {REPO_ROOT} is empty. Nothing to map.")

    scope_root = REPO_ROOT
    if project_root not in (".", "", None) and not os.path.isabs(project_root):
        candidate = (REPO_ROOT / project_root).resolve()
        if candidate.is_dir() and REPO_ROOT in candidate.parents or candidate == REPO_ROOT:
            scope_root = candidate

    cache = TagCache(CACHE_DIR)
    index = build_repo_index(REPO_ROOT, cache)
    if scope_root != REPO_ROOT:
        prefix = str(scope_root.relative_to(REPO_ROOT))
        index = {rel: tags for rel, tags in index.items() if rel == prefix or rel.startswith(prefix + os.sep)}

    if not index:
        return f"repo-map: no supported source files found under {scope_root}."

    ranked_tags = rank_tags(index, focus_files, mentioned_idents)
    return build_map(ranked_tags, max_tokens)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
