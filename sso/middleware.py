from urllib.parse import urlencode

from django.contrib.auth import BACKEND_SESSION_KEY, logout
from django.shortcuts import redirect
from django.urls import reverse

ADMIN_PATH = "/admin/"
SSO_BACKEND = "sso.auth_backends.PasswordlessMemberBackend"


class AdminPasswordGateMiddleware:
    """
    An F-code session authorises the member's own pages only. Staff accounts must prove their
    password before the admin is served, so a bruteforced e-mail code cannot become an admin session.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.path.startswith(ADMIN_PATH)
            and request.user.is_authenticated
            and request.user.is_staff
            and request.session.get(BACKEND_SESSION_KEY) == SSO_BACKEND
        ):
            logout(request)
            return redirect(f"{reverse('admin:login')}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)
