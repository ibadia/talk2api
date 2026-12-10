from __future__ import annotations

import json

from django import forms
from django.contrib import admin, messages
from django.utils.html import format_html

from apps.integrations.models import (
    ApiIntegration,
    Assistant,
    AssistantRevision,
    ImportedOperation,
    OperationAttempt,
    OperationConfirmation,
    OperationGrant,
    SpecRevision,
    SpecSourceType,
)
from apps.integrations.services.import_service import (
    IntegrationImportError,
    import_spec_for_integration,
)
from apps.users.models import Organization
from apps.users.services.workspace_service import filter_queryset_for_user_workspaces


def render_schema_and_http_panel(obj: ImportedOperation) -> str:
    """Render a side-by-side HTML comparison of model-facing argument schema and private HTTP mapping."""
    if obj is None or not obj.pk:
        return "-"

    arg_schema_pretty = json.dumps(obj.argument_schema or {}, indent=2, sort_keys=True)
    http_mapping = obj.private_http_mapping or {}
    method = http_mapping.get("method", "")
    path_template = http_mapping.get("path_template", "")
    http_mapping_pretty = json.dumps(http_mapping, indent=2, sort_keys=True)

    return format_html(
        '<div style="display:grid;grid-template-columns:1fr 1fr;gap:16px;'
        'max-width:1100px;font-family:monospace;">'
        '<div style="border:1px solid #d0d7de;border-radius:6px;padding:12px;background:#f6f8fa;">'
        '<h4 style="margin:0 0 8px 0;font-family:sans-serif;">Model-facing Argument Schema</h4>'
        '<pre style="margin:0;white-space:pre-wrap;overflow:auto;max-height:360px;">{}</pre>'
        "</div>"
        '<div style="border:1px solid #d0d7de;border-radius:6px;padding:12px;background:#fff8f0;">'
        '<h4 style="margin:0 0 8px 0;font-family:sans-serif;">Private Outbound HTTP Method &amp; Path</h4>'
        '<p style="margin:0 0 8px 0;"><strong>{}</strong> <code>{}</code></p>'
        '<pre style="margin:0;white-space:pre-wrap;overflow:auto;max-height:320px;">{}</pre>'
        "</div>"
        "</div>",
        arg_schema_pretty,
        method,
        path_template,
        http_mapping_pretty,
    )


class WorkspaceScopedAdminMixin:
    """Restrict Django Admin querysets and foreign-key choices to the user's authorized workspaces."""

    workspace_field = "workspace_id"
    select_related_fields: tuple[str, ...] = ()

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if self.select_related_fields:
            qs = qs.select_related(*self.select_related_fields)
        return filter_queryset_for_user_workspaces(
            qs,
            request.user,
            workspace_field=self.workspace_field,
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        fk_scope_map = {
            "workspace": (Organization.objects.all(), "id"),
            "integration": (ApiIntegration.objects.all(), "workspace_id"),
            "active_spec_revision": (
                SpecRevision.objects.select_related("integration"),
                "integration__workspace_id",
            ),
            "revision": (
                SpecRevision.objects.select_related("integration"),
                "integration__workspace_id",
            ),
            "assistant": (Assistant.objects.all(), "workspace_id"),
            "active_revision": (
                AssistantRevision.objects.select_related("assistant"),
                "assistant__workspace_id",
            ),
            "assistant_revision": (
                AssistantRevision.objects.select_related("assistant"),
                "assistant__workspace_id",
            ),
            "imported_operation": (
                ImportedOperation.objects.select_related(
                    "revision", "revision__integration"
                ),
                "revision__integration__workspace_id",
            ),
        }
        if db_field.name in fk_scope_map:
            base_qs, ws_field = fk_scope_map[db_field.name]
            kwargs["queryset"] = filter_queryset_for_user_workspaces(
                base_qs,
                request.user,
                workspace_field=ws_field,
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ApiIntegrationAdminForm(forms.ModelForm):
    spec_source_type = forms.ChoiceField(
        choices=[("", "--- Select to import spec ---"), *SpecSourceType.choices],
        required=False,
        help_text="Optional: upload or paste an OpenAPI 3.0/3.1 spec to import on save.",
    )
    spec_file = forms.FileField(
        required=False,
        help_text="Upload an OpenAPI JSON, YAML, or Swagger UI HTML file.",
    )
    spec_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 8, "cols": 80}),
        help_text="Paste OpenAPI JSON/YAML or Swagger UI HTML content directly.",
    )
    spec_url = forms.URLField(
        required=False,
        help_text="Optional remote OpenAPI or Swagger UI URL (validated by SSRF policy).",
    )
    activate_imported_spec = forms.BooleanField(
        required=False,
        initial=True,
        help_text="Activate the imported revision immediately on this integration.",
    )
    convert_swagger2 = forms.BooleanField(
        required=False,
        initial=True,
        help_text="Convert Swagger 2.0 documents to OpenAPI 3.0.3 automatically during import.",
    )

    class Meta:
        model = ApiIntegration
        fields = [
            "workspace",
            "display_name",
            "upstream_origin",
            "auth_mode",
            "active_spec_revision",
            "import_metadata",
        ]


class ImportedOperationInline(admin.TabularInline):
    model = ImportedOperation
    extra = 0
    can_delete = False
    fields = (
        "operation_key",
        "public_name",
        "support_status",
        "support_reason",
        "schema_and_http_panel",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Schema vs Private HTTP Mapping")
    def schema_and_http_panel(self, obj):
        return render_schema_and_http_panel(obj)


@admin.register(ApiIntegration)
class ApiIntegrationAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    form = ApiIntegrationAdminForm
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "active_spec_revision")
    list_display = (
        "id",
        "display_name",
        "workspace",
        "upstream_origin",
        "auth_mode",
        "active_spec_revision",
        "updated_at",
    )
    list_filter = ("auth_mode", "workspace")
    search_fields = ("display_name", "upstream_origin")
    readonly_fields = ("last_import_diff_preview", "created_at", "updated_at")
    fieldsets = (
        (
            "Integration",
            {
                "fields": (
                    "workspace",
                    "display_name",
                    "upstream_origin",
                    "auth_mode",
                    "active_spec_revision",
                )
            },
        ),
        (
            "Import OpenAPI Specification",
            {
                "fields": (
                    "spec_source_type",
                    "spec_file",
                    "spec_text",
                    "spec_url",
                    "activate_imported_spec",
                    "convert_swagger2",
                    "last_import_diff_preview",
                )
            },
        ),
        (
            "Metadata",
            {
                "classes": ("collapse",),
                "fields": ("import_metadata", "created_at", "updated_at"),
            },
        ),
    )

    @admin.display(description="Latest Spec Import Diff Preview")
    def last_import_diff_preview(self, obj):
        if not obj or not obj.pk:
            return "-"
        last_diff = (obj.import_metadata or {}).get("last_diff")
        if not last_diff:
            return "No spec diff recorded yet."
        return format_html(
            '<div style="font-family:monospace;background:#f6f8fa;padding:10px;border:1px solid #d0d7de;border-radius:6px;">'
            "<strong>Added:</strong> {} | <strong>Changed:</strong> {} | "
            "<strong>Removed:</strong> {} | <strong>Unsupported:</strong> {} | "
            "<strong>Breaking:</strong> {}"
            '<pre style="margin-top:8px;max-height:240px;overflow:auto;">{}</pre>'
            "</div>",
            len(last_diff.get("added", [])),
            len(last_diff.get("changed", [])),
            len(last_diff.get("removed", [])),
            len(last_diff.get("unsupported", [])),
            len(last_diff.get("breaking_keys", [])),
            json.dumps(last_diff, indent=2, sort_keys=True),
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        spec_file = form.cleaned_data.get("spec_file")
        spec_text = (form.cleaned_data.get("spec_text") or "").strip()
        spec_url = (form.cleaned_data.get("spec_url") or "").strip()
        source_type = form.cleaned_data.get("spec_source_type")
        activate = bool(form.cleaned_data.get("activate_imported_spec"))
        convert_swagger2 = bool(form.cleaned_data.get("convert_swagger2"))

        if not (spec_file or spec_text or spec_url):
            return

        if not source_type:
            if spec_url and not (spec_file or spec_text):
                source_type = SpecSourceType.URL
            elif spec_file and spec_file.name.lower().endswith((".yaml", ".yml")):
                source_type = SpecSourceType.YAML
            elif spec_file and spec_file.name.lower().endswith((".html", ".htm")):
                source_type = SpecSourceType.SWAGGER_HTML
            else:
                source_type = SpecSourceType.JSON

        content = spec_file.read() if spec_file else (spec_text or None)
        try:
            revision, diff, created = import_spec_for_integration(
                obj,
                actor=request.user,
                source_type=source_type,
                content=content,
                source_url=spec_url or None,
                activate=activate,
                convert_swagger2=convert_swagger2,
            )
            action_label = "Imported new" if created else "Deduplicated existing"
            messages.success(
                request,
                f"{action_label} SpecRevision #{revision.id} "
                f"(added={len(diff.added)}, changed={len(diff.changed)}, "
                f"removed={len(diff.removed)}, breaking={len(diff.breaking_keys)}).",
            )
        except IntegrationImportError as exc:
            messages.error(
                request, f"Spec import failed ({exc.error_code}): {exc.message}"
            )


@admin.register(SpecRevision)
class SpecRevisionAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "integration__workspace_id"
    select_related_fields = ("integration", "integration__workspace", "created_by")
    list_display = (
        "id",
        "integration",
        "source_type",
        "openapi_version",
        "sha256_digest",
        "created_by",
        "created_at",
    )
    list_filter = ("source_type", "openapi_version")
    search_fields = ("sha256_digest", "integration__display_name")
    readonly_fields = (
        "integration",
        "source_type",
        "sanitized_source_locator",
        "openapi_version",
        "sha256_digest",
        "normalized_spec",
        "import_summary",
        "created_by",
        "created_at",
        "updated_at",
    )
    inlines = [ImportedOperationInline]

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ImportedOperation)
class ImportedOperationAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "revision__integration__workspace_id"
    select_related_fields = ("revision", "revision__integration")
    list_display = (
        "id",
        "operation_key",
        "public_name",
        "support_status",
        "revision",
        "created_at",
    )
    list_filter = ("support_status", "format_version")
    search_fields = ("operation_key", "public_name", "operation_id", "summary")
    readonly_fields = (
        "revision",
        "format_version",
        "operation_key",
        "operation_id",
        "public_name",
        "summary",
        "description",
        "support_status",
        "support_reason",
        "schema_and_http_panel",
        "created_at",
        "updated_at",
    )
    fields = (
        "revision",
        "format_version",
        "operation_key",
        "operation_id",
        "public_name",
        "summary",
        "description",
        "support_status",
        "support_reason",
        "schema_and_http_panel",
        "created_at",
        "updated_at",
    )

    @admin.display(
        description="Model-facing Argument Schema vs Private Outbound HTTP Mapping"
    )
    def schema_and_http_panel(self, obj):
        return render_schema_and_http_panel(obj)


@admin.register(Assistant)
class AssistantAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "active_revision")
    list_display = ("id", "name", "workspace", "active_revision", "updated_at")
    list_filter = ("workspace",)
    search_fields = ("name", "description")


@admin.register(AssistantRevision)
class AssistantRevisionAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "assistant__workspace_id"
    select_related_fields = ("assistant", "assistant__workspace", "published_by")
    list_display = (
        "id",
        "assistant",
        "version_number",
        "is_published",
        "published_by",
        "published_at",
    )
    list_filter = ("is_published",)
    search_fields = ("assistant__name",)


@admin.register(OperationGrant)
class OperationGrantAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "assistant_revision__assistant__workspace_id"
    select_related_fields = (
        "assistant_revision",
        "assistant_revision__assistant",
        "imported_operation",
        "imported_operation__revision",
    )
    list_display = (
        "id",
        "assistant_revision",
        "imported_operation",
        "exposure_mode",
        "action_policy",
        "require_confirmation",
        "is_enabled",
    )
    list_filter = (
        "exposure_mode",
        "action_policy",
        "require_confirmation",
        "is_enabled",
    )
    search_fields = (
        "imported_operation__operation_key",
        "imported_operation__public_name",
        "assistant_revision__assistant__name",
    )


@admin.register(OperationConfirmation)
class OperationConfirmationAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "actor", "integration")
    list_display = (
        "id",
        "workspace",
        "actor",
        "integration",
        "operation_key",
        "status",
        "expires_at",
        "consumed_at",
    )
    list_filter = ("status", "workspace")
    search_fields = ("operation_key", "actor__email", "arguments_digest")
    readonly_fields = (
        "workspace",
        "actor",
        "integration",
        "operation_key",
        "arguments_digest",
        "target_summary",
        "expires_at",
        "consumed_at",
        "status",
        "created_at",
        "updated_at",
    )


@admin.register(OperationAttempt)
class OperationAttemptAdmin(WorkspaceScopedAdminMixin, admin.ModelAdmin):
    workspace_field = "workspace_id"
    select_related_fields = ("workspace", "actor", "integration", "imported_operation")
    list_display = (
        "id",
        "workspace",
        "actor",
        "operation_key",
        "status",
        "http_status",
        "error_code",
        "trace_id",
        "created_at",
        "finished_at",
    )
    list_filter = ("status", "error_code", "workspace")
    search_fields = (
        "operation_key",
        "trace_id",
        "deduplication_key",
        "idempotency_key",
    )
    readonly_fields = (
        "workspace",
        "actor",
        "integration",
        "imported_operation",
        "operation_key",
        "arguments_digest",
        "deduplication_key",
        "idempotency_key",
        "status",
        "http_status",
        "error_code",
        "trace_id",
        "sanitized_outcome",
        "created_at",
        "finished_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
