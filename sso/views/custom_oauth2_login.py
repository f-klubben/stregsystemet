from django.contrib.auth.views import redirect_to_login
from django.urls import reverse
from oauth2_provider.views.base import AuthorizationView

from sso.auth_backends import user_sso_blocker


class CustomOAuth2ProviderLoginView(AuthorizationView):
    """Send authorization requests to the FFO login instead of the admin login."""

    def get_login_url(self):
        return reverse("sso_login")

    def dispatch(self, request, *args, **kwargs):
        if user_sso_blocker(request.user):
            return redirect_to_login(request.get_full_path(), self.get_login_url())
        return super().dispatch(request, *args, **kwargs)
