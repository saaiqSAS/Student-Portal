from .branding import brand_context


def portal_brand(request):
    return brand_context(request)
