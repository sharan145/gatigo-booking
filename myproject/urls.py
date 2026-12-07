from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path


def manifest_json(request):
return JsonResponse({
    "name": "GatiGo",
    "short_name": "GatiGo",
    "start_url": "/services/",
    "display": "standalone",
    "background_color": "#ffffff",
    "theme_color": "#ff5722",
    "icons": [
        {"src": "/static/images/gatigo-logo.jpg", "sizes": "192x192", "type": "image/jpeg"},
        {"src": "/static/images/gatigo-logo.jpg", "sizes": "512x512", "type": "image/jpeg"},
    ],
})


def assetlinks_json(request):
return JsonResponse([
    {
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {
            "namespace": "android_app",
            "package_name": "<YOUR_PACKAGE_ID>",
            "sha256_cert_fingerprints": ["<YOUR_SHA256>"],
        },
    }
], safe=False)


urlpatterns = [
path("admin/", admin.site.urls),
path("manifest.json", manifest_json, name="manifest_json"),
path(".well-known/assetlinks.json", assetlinks_json, name="assetlinks_json"),
path("", include("bookings.urls")),
]
