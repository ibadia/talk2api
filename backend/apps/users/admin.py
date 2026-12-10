from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.utils.translation import gettext_lazy as _

import apps.users.models as user_models


class WorkspaceMembershipInline(admin.TabularInline):
    model = user_models.WorkspaceMembership
    extra = 1

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("user", "organization")


class CustomUserAdmin(UserAdmin):
    list_display = (
        "id",
        "name",
        "email",
        "organization",
        "is_staff",
    )
    search_fields = ("name", "email", "organization__name")
    list_filter = UserAdmin.list_filter + ("organization",)
    ordering = ("-created_at",)
    inlines = [WorkspaceMembershipInline]

    fieldsets = (
        (
            None,
            {
                "fields": (
                    "email",
                    "password",
                )
            },
        ),
        (
            _("Personal info"),
            {
                "fields": (
                    "name",
                    "organization",
                ),
            },
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                ),
            },
        ),
        (
            _("Important dates"),
            {
                "fields": (
                    "last_login",
                    "date_joined",
                )
            },
        ),
    )

    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "password1",
                    "password2",
                ),
            },
        ),
        (
            _("Personal info"),
            {
                "fields": (
                    "name",
                    "organization",
                )
            },
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                ),
            },
        ),
        (
            _("Important dates"),
            {
                "fields": (
                    "last_login",
                    "date_joined",
                )
            },
        ),
    )
    readonly_fields = (
        "date_joined",
        "last_login",
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("organization")


class OrganizationAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "created_at", "updated_at")
    search_fields = ("name",)
    list_filter = ("created_at",)
    ordering = ("-created_at",)
    inlines = [WorkspaceMembershipInline]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("memberships__user")


class WorkspaceMembershipAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "organization", "role", "created_at", "updated_at")
    search_fields = ("user__email", "user__name", "organization__name")
    list_filter = ("role", "organization", "created_at")
    ordering = ("-created_at",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("user", "organization")


admin.site.register(user_models.User, CustomUserAdmin)
admin.site.register(user_models.Organization, OrganizationAdmin)
admin.site.register(user_models.WorkspaceMembership, WorkspaceMembershipAdmin)
