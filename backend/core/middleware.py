"""ASGI-safe middleware wrappers for Django 4.2 + Python 3.12+."""

from __future__ import annotations

from asgiref.sync import iscoroutinefunction, markcoroutinefunction
from corsheaders.middleware import CorsMiddleware


class AsgiSafeCorsMiddleware(CorsMiddleware):
    """Python 3.12+ ASGI-safe wrapper around django-cors-headers CorsMiddleware.

    django-cors-headers < 4.3 sets ``_is_coroutine`` using the legacy
    ``asyncio.coroutines._is_coroutine`` sentinel instead of
    ``asgiref.sync.markcoroutinefunction``, causing Django 4.2's ASGI handler on
    Python 3.12 to misclassify the middleware as synchronous and pass an unawaited
    coroutine to outer synchronous middleware.
    """

    def __init__(self, get_response):
        super().__init__(get_response)
        self._use_async = iscoroutinefunction(self.get_response)
        if self._use_async:
            markcoroutinefunction(self)

    def __call__(self, request):
        if self._use_async:
            return self.__acall__(request)
        return super().__call__(request)
