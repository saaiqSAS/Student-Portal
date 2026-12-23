from .branding import brand_context
from .years import year_context


def portal_brand(request):
    return brand_context(request)


def portal_year(request):
    if not getattr(getattr(request, "user", None), "is_authenticated", False):
        return {"portal_year": None}
    try:
        return {"portal_year": year_context(request)}
    except Exception:
        return {"portal_year": None}
