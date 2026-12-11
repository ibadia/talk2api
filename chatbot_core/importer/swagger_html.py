"""Static Swagger UI HTML extractor using stdlib html.parser."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

import yaml

from chatbot_core.importer.types import SwaggerExtractionError

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_SWAGGER_BUNDLE_RE = re.compile(r"SwaggerUIBundle\s*\(")
_URL_PROP_RE = re.compile(
    r"""(?:^|[,{\s])['"]?url['"]?\s*:\s*(['"])((?:\\.|(?!\1).)*)\1"""
)
_URLS_PROP_RE = re.compile(r"""(?:^|[,{\s])['"]?urls['"]?\s*:\s*\[""")
_SPEC_PROP_RE = re.compile(r"""(?:^|[,{\s])['"]?spec['"]?\s*:\s*\{""")


@dataclass(frozen=True)
class SwaggerExtractionResult:
    """Target OpenAPI document location or embedded spec extracted from Swagger UI HTML."""

    spec_url: Optional[str] = None
    candidate_urls: list[str] = field(default_factory=list)
    inline_spec: Optional[dict[str, Any]] = None


class _ScriptBodyParser(HTMLParser):
    """Collect text bodies of all <script> tags without external dependencies."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_script = False
        self._current_chunks: list[str] = []
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag.lower() == "script":
            self._in_script = True
            self._current_chunks = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            self._in_script = False
            self.scripts.append("".join(self._current_chunks))
            self._current_chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._current_chunks.append(data)


def _extract_balanced(
    text: str, start_index: int, open_char: str, close_char: str
) -> Optional[str]:
    """Extract a balanced delimiter block starting at start_index, respecting JS strings and comments."""
    if start_index < 0 or start_index >= len(text) or text[start_index] != open_char:
        return None

    depth = 0
    i = start_index
    n = len(text)
    in_string: Optional[str] = None

    while i < n:
        ch = text[i]
        if in_string is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if ch in ("'", '"', "`"):
            in_string = ch
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                newline = text.find("\n", i + 2)
                if newline == -1:
                    return None
                i = newline + 1
                continue
            if nxt == "*":
                end_comment = text.find("*/", i + 2)
                if end_comment == -1:
                    return None
                i = end_comment + 2
                continue

        if ch == open_char:
            depth += 1
        elif ch == close_char:
            depth -= 1
            if depth == 0:
                return text[start_index : i + 1]
        i += 1

    return None


def _strip_js_comments_and_trailing_commas(raw: str) -> str:
    """Remove JS line/block comments and trailing commas outside string literals."""
    out: list[str] = []
    i = 0
    n = len(raw)
    in_string: Optional[str] = None

    while i < n:
        ch = raw[i]
        if in_string is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(raw[i + 1])
                i += 2
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if ch == '"':
            in_string = ch
            out.append(ch)
            i += 1
            continue

        if ch == "'":
            # Convert JS single-quoted string literal into JSON double-quoted string.
            out.append('"')
            i += 1
            while i < n:
                s_ch = raw[i]
                if s_ch == "\\" and i + 1 < n:
                    nxt = raw[i + 1]
                    if nxt == "'":
                        out.append("'")
                    elif nxt == '"':
                        out.append('\\"')
                    else:
                        out.append("\\")
                        out.append(nxt)
                    i += 2
                    continue
                if s_ch == "'":
                    out.append('"')
                    i += 1
                    break
                if s_ch == '"':
                    out.append('\\"')
                else:
                    out.append(s_ch)
                i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "/":
                newline = raw.find("\n", i + 2)
                if newline == -1:
                    break
                i = newline
                continue
            if nxt == "*":
                end_comment = raw.find("*/", i + 2)
                if end_comment == -1:
                    break
                i = end_comment + 2
                continue

        out.append(ch)
        i += 1

    cleaned = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", cleaned)


def _parse_static_js_object(raw_object: str) -> Optional[dict[str, Any]]:
    """Parse a static JSON or JS object literal safely without executing code."""
    cleaned = _strip_js_comments_and_trailing_commas(raw_object)
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    try:
        parsed = yaml.load(cleaned, Loader=_YAML_LOADER)
        if isinstance(parsed, dict):
            return parsed
    except yaml.YAMLError:
        pass

    return None


def _resolve_target_url(
    raw_url: str,
    *,
    source_url: Optional[str],
    source_base_url: Optional[str],
) -> str:
    """Resolve a static URL extracted from Swagger UI HTML."""
    parsed = urlparse(raw_url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return raw_url

    base = source_url or source_base_url
    if not base:
        raise SwaggerExtractionError(
            f"Swagger UI HTML references a relative spec path '{raw_url}' without a base URL. "
            "Supply an explicit source_base_url or upload the OpenAPI JSON/YAML document directly."
        )

    base_parsed = urlparse(base)
    if base_parsed.scheme not in ("http", "https") or not base_parsed.netloc:
        raise SwaggerExtractionError(
            f"Invalid source base URL '{base}'. Provide an absolute http(s) URL or upload the OpenAPI JSON/YAML directly."
        )

    return urljoin(base, raw_url)


def _find_top_level_key(
    config_block: str, key_pattern: re.Pattern[str]
) -> Optional[re.Match[str]]:
    """Find a property match at depth 1 inside a JS object literal."""
    depth = 0
    in_string: Optional[str] = None
    i = 0
    n = len(config_block)

    while i < n:
        ch = config_block[i]
        if in_string is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if ch in ("'", '"', "`"):
            in_string = ch
            i += 1
            continue

        if ch in ("{", "["):
            depth += 1
            if depth == 1:
                match = key_pattern.match(config_block, i)
                if match:
                    return match
            i += 1
            continue

        if ch in ("}", "]"):
            depth -= 1
            i += 1
            continue

        if depth == 1:
            match = key_pattern.match(config_block, i)
            if match:
                return match
        i += 1

    return None


def extract_swagger_ui_target(
    html_content: str | bytes,
    *,
    source_url: Optional[str] = None,
    source_base_url: Optional[str] = None,
) -> SwaggerExtractionResult:
    """Extract a static spec URL, urls list, or embedded inline spec from Swagger UI HTML."""
    if isinstance(html_content, bytes):
        text = html_content.decode("utf-8", errors="replace")
    else:
        text = html_content

    parser = _ScriptBodyParser()
    parser.feed(text)
    parser.close()

    for script_body in parser.scripts:
        for bundle_match in _SWAGGER_BUNDLE_RE.finditer(script_body):
            brace_start = script_body.find("{", bundle_match.end())
            if brace_start == -1:
                continue
            config_block = _extract_balanced(script_body, brace_start, "{", "}")
            if not config_block:
                continue

            # 1. Embedded inline spec: { ... }
            spec_match = _find_top_level_key(config_block, _SPEC_PROP_RE)
            if spec_match:
                spec_brace_start = spec_match.end() - 1
                raw_spec = _extract_balanced(config_block, spec_brace_start, "{", "}")
                if raw_spec:
                    parsed_spec = _parse_static_js_object(raw_spec)
                    if parsed_spec is not None:
                        return SwaggerExtractionResult(inline_spec=parsed_spec)

            # 2. Static single url: "..."
            url_match = _find_top_level_key(config_block, _URL_PROP_RE)
            if url_match:
                raw_url = url_match.group(2).strip()
                if raw_url:
                    resolved = _resolve_target_url(
                        raw_url,
                        source_url=source_url,
                        source_base_url=source_base_url,
                    )
                    return SwaggerExtractionResult(
                        spec_url=resolved,
                        candidate_urls=[resolved],
                    )

            # 3. Static urls: [{ url: "...", name: "..." }, ...]
            urls_match = _find_top_level_key(config_block, _URLS_PROP_RE)
            if urls_match:
                array_start = urls_match.end() - 1
                raw_array = _extract_balanced(config_block, array_start, "[", "]")
                if raw_array:
                    extracted_raw_urls = [
                        m.group(2).strip()
                        for m in _URL_PROP_RE.finditer(raw_array)
                        if m.group(2).strip()
                    ]
                    if extracted_raw_urls:
                        resolved_urls = [
                            _resolve_target_url(
                                item_url,
                                source_url=source_url,
                                source_base_url=source_base_url,
                            )
                            for item_url in extracted_raw_urls
                        ]
                        return SwaggerExtractionResult(
                            spec_url=resolved_urls[0],
                            candidate_urls=resolved_urls,
                        )

    raise SwaggerExtractionError(
        "Unable to extract a static OpenAPI spec URL or embedded inline spec from Swagger UI HTML. "
        "Import the OpenAPI JSON or YAML document directly instead."
    )
