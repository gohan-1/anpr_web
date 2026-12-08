from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView
from web.core import health_api

admin.site.site_header = "ANPR Pipeline"
admin.site.index_title = "Admin"

urlpatterns = [
    path("admin/", admin.site.urls),      # Django admin (back office)
    path("api/", include("core.urls")),   # the API that React talks to
]

if settings.DEBUG_TOOLBAR:                # local only, see DEBUG_TOOLBAR in settings.py
    from debug_toolbar.toolbar import debug_toolbar_urls
    urlpatterns += debug_toolbar_urls()

if settings.API_DOCS:                     # see API_DOCS in settings.py
    urlpatterns += [
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),                    # OpenAPI 3 (YAML/JSON)
        path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger"),  # Swagger UI
        path("api/redoc/", SpectacularRedocView.as_view(url_name="schema"), name="redoc"),     # ReDoc
        path("health/", health_api.health),          # new
        path("metrics/", health_api.metrics),  
    ]
