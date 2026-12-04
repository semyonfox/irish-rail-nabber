#!/usr/bin/env python3
"""Check reviewable per-file limits for source comment lines."""

import argparse
import json
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from pygments.lexers import get_lexer_by_name
from pygments.token import Comment, String
from tree_sitter import Language, Parser, Query, QueryCursor
from tree_sitter_typescript import language_tsx, language_typescript

BASELINE = Path("scripts/comment-baseline.json")
LEXERS = {
    ".conf": "nginx",
    ".css": "css",
    ".html": "html",
    ".js": "javascript",
    ".jsx": "tsx",
    ".json": "json",
    ".jsonc": "json",
    ".mjs": "javascript",
    ".py": "python",
    ".rs": "rust",
    ".sh": "bash",
    ".sql": "postgresql",
    ".svg": "xml",
    ".toml": "toml",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".yaml": "yaml",
    ".yml": "yaml",
}
SKIP_DIRS = {
    ".serena", "__generated__", "fixtures", "generated", "node_modules",
    "third_party", "vendor", "vendored",
}
GENERATED_HEADER = re.compile(
    r"(?im)^\s*(?://|/\*|\*|#|--|<!--)\s*"
    r"(?:@generated\b|(?:auto-?generated|code generated)\b|do not edit\b)"
)
EXEMPT = re.compile(
    r"^(?:ADR-\d{4}$|eslint-(?:disable|enable|env)\b|eslint\s|"
    r"@(?:ts-(?:expect-error|ignore|nocheck|check)|jsx\w*|licen[cs]e|preserve)\b|"
    r"@vite-ignore\b|<reference\b|nolint\b|pragma\b|type:\s*ignore\b|noqa\b|"
    r"(?:fmt|isort|ruff|pylint|shellcheck|prettier|pyright)[:\s-]|"
    r"(?:spdx-licen[cs]e-identifier|copyright|licensed under)\b|"
    r"(?:syntax|escape|check)=)",
    re.IGNORECASE,
)


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], input=data, capture_output=True, check=True
    ).stdout


def source_lexer(path: PurePosixPath) -> str | None:
    if (
        SKIP_DIRS.intersection(path.parts)
        or path.parts[0] == "migrations" and path.suffix == ".sql"
        or path.name in {"pnpm-lock.yaml", "package-lock.json"}
        or ".gen." in path.name
        or path.name.endswith((".min.css", ".min.js", "_pb2.py"))
    ):
        return None
    if path.name.startswith("Dockerfile"):
        return "docker"
    if path.name == "Jenkinsfile":
        return "groovy"
    if (
        path.name.endswith("ignore") or path.name.startswith(".env.")
        or path.name in {".gitattributes", "pre-commit", "requirements.txt"}
    ):
        return "bash"
    return LEXERS.get(path.suffix)


def comments(source: str, lexer_name: str) -> Iterator[str]:
    if lexer_name in {"typescript", "tsx"}:
        grammar = language_tsx() if lexer_name == "tsx" else language_typescript()
        language = Language(grammar)
        data = source.encode()
        root = Parser(language).parse(data).root_node
        cursor = QueryCursor(Query(language, "(comment) @comment"))
        for node in cursor.captures(root).get("comment", ()):
            yield data[node.start_byte:node.end_byte].decode()
        return

    position = 0
    block = ""
    depth = 0
    lexer = get_lexer_by_name(lexer_name)
    for _, token, value in lexer.get_tokens_unprocessed(source):
        start = position
        position += len(value)
        if token not in Comment and not (lexer_name == "rust" and token in String.Doc):
            continue
        if token in Comment.Preproc or value.startswith("#!"):
            continue
        if lexer_name == "bash" and start and source[start - 1] not in " \t\r\n;&|()":
            continue
        if depth or value == "/*":
            block += value
            depth += int(value == "/*") - int(value == "*/")
            if depth:
                continue
            value, block = block, ""
        yield value


def comment_lines(source: str, lexer_name: str) -> int:
    count = 0
    for value in comments(source, lexer_name):
        body = re.sub(r"^(?:<!--|//[/!]?|/\*+!?|#|--)", "", value).strip()
        body = re.sub(r"(?:-->|\*/)$", "", body).strip()
        if not EXEMPT.match(body.lstrip("* \t\n")):
            count += value.rstrip("\n").count("\n") + 1
    return count


def current_counts() -> dict[str, int]:
    tracked = git("ls-files", "-z", "--cached").decode().split("\0")
    paths = {name: source_lexer(PurePosixPath(name)) for name in tracked if name}
    candidates = {name: lexer for name, lexer in paths.items() if lexer}
    attributes = git(
        "check-attr", "-z", "--stdin", "linguist-generated", "linguist-vendored",
        data=b"".join(name.encode() + b"\0" for name in candidates),
    ).decode().split("\0")
    excluded = {
        name for name, _, value in zip(attributes[::3], attributes[1::3], attributes[2::3])
        if value in {"set", "true"}
    }

    counts = {}
    for name, lexer in candidates.items():
        path = Path(name)
        if name in excluded or path.is_symlink() or not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        if GENERATED_HEADER.search("\n".join(source.splitlines()[:8])):
            continue
        count = comment_lines(source, lexer)
        if count:
            counts[name] = count
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args()
    current = current_counts()
    if args.write_baseline:
        BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0

    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    mismatches = {
        name: (baseline.get(name, 0), current.get(name, 0))
        for name in sorted(baseline.keys() | current.keys())
        if baseline.get(name, 0) != current.get(name, 0)
    }
    for name, (allowed, actual) in mismatches.items():
        print(f"{name}: {actual} comment lines, baseline {allowed}")
    if mismatches:
        print("Remove redundant comments and update reduced counts. "
              "Additions need a reviewed increase in scripts/comment-baseline.json.")
    return int(bool(mismatches))


if __name__ == "__main__":
    raise SystemExit(main())
