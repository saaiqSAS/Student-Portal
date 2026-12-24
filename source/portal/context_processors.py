from .branding import brand_context
from .models import Profile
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


def portal_identity(request):
    user = getattr(request, "user", None)
    if not getattr(user, "is_authenticated", False):
        return {
            "portal_role": "", "portal_role_display": "Portal",
            "portal_sidebar_role": "", "portal_sidebar_role_display": "Portal",
            "portal_role_preview": "", "portal_is_admin": False,
            "portal_sidebar_roles": [],
        }
    profile = getattr(user, "portal_profile", None)
    actual_role = Profile.Role.ADMIN if user.is_superuser else getattr(profile, "role", "")
    is_admin = actual_role == Profile.Role.ADMIN
    preview = request.session.get("portal_sidebar_preview", "") if is_admin else ""
    valid_roles = {value for value, _ in Profile.Role.choices}
    if preview not in valid_roles or preview == Profile.Role.ADMIN:
        preview = ""
    sidebar_role = preview or actual_role
    role_labels = dict(Profile.Role.choices)
    return {
        "portal_role": actual_role,
        "portal_role_display": role_labels.get(actual_role, "Portal"),
        "portal_sidebar_role": sidebar_role,
        "portal_sidebar_role_display": role_labels.get(sidebar_role, "Portal"),
        "portal_role_preview": preview,
        "portal_is_admin": is_admin,
        "portal_sidebar_roles": [
            (value, label) for value, label in Profile.Role.choices
            if value != Profile.Role.ADMIN
        ],
    }
