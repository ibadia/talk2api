"""core URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from drf_yasg import openapi
from drf_yasg.views import get_schema_view
from rest_framework import permissions

from apps.conversations.api.views import OpenAIChatCompletionsAdapterAPIView
from core import settings
from core.views import HealthCheckAPI

schema_view = get_schema_view(
    openapi.Info(
        title="Chatbotify API",
        default_version="v1",
        description=(
            "Self-hostable OpenAPI tool and declarative workflow chatbot API. "
            "Provides workspace-scoped OpenAPI 3.0/3.1 & Swagger 2.0 integrations, "
            "assistant revision publishing, declarative workflow validation and "
            "publishing, ASGI SSE conversations, asynchronous job status polling, "
            "and an OpenAI-compatible /v1/chat/completions adapter."
        ),
        license=openapi.License(name="MIT License"),
    ),
    public=True,
    permission_classes=(permissions.IsAdminUser,),
)


api_urlpatterns = [
    path("admin/", include("apps.users.api.urls")),
    path("jobs/", include("apps.jobs.api.urls")),
    path("v1/integrations/", include("apps.integrations.api.urls")),
    path("v1/", include("apps.conversations.api.urls")),
]


urlpatterns = [
    path("healthcheck/", HealthCheckAPI.as_view(), name="health_check"),
    path(
        "docs/",
        schema_view.with_ui("swagger", cache_timeout=0),
        name="schema-swagger-ui",
    ),
    path("admin/", admin.site.urls),
    path("auth/", include("apps.authentications.api.urls")),
    path("api/", include(api_urlpatterns)),
    path(
        "v1/chat/completions",
        OpenAIChatCompletionsAdapterAPIView.as_view(),
        name="openai-chat-completions",
    ),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
