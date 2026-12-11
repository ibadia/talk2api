# Declarative Workflows (`format_version: "1.0"`)

Chatbotify executes multi-step API tasks using deterministic, JSON-defined state machines (`WorkflowRevision`). Unlike free-form LLM tool loops, declarative workflows guarantee step order, input validation, explicit user confirmation before mutations, and resumable polling for asynchronous upstream jobs.

Every workflow is statically validated against the target assistant's active published `OperationGrant`s before publication.

---

## Top-Level Schema

| Field | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `format_version` | `string` | Yes | — | Must be `"1.0"`. |
| `workflow_key` | `string` | Yes | — | Stable identifier for the workflow (e.g., `"demo_create_report_v1"`). Re-publishing the same `workflow_key` creates a new incremented `version_number`. |
| `title` | `string` | No | `""` | Human-readable display title. |
| `description` | `string` | No | `""` | Summary of what the workflow accomplishes. |
| `start_step` | `string` | Yes | — | Step ID in `steps` where execution begins. |
| `max_auto_transitions` | `integer` | No | `8` | Maximum consecutive automatic step transitions allowed per turn (`>= 1`). Prevents infinite loops. |
| `steps` | `object` | Yes | — | Map of `step_id -> step definition`. Must contain at least one step and at least one reachable `finish` step. |

---

## Step Kinds

Every entry in `steps` must declare a `kind` from the 5 supported step types below.

### 1. `call_operation`

Executes a granted OpenAPI operation and stores selected response values into the workflow's `state`.

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `kind` | `"call_operation"` | Yes | Step discriminator. |
| `operation_key` | `string` | Yes | Exact OpenAPI operation key (e.g., `"GET /api/v1/campaigns"`). Must be enabled on the assistant's active revision. |
| `input_bindings` | `object` | No | Grouped operation arguments (`path`, `query`, `body`) built from literals and scoped bindings (`state.<field>`, `input.<field>`, `response:<pointer>`). |
| `output_mappings` | `object` | No | Map of `state_key -> RFC 6901 JSON Pointer` extracted from the upstream response body (e.g., `{"campaigns": "/data"}`). |
| `next_step` | `string` | Yes | Step ID to transition to after a successful call. |
| `on_error` | `string` | No | Optional step ID to transition to if the upstream call fails. |

### 2. `collect_input`

Pauses the workflow (`waiting_input`), renders a structured prompt/form to the user, validates their submission, and stores the collected fields into `state`.

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `kind` | `"collect_input"` | Yes | Step discriminator. |
| `prompt` | `string` | Yes | Non-empty user-facing instruction. |
| `fields` | `array<object>` | Yes | Non-empty list of field specifications (see below). |
| `next_step` | `string` | Yes | Step ID to transition to once all fields validate. |

#### Field specification properties

- `name` (`string`, required): Identifier matching `^[A-Za-z_][A-Za-z0-9_]*$` (must be unique within the step; double-underscore prefixes are disallowed).
- `type` (`string`, default `"string"`): One of `"string"`, `"integer"`, `"number"`, `"boolean"`, `"array"`, `"object"`.
- `required` (`boolean`, optional): Whether the user must provide a value.
- `description` (`string`, optional): Helper text rendered in the UI.
- `enum` (`array`, optional): Allowed static values.
- `options_from` (`string`, optional): Must be a `state.<key>` reference pointing to a list of items populated by an earlier step (e.g., `"state.campaigns"`).
- `option_id_key` / `option_label_key` (`string`, optional): Keys used to map option objects to submitted IDs and display labels. Users may submit either the ID or exact label.
- `multiple` / `min_items` (optional, for `array` fields): Multi-select validation constraints.
- `properties` / `required_properties` (optional, for `object` fields): Nested object field validation.

### 3. `confirm_action`

Pauses the workflow (`waiting_confirmation`) and creates a server-enforced confirmation gate before executing a sensitive or mutating operation.

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `kind` | `"confirm_action"` | Yes | Step discriminator. |
| `prompt` | `string` | Yes | Non-empty confirmation message shown to the user. |
| `operation_key` | `string` | No | Operation key being confirmed (validated against active grants when provided). |
| `summary_bindings` | `object` | No | Structured preview payload resolved from `state` and displayed in the confirmation card. |
| `on_confirmed` | `string` | Yes | Step ID to execute when the user confirms (`confirmation_action: "confirm"`). |
| `on_cancelled` | `string` | No | Optional step ID when the user cancels (`confirmation_action: "cancel"`). If omitted, the run terminates as `cancelled`. |

### 4. `check_job_status`

Polls an asynchronous upstream status endpoint, classifies the returned status string into pending/ready/failed buckets, and transitions accordingly. When pending, the run enters `queued` and is polled via `POST /api/v1/workflow-runs/{run_id}/status-check/`.

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `kind` | `"check_job_status"` | Yes | Step discriminator. |
| `operation_key` | `string` | Yes | Status endpoint operation key (e.g., `"GET /api/v1/reports/{report_id}"`). |
| `job_id_binding` | `string` | Yes | Scoped reference (`state.<key>` or `input.<key>`) resolving to the upstream job identifier. |
| `input_bindings` | `object` | Yes | Operation arguments for the status check request. |
| `status_pointer` | `string` | Yes | RFC 6901 JSON Pointer to the status value in the upstream response (e.g., `"/data/status"`). |
| `pending_statuses` | `array<string>` | Yes | Non-empty list of status values indicating the job is still running. |
| `ready_statuses` | `array<string>` | Yes | Non-empty list of status values indicating success. |
| `failed_statuses` | `array<string>` | Yes | Non-empty list of status values indicating failure. |
| `result_mappings` | `object` | No | Map of `state_key -> RFC 6901 JSON Pointer` extracted when the job reaches a ready status. |
| `error_pointer` | `string` | No | Optional RFC 6901 JSON Pointer to extract an error message into `state.job_error` on failure. |
| `on_ready` | `string` | Yes | Step ID to transition to when status is in `ready_statuses`. |
| `on_pending` | `string` | No | Optional step ID when status is in `pending_statuses`. |
| `on_failed` | `string` | No | Optional step ID when status is in `failed_statuses`. |

The three status lists (`pending_statuses`, `ready_statuses`, `failed_statuses`) must be non-empty and pairwise disjoint.

### 5. `finish`

Terminates the workflow run with a final outcome, message, and projected result dictionary.

| Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `kind` | `"finish"` | Yes | Step discriminator. |
| `outcome` | `"completed"` \| `"failed"` | No | Terminal outcome (defaults to `"completed"`). |
| `message` | `string` | No | Final user-facing summary message. |
| `result_bindings` | `object` | No | Output dictionary resolved from `state` and saved to `WorkflowRun.result_data`. |

---

## Scoped Bindings & RFC 6901 JSON Pointers

Chatbotify evaluates bindings without `eval`, templates, or arbitrary code execution:

- **Typed state references**: `"state.campaign_id"` or nested `"state.date_range.start_date"` (or explicit `{"$ref": "state.campaign_id"}`).
- **Input references**: `"input.<field>"` for values supplied in the current step input.
- **Response references**: `"response:/data/id"` using RFC 6901 JSON Pointer syntax.
- **Literals**: Any other JSON value (strings, numbers, booleans, arrays, objects) is passed through verbatim.
- **Forbidden syntax**: Template markers (`${`, `{{`), expression prefixes (`env.`, `os.`, `secret.`, `eval:`, `jq:`, `sh:`, etc.), and dunder path segments (`__...`) are rejected at validation time.

### RFC 6901 JSON Pointer Extraction

Used in `output_mappings`, `status_pointer`, `result_mappings`, and `error_pointer`:

- Non-empty pointers must start with `/` (e.g., `"/data/report_id"`, `"/items/0/id"`).
- `""` (empty string) refers to the entire root JSON document.
- Literal `~` and `/` inside JSON keys are escaped as `~0` and `~1`.

---

## Static Validation & Publish-Time Grant Checks

Before a `WorkflowRevision` can be published, `validate_workflow_for_assistant` verifies:

1. **Schema & version**: `format_version == "1.0"`, non-empty `workflow_key`, `max_auto_transitions >= 1`, valid step kinds.
2. **Graph integrity**: `start_step` exists, every transition target exists, no unreachable steps exist, and at least one `finish` step is reachable from `start_step`.
3. **Active assistant revision & grants**: The assistant must have an active published `AssistantRevision`, and every referenced `operation_key` must correspond to an enabled, `supported` `OperationGrant` on that active revision (both `direct` and `workflow_only` grants are permitted).
4. **Input completeness**: Every `call_operation` and `check_job_status` step binds all required argument groups (`path`, `query`, `body`) and required fields declared in the operation's `argument_schema`, with no unknown argument groups.
5. **Bindings & pointers**: All state keys, binding expressions, JSON Pointers, field names/types, and disjoint job status enums pass static validation.

---

## Complete Example

This example mirrors `backend/fixtures/portable/demo_report_workflow_v1.json`:

```json
{
  "format_version": "1.0",
  "workflow_key": "demo_create_report_v1",
  "title": "Acme Analytics Report Creation",
  "description": "Select a campaign, choose channels and date range, confirm report submission, and track asynchronous completion.",
  "start_step": "list_campaigns",
  "max_auto_transitions": 8,
  "steps": {
    "list_campaigns": {
      "kind": "call_operation",
      "operation_key": "GET /api/v1/campaigns",
      "input_bindings": {
        "query": {
          "status": "active"
        }
      },
      "output_mappings": {
        "campaigns": "/data"
      },
      "next_step": "select_campaign"
    },
    "select_campaign": {
      "kind": "collect_input",
      "prompt": "Select the campaign you want to generate a report for.",
      "fields": [
        {
          "name": "campaign_id",
          "type": "string",
          "required": true,
          "options_from": "state.campaigns",
          "option_id_key": "id",
          "option_label_key": "name",
          "description": "Target campaign ID or exact campaign name."
        }
      ],
      "next_step": "list_channels"
    },
    "list_channels": {
      "kind": "call_operation",
      "operation_key": "GET /api/v1/campaigns/{campaign_id}/channels",
      "input_bindings": {
        "path": {
          "campaign_id": "state.campaign_id"
        }
      },
      "output_mappings": {
        "channels": "/data"
      },
      "next_step": "select_channels_and_fields"
    },
    "select_channels_and_fields": {
      "kind": "collect_input",
      "prompt": "Select one or more channels, a date range, and the export format.",
      "fields": [
        {
          "name": "channel_ids",
          "type": "array",
          "required": true,
          "multiple": true,
          "min_items": 1,
          "options_from": "state.channels",
          "option_id_key": "id",
          "option_label_key": "name"
        },
        {
          "name": "date_range",
          "type": "object",
          "required": true,
          "required_properties": ["start_date", "end_date"],
          "properties": {
            "start_date": { "type": "string" },
            "end_date": { "type": "string" }
          }
        },
        {
          "name": "format",
          "type": "string",
          "required": true,
          "enum": ["pdf", "csv"]
        }
      ],
      "next_step": "confirm_report_submission"
    },
    "confirm_report_submission": {
      "kind": "confirm_action",
      "prompt": "Confirm submission of this Acme Analytics report job.",
      "operation_key": "POST /api/v1/reports",
      "summary_bindings": {
        "body": {
          "campaign_id": "state.campaign_id",
          "channel_ids": "state.channel_ids",
          "date_range": "state.date_range",
          "format": "state.format"
        }
      },
      "on_confirmed": "submit_report"
    },
    "submit_report": {
      "kind": "call_operation",
      "operation_key": "POST /api/v1/reports",
      "input_bindings": {
        "body": {
          "campaign_id": "state.campaign_id",
          "channel_ids": "state.channel_ids",
          "date_range": "state.date_range",
          "format": "state.format"
        }
      },
      "output_mappings": {
        "report_id": "/data/report_id"
      },
      "next_step": "check_report_status"
    },
    "check_report_status": {
      "kind": "check_job_status",
      "operation_key": "GET /api/v1/reports/{report_id}",
      "job_id_binding": "state.report_id",
      "input_bindings": {
        "path": {
          "report_id": "state.report_id"
        }
      },
      "status_pointer": "/data/status",
      "pending_statuses": ["queued", "running"],
      "ready_statuses": ["completed"],
      "failed_statuses": ["failed"],
      "result_mappings": {
        "download_url": "/data/download_url",
        "completed_at": "/data/completed_at"
      },
      "error_pointer": "/data/error_message",
      "on_ready": "finish_ready",
      "on_failed": "finish_failed"
    },
    "finish_ready": {
      "kind": "finish",
      "outcome": "completed",
      "message": "Your Acme Analytics report is ready for download.",
      "result_bindings": {
        "report_id": "state.report_id",
        "download_url": "state.download_url",
        "completed_at": "state.completed_at"
      }
    },
    "finish_failed": {
      "kind": "finish",
      "outcome": "failed",
      "message": "Acme Analytics report generation failed.",
      "result_bindings": {
        "report_id": "state.report_id",
        "job_error": "state.job_error"
      }
    }
  }
}
```

---

## REST API Usage

You can author, dry-run validate, and publish workflows either in the **Config Studio** UI (`/config`) or directly through the REST API.

### List published workflows for an assistant

```bash
curl -H "Authorization: Bearer $ACCESS_TOKEN" \
  http://localhost:8000/api/v1/assistants/1/workflows/
```

### Dry-run validate a workflow definition

```bash
curl -X POST \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d @backend/fixtures/portable/demo_report_workflow_v1.json \
  http://localhost:8000/api/v1/assistants/1/workflows/validate/
```

Response (`200 OK`):

```json
{
  "message": "Workflow definition is valid.",
  "code": 0,
  "data": {
    "valid": true,
    "workflow_key": "demo_create_report_v1",
    "referenced_operation_keys": [
      "GET /api/v1/campaigns",
      "GET /api/v1/campaigns/{campaign_id}/channels",
      "GET /api/v1/reports/{report_id}",
      "POST /api/v1/reports"
    ],
    "errors": []
  },
  "error": {}
}
```

### Publish a new workflow revision (Workspace Admin / Owner)

Both raw workflow JSON and `{"definition": { ... }}` payloads are accepted:

```bash
curl -X POST \
  -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d @backend/fixtures/portable/demo_report_workflow_v1.json \
  http://localhost:8000/api/v1/assistants/1/workflows/
```

Returns `201 Created` with the published `WorkflowRevision` (including incremented `version_number` and `referenced_operation_keys`), or `400 Bad Request` with structured `error.errors` items (`code`, `path`, `message`).
