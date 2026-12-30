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
                "package_name": "com.onrender.gatigo_booking_3.twa",
                "sha256_cert_fingerprints": ["AB:3C:3A:44:44:D2:FE:97:C1:F2:43:72:7E:59:86:24:65:26:03:83:04:0A:D5:AB:06:5A:5F:85:7A:E5:EE:A3"],
            },
        }
    ], safe=False)


urlpatterns = [
    path("admin/", admin.site.urls),
    path("manifest.json", manifest_json, name="manifest_json"),
    path(".well-known/assetlinks.json", assetlinks_json, name="assetlinks_json"),
    path("", include("bookings.urls")),
]
