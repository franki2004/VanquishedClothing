from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django_ratelimit.decorators import ratelimit

from .models import PROVIDER_CHOICES, PickupPoint

MAX_RESULTS = 30


@require_GET
@ratelimit(key="ip", rate="60/m", block=True)
def search_points(request):
    provider = request.GET.get("provider", "")
    # search_text holds both the Cyrillic and the Latin spelling, so "sofia" and "софия" both match
    words = request.GET.get("q", "").lower().split()[:6]
    if provider not in dict(PROVIDER_CHOICES) or not words:
        return JsonResponse({"results": []})

    points = PickupPoint.objects.filter(provider=provider, is_active=True)
    for word in words:
        points = points.filter(search_text__contains=word)

    return JsonResponse({"results": [
        {"id": p.external_id, "name": p.name, "address": p.full_address, "kind": p.kind}
        for p in points[:MAX_RESULTS]
    ]})
