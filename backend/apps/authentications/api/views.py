import logging

from django.db import transaction
from django.utils import timezone
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.authentications.api.serializers import (
    AuthenticationChangePasswordSerializer,
    LoginSerializer,
    SignUpSerializer,
    TokenRefreshSerializer,
    UserLoginSerializer,
)
from apps.users.services.workspace_service import provision_default_workspace_for_user
from utils.response.resp import APIResponse

logger = logging.getLogger(__name__)


class LoginAPIView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    @swagger_auto_schema(request_body=LoginSerializer)
    def post(self, request):
        login_serializer = LoginSerializer(data=request.data)

        if not login_serializer.is_valid():
            return Response(
                APIResponse.get_response(
                    message="Validation error",
                    error=login_serializer.errors,
                ),
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = login_serializer.user
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])

        user_serializer = UserLoginSerializer(user)
        data = {
            "user": user_serializer.data,
            "token": login_serializer.validated_data,
        }
        return Response(
            APIResponse.get_response(
                data=data,
            )
        )


class RefreshTokenAPIView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    @swagger_auto_schema(request_body=TokenRefreshSerializer)
    def post(self, request):
        serializer = TokenRefreshSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = {
            "token": serializer.validated_data,
        }
        return Response(
            APIResponse.get_response(
                data=data,
            )
        )


class ChangePasswordAPI(APIView):
    permission_classes = [IsAuthenticated]

    @swagger_auto_schema(request_body=AuthenticationChangePasswordSerializer)
    def post(self, request):
        serializer = AuthenticationChangePasswordSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.save(update_fields=["password"])
        return Response(
            APIResponse.get_response(message="Password changed successfully."),
            status=status.HTTP_200_OK,
        )


class SignUpAPIView(APIView):
    permission_classes = (AllowAny,)
    throttle_classes = (ScopedRateThrottle,)
    throttle_scope = "auth"

    @swagger_auto_schema(
        operation_description=(
            "Public synchronous signup endpoint. Creates a new user account, "
            "atomically provisions a personal workspace with OWNER role, and returns "
            "JWT access/refresh tokens along with the provisioned workspace_id."
        ),
        request_body=SignUpSerializer,
    )
    def post(self, request):
        serializer = SignUpSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            user = serializer.save()
            workspace = provision_default_workspace_for_user(user)

        refresh = RefreshToken.for_user(user)
        tokens = {
            "refresh": str(refresh),
            "access": str(refresh.access_token),
        }

        user_serializer = UserLoginSerializer(user)
        data = {
            "user": user_serializer.data,
            "token": tokens,
            "workspace_id": workspace.id,
        }
        return Response(
            APIResponse.get_response(message="User created successfully.", data=data),
            status=status.HTTP_201_CREATED,
        )
