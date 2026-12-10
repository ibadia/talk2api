from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.users.manager import UserManager
from utils.choices.choices import BaseChoices
from utils.db.models import BaseModel


class WorkspaceRole(BaseChoices):
    OWNER = "owner", _("Owner")
    ADMIN = "admin", _("Admin")
    MEMBER = "member", _("Member")


class User(AbstractUser, BaseModel):
    name = models.CharField(max_length=255)
    email = models.EmailField(_("email address"), unique=True)
    organization = models.ForeignKey(
        "users.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="users",
    )
    first_name = None
    last_name = None
    username = None

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = UserManager()

    class Meta:
        ordering = [
            "name",
            "email",
        ]


class Organization(BaseModel):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name


class WorkspaceMembership(BaseModel):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(
        max_length=32,
        choices=WorkspaceRole.choices,
        default=WorkspaceRole.MEMBER,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "organization"],
                name="unique_user_organization_membership",
            )
        ]
        ordering = ["organization_id", "user_id"]

    def __str__(self):
        return f"{self.user.email} @ {self.organization.name} ({self.role})"
