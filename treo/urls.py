from django.conf import settings
from django.urls import include, path, re_path
from django.conf.urls.static import static
from django.contrib import admin
from django.views.generic import RedirectView
from oauth2_provider import urls as oauth2_urls

from sso.views.custom_oauth2_login import CustomOAuth2ProviderLoginView

"""stregsystem URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/2.2/ref/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  re_path(r'^$', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  re_path(r'^$', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.conf.urls import url, include
    2. Add a URL to urlpatterns:  re_path(r'^blog/', include('blog.urls'))
"""

urlpatterns = [
    re_path(r'^', include("stregsystem.urls")),
    re_path(r'^', include("stregreport.urls")),
    re_path(r'^', include("razzia.urls")),
    re_path(r'^kiosk/', include("kiosk.urls")),
    re_path(r'^admin/', admin.site.urls),
    # Override login_url
    re_path(r"^o/authorize/", CustomOAuth2ProviderLoginView.as_view(), name="authorize"),
    path(
        ".well-known/openid-configuration",
        RedirectView.as_view(pattern_name="oauth2_provider:oidc-connect-discovery-info"),
        name="well_known_openid_configuration",
    ),
    # Only the endpoints a client needs: the management views (applications,
    # authorized tokens) stay in the admin.
    re_path(r'^o/', include((oauth2_urls.base_urlpatterns + oauth2_urls.oidc_urlpatterns, oauth2_urls.app_name))),
    re_path(r'^ffo/', include("sso.urls")),
    re_path(r'^select2/', include('django_select2.urls')),
]

urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.DEBUG:
    import debug_toolbar
    urlpatterns = [
        re_path(r'^__debug__/', include(debug_toolbar.urls)),
    ] + urlpatterns
