"""Unit tests for static Swagger UI HTML spec extraction."""

from __future__ import annotations

import pytest

from chatbot_core.importer import (
    ImportInput,
    SwaggerExtractionError,
    extract_swagger_ui_target,
    parse_openapi_spec,
)


def test_extracts_static_url_resolved_against_source_url() -> None:
    html = """
    <!doctype html>
    <html>
      <body>
        <div id="swagger-ui"></div>
        <script>
          window.onload = function() {
            window.ui = SwaggerUIBundle({
              url: "/api/openapi.yaml",
              dom_id: '#swagger-ui',
              deepLinking: true
            });
          };
        </script>
      </body>
    </html>
    """
    result = extract_swagger_ui_target(
        html, source_url="https://docs.acme-analytics.example/docs/index.html"
    )
    assert result.spec_url == "https://docs.acme-analytics.example/api/openapi.yaml"
    assert result.candidate_urls == [
        "https://docs.acme-analytics.example/api/openapi.yaml"
    ]
    assert result.inline_spec is None

    urls_html = """
    <script>
      SwaggerUIBundle({
        urls: [
          { name: "v1", url: "./v1/openapi.json" },
          { name: "v2", url: "./v2/openapi.json" }
        ]
      });
    </script>
    """
    urls_res = extract_swagger_ui_target(
        urls_html, source_url="https://api.example.com/swagger/index.html"
    )
    assert urls_res.spec_url == "https://api.example.com/swagger/v1/openapi.json"
    assert len(urls_res.candidate_urls) == 2


def test_extracts_relative_url_with_explicit_source_base_url() -> None:
    html = """
    <html><script>
      SwaggerUIBundle({ url: "openapi.json", dom_id: "#ui" });
    </script></html>
    """
    result = extract_swagger_ui_target(
        html, source_base_url="https://api.acme-analytics.example/v1/"
    )
    assert result.spec_url == "https://api.acme-analytics.example/v1/openapi.json"

    abs_html = """
    <script>SwaggerUIBundle({ url: "https://cdn.example.com/spec.yaml" });</script>
    """
    abs_result = extract_swagger_ui_target(abs_html)
    assert abs_result.spec_url == "https://cdn.example.com/spec.yaml"


def test_uploaded_html_relative_url_without_base_raises_guidance_error() -> None:
    html = """
    <html><script>
      SwaggerUIBundle({ url: "/openapi.json" });
    </script></html>
    """
    with pytest.raises(SwaggerExtractionError, match="source_base_url"):
        extract_swagger_ui_target(html)

    with pytest.raises(SwaggerExtractionError, match="Invalid source base URL"):
        extract_swagger_ui_target(html, source_base_url="not-a-valid-url")


def test_extracts_embedded_inline_spec_and_parses_via_importer() -> None:
    html = """
    <html>
      <script>
        // Inline Swagger UI configuration
        SwaggerUIBundle({
          dom_id: "#swagger-ui",
          spec: {
            "openapi": "3.1.0",
            "info": { "title": "Inline Spec", "version": "1.0.0" },
            "paths": {
              "/ping": {
                "get": {
                  "operationId": "ping",
                  "summary": "Ping endpoint",
                },
              },
            },
          },
        });
      </script>
    </html>
    """
    extracted = extract_swagger_ui_target(html)
    assert extracted.inline_spec is not None
    assert extracted.inline_spec["openapi"] == "3.1.0"

    parsed = parse_openapi_spec(ImportInput(content=html, source_type="swagger_html"))
    assert len(parsed.operations) == 1
    assert parsed.operations[0].operation_key == "GET /ping"


def test_unextractable_html_and_external_url_in_parser_raise_error() -> None:
    dynamic_html = """
    <html><script>
      SwaggerUIBundle({ url: window.location.origin + "/openapi.json" });
    </script></html>
    """
    with pytest.raises(SwaggerExtractionError, match="JSON or YAML"):
        extract_swagger_ui_target(dynamic_html)

    url_only_html = """
    <script>SwaggerUIBundle({ url: "https://api.example.com/openapi.json" });</script>
    """
    with pytest.raises(SwaggerExtractionError, match="external spec URL"):
        parse_openapi_spec(
            ImportInput(content=url_only_html, source_type="swagger_html")
        )
