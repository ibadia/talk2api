"""Deterministic, framework-free Swagger 2.0 to OpenAPI 3.0.3 converter."""

from __future__ import annotations

import copy
from typing import Any

from chatbot_core.importer.types import UnsupportedSpecVersionError

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")

_SCHEMA_KEYWORDS_IN_PARAM = (
    "type",
    "format",
    "items",
    "enum",
    "default",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "pattern",
    "minItems",
    "maxItems",
    "uniqueItems",
    "multipleOf",
)

_OAUTH2_FLOW_MAP = {
    "implicit": "implicit",
    "password": "password",
    "application": "clientCredentials",
    "accessCode": "authorizationCode",
}


def _rewrite_ref(ref: str) -> str:
    """Rewrite Swagger 2.0 local JSON Pointers into OpenAPI 3.0 components pointers."""
    if ref.startswith("#/definitions/"):
        return "#/components/schemas/" + ref[len("#/definitions/") :]
    if ref.startswith("#/parameters/"):
        return "#/components/parameters/" + ref[len("#/parameters/") :]
    if ref.startswith("#/responses/"):
        return "#/components/responses/" + ref[len("#/responses/") :]
    return ref


def _convert_schema(node: Any) -> Any:
    """Recursively convert Swagger 2.0 schema objects to OpenAPI 3.0 schema objects."""
    if isinstance(node, list):
        return [_convert_schema(item) for item in node]
    if not isinstance(node, dict):
        return copy.deepcopy(node)

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "$ref" and isinstance(value, str):
            out["$ref"] = _rewrite_ref(value)
        elif key == "x-nullable":
            if value:
                out["nullable"] = True
        elif key == "type" and value == "file":
            out["type"] = "string"
            out.setdefault("format", "binary")
        elif key == "properties" and isinstance(value, dict):
            out["properties"] = {
                prop_name: _convert_schema(prop_schema)
                for prop_name, prop_schema in value.items()
            }
        elif key in ("items", "additionalProperties") and isinstance(value, dict):
            out[key] = _convert_schema(value)
        elif key in ("allOf", "anyOf", "oneOf") and isinstance(value, list):
            out[key] = [_convert_schema(sub) for sub in value]
        else:
            out[key] = copy.deepcopy(value)

    return out


def _convert_non_body_parameter(param: dict[str, Any]) -> dict[str, Any]:
    """Convert a Swagger 2.0 path/query/header/cookie parameter into OpenAPI 3.0."""
    if "$ref" in param and isinstance(param["$ref"], str):
        converted_ref: dict[str, Any] = {"$ref": _rewrite_ref(param["$ref"])}
        return converted_ref

    out: dict[str, Any] = {
        "name": param.get("name", ""),
        "in": param.get("in", "query"),
    }
    if "description" in param:
        out["description"] = param["description"]
    if "required" in param:
        out["required"] = bool(param["required"])
    elif out["in"] == "path":
        out["required"] = True
    if "deprecated" in param:
        out["deprecated"] = bool(param["deprecated"])
    if "allowEmptyValue" in param:
        out["allowEmptyValue"] = bool(param["allowEmptyValue"])

    if "schema" in param and isinstance(param["schema"], dict):
        out["schema"] = _convert_schema(param["schema"])
    else:
        schema: dict[str, Any] = {}
        for kw in _SCHEMA_KEYWORDS_IN_PARAM:
            if kw in param:
                schema[kw] = _convert_schema(param[kw])
        if param.get("x-nullable"):
            schema["nullable"] = True
        if schema:
            out["schema"] = schema

    collection_format = param.get("collectionFormat")
    if isinstance(collection_format, str):
        fmt = collection_format.strip().lower()
        if fmt == "csv":
            out["style"] = "form"
            out["explode"] = False
        elif fmt == "multi":
            out["style"] = "form"
            out["explode"] = True
        elif fmt == "ssv":
            out["style"] = "spaceDelimited"
            out["explode"] = False
        elif fmt == "pipes":
            out["style"] = "pipeDelimited"
            out["explode"] = False

    return out


def _build_request_body_from_body_param(
    body_param: dict[str, Any],
    consumes: list[str],
) -> dict[str, Any]:
    media_types = consumes or ["application/json"]
    schema = _convert_schema(body_param.get("schema") or {})
    request_body: dict[str, Any] = {
        "required": bool(body_param.get("required", False)),
        "content": {mt: {"schema": copy.deepcopy(schema)} for mt in media_types},
    }
    if body_param.get("description"):
        request_body["description"] = body_param["description"]
    return request_body


def _build_request_body_from_form_params(
    form_params: list[dict[str, Any]],
    consumes: list[str],
) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    has_file = False

    for fp in form_params:
        name = str(fp.get("name") or "").strip()
        if not name:
            continue
        prop_schema: dict[str, Any] = {}
        if fp.get("type") == "file":
            has_file = True
            prop_schema["type"] = "string"
            prop_schema["format"] = "binary"
        else:
            for kw in _SCHEMA_KEYWORDS_IN_PARAM:
                if kw in fp:
                    prop_schema[kw] = _convert_schema(fp[kw])
        if fp.get("description"):
            prop_schema["description"] = fp["description"]
        if fp.get("x-nullable"):
            prop_schema["nullable"] = True
        properties[name] = prop_schema or {"type": "string"}
        if fp.get("required"):
            required.append(name)

    if has_file or "multipart/form-data" in consumes:
        media_type = "multipart/form-data"
    elif "application/x-www-form-urlencoded" in consumes:
        media_type = "application/x-www-form-urlencoded"
    else:
        media_type = "application/x-www-form-urlencoded"

    obj_schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        obj_schema["required"] = sorted(set(required))

    return {
        "required": bool(required),
        "content": {media_type: {"schema": obj_schema}},
    }


def _convert_response(
    raw_response: Any,
    produces: list[str],
) -> Any:
    if not isinstance(raw_response, dict):
        return copy.deepcopy(raw_response)
    if "$ref" in raw_response and isinstance(raw_response["$ref"], str):
        return {"$ref": _rewrite_ref(raw_response["$ref"])}

    out: dict[str, Any] = {
        "description": str(raw_response.get("description") or ""),
    }
    if "headers" in raw_response and isinstance(raw_response["headers"], dict):
        headers_out: dict[str, Any] = {}
        for h_name, h_obj in raw_response["headers"].items():
            if not isinstance(h_obj, dict):
                continue
            header_def: dict[str, Any] = {}
            if "description" in h_obj:
                header_def["description"] = h_obj["description"]
            h_schema = {
                kw: _convert_schema(h_obj[kw])
                for kw in _SCHEMA_KEYWORDS_IN_PARAM
                if kw in h_obj
            }
            if h_schema:
                header_def["schema"] = h_schema
            headers_out[h_name] = header_def
        if headers_out:
            out["headers"] = headers_out

    if "schema" in raw_response and isinstance(raw_response["schema"], dict):
        media_types = produces or ["application/json"]
        converted_schema = _convert_schema(raw_response["schema"])
        out["content"] = {
            mt: {"schema": copy.deepcopy(converted_schema)} for mt in media_types
        }

    return out


def _convert_security_definitions(
    sec_defs: dict[str, Any],
) -> dict[str, Any]:
    schemes: dict[str, Any] = {}
    for name, raw in sec_defs.items():
        if not isinstance(raw, dict):
            continue
        sec_type = str(raw.get("type") or "").strip()
        if sec_type == "basic":
            entry: dict[str, Any] = {"type": "http", "scheme": "basic"}
            if raw.get("description"):
                entry["description"] = raw["description"]
            schemes[name] = entry
        elif sec_type == "apiKey":
            entry = {
                "type": "apiKey",
                "name": raw.get("name", ""),
                "in": raw.get("in", "header"),
            }
            if raw.get("description"):
                entry["description"] = raw["description"]
            schemes[name] = entry
        elif sec_type == "oauth2":
            flow_key = _OAUTH2_FLOW_MAP.get(str(raw.get("flow") or ""), "implicit")
            flow_obj: dict[str, Any] = {
                "scopes": copy.deepcopy(raw.get("scopes") or {})
            }
            if raw.get("authorizationUrl"):
                flow_obj["authorizationUrl"] = raw["authorizationUrl"]
            if raw.get("tokenUrl"):
                flow_obj["tokenUrl"] = raw["tokenUrl"]
            entry = {"type": "oauth2", "flows": {flow_key: flow_obj}}
            if raw.get("description"):
                entry["description"] = raw["description"]
            schemes[name] = entry
    return schemes


def _build_servers(doc: dict[str, Any]) -> list[dict[str, str]]:
    host = str(doc.get("host") or "").strip()
    base_path = str(doc.get("basePath") or "").strip()
    raw_schemes = doc.get("schemes")
    schemes = (
        [str(s).strip() for s in raw_schemes if isinstance(s, str) and s.strip()]
        if isinstance(raw_schemes, list)
        else []
    )
    if not schemes:
        schemes = ["https"]

    cleaned_base = ""
    if base_path and base_path != "/":
        cleaned_base = "/" + base_path.strip("/")

    if host:
        return [{"url": f"{scheme}://{host}{cleaned_base}"} for scheme in schemes]
    if base_path:
        return [{"url": cleaned_base or "/"}]
    return []


def convert_swagger2_to_openapi3(doc: dict[str, Any]) -> dict[str, Any]:
    """Convert a Swagger 2.0 specification dictionary into OpenAPI 3.0.3."""
    swagger_ver = str(doc.get("swagger") or "").strip()
    if swagger_ver != "2.0":
        raise UnsupportedSpecVersionError(
            f"Swagger {swagger_ver or 'unknown'} specifications cannot be converted. "
            "Only Swagger 2.0 conversion to OpenAPI 3.0.3 is supported."
        )

    root_consumes = [
        str(mt)
        for mt in (doc.get("consumes") or [])
        if isinstance(mt, str) and mt.strip()
    ] or ["application/json"]
    root_produces = [
        str(mt)
        for mt in (doc.get("produces") or [])
        if isinstance(mt, str) and mt.strip()
    ] or ["application/json"]

    openapi_doc: dict[str, Any] = {
        "openapi": "3.0.3",
        "info": copy.deepcopy(doc.get("info") or {"title": "", "version": ""}),
    }

    servers = _build_servers(doc)
    if servers:
        openapi_doc["servers"] = servers

    for passthrough_key in ("tags", "externalDocs", "security"):
        if passthrough_key in doc:
            openapi_doc[passthrough_key] = copy.deepcopy(doc[passthrough_key])

    components: dict[str, Any] = {}
    definitions = doc.get("definitions")
    if isinstance(definitions, dict) and definitions:
        components["schemas"] = {
            name: _convert_schema(schema) for name, schema in definitions.items()
        }

    top_params = doc.get("parameters")
    if isinstance(top_params, dict) and top_params:
        converted_top_params: dict[str, Any] = {}
        for p_name, p_obj in top_params.items():
            if isinstance(p_obj, dict) and p_obj.get("in") not in ("body", "formData"):
                converted_top_params[p_name] = _convert_non_body_parameter(p_obj)
        if converted_top_params:
            components["parameters"] = converted_top_params

    top_responses = doc.get("responses")
    if isinstance(top_responses, dict) and top_responses:
        components["responses"] = {
            r_name: _convert_response(r_obj, root_produces)
            for r_name, r_obj in top_responses.items()
        }

    sec_defs = doc.get("securityDefinitions")
    if isinstance(sec_defs, dict) and sec_defs:
        converted_sec = _convert_security_definitions(sec_defs)
        if converted_sec:
            components["securitySchemes"] = converted_sec

    if components:
        openapi_doc["components"] = components

    raw_paths = doc.get("paths")
    converted_paths: dict[str, Any] = {}
    if isinstance(raw_paths, dict):
        for path_template, raw_path_item in raw_paths.items():
            if not isinstance(raw_path_item, dict):
                continue
            path_out: dict[str, Any] = {}
            if isinstance(raw_path_item.get("parameters"), list):
                path_params = [
                    _convert_non_body_parameter(p)
                    for p in raw_path_item["parameters"]
                    if isinstance(p, dict) and p.get("in") not in ("body", "formData")
                ]
                if path_params:
                    path_out["parameters"] = path_params

            for method in _HTTP_METHODS:
                raw_op = raw_path_item.get(method)
                if not isinstance(raw_op, dict):
                    continue
                op_consumes = [
                    str(mt)
                    for mt in (raw_op.get("consumes") or [])
                    if isinstance(mt, str) and mt.strip()
                ] or root_consumes
                op_produces = [
                    str(mt)
                    for mt in (raw_op.get("produces") or [])
                    if isinstance(mt, str) and mt.strip()
                ] or root_produces

                op_out: dict[str, Any] = {}
                for field_name in (
                    "operationId",
                    "summary",
                    "description",
                    "tags",
                    "deprecated",
                    "security",
                    "externalDocs",
                ):
                    if field_name in raw_op:
                        op_out[field_name] = copy.deepcopy(raw_op[field_name])

                non_body_params: list[dict[str, Any]] = []
                body_param: dict[str, Any] | None = None
                form_params: list[dict[str, Any]] = []

                for p in raw_op.get("parameters") or []:
                    if not isinstance(p, dict):
                        continue
                    param_in = str(p.get("in") or "").strip().lower()
                    if param_in == "body":
                        body_param = p
                    elif param_in == "formdata":
                        form_params.append(p)
                    else:
                        non_body_params.append(_convert_non_body_parameter(p))

                if non_body_params:
                    op_out["parameters"] = non_body_params
                if body_param is not None:
                    op_out["requestBody"] = _build_request_body_from_body_param(
                        body_param, op_consumes
                    )
                elif form_params:
                    op_out["requestBody"] = _build_request_body_from_form_params(
                        form_params, op_consumes
                    )

                raw_responses = raw_op.get("responses")
                if isinstance(raw_responses, dict):
                    op_out["responses"] = {
                        str(code): _convert_response(resp_obj, op_produces)
                        for code, resp_obj in raw_responses.items()
                    }
                else:
                    op_out["responses"] = {"200": {"description": "OK"}}

                path_out[method] = op_out

            converted_paths[path_template] = path_out

    openapi_doc["paths"] = converted_paths
    return openapi_doc
