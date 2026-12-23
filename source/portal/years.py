"""Academic-year selection helpers shared by views, middleware, and templates."""
from datetime import date

from .models import AcademicYear, Profile


def is_admin_user(user):
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, "portal_profile", None)
    return bool(profile and profile.role == Profile.Role.ADMIN)


def default_year_name():
    return str(date.today().year)


def get_active_year():
    year = AcademicYear.objects.filter(is_active=True).order_by("-id").first()
    if year:
        return year
    year = AcademicYear.objects.order_by("-id").first()
    if year is None:
        return AcademicYear.objects.create(name=default_year_name(), is_active=True)
    year.is_active = True
    year.save(update_fields=["is_active"])
    return year


def current_active_year(request):
    cached = getattr(request, "_portal_active_year", None)
    if cached is not None:
        return cached
    active = get_active_year()
    request._portal_active_year = active
    return active


def current_view_year(request):
    """The year being browsed. Administrators can select any year; everyone else sees the current year."""
    cached = getattr(request, "_portal_view_year", None)
    if cached is not None:
        return cached
    active = current_active_year(request)
    view = active
    if is_admin_user(getattr(request, "user", None)):
        requested = request.GET.get("year")
        if requested is not None:
            match = AcademicYear.objects.filter(pk=requested).first() if str(requested).isdigit() else None
            if match is not None:
                view = match
                if match.pk == active.pk:
                    request.session.pop("portal_view_year", None)
                else:
                    request.session["portal_view_year"] = match.pk
        else:
            stored = request.session.get("portal_view_year")
            if stored:
                stored_year = AcademicYear.objects.filter(pk=stored).first()
                if stored_year:
                    view = stored_year
                else:
                    request.session.pop("portal_view_year", None)
    request._portal_view_year = view
    return view


def reset_view_year(request):
    request.session.pop("portal_view_year", None)
    for attr in ("_portal_view_year", "_portal_year_context"):
        if hasattr(request, attr):
            delattr(request, attr)


def force_current_view(request):
    """Ignore any selected year and render pages that always act on the active year."""
    reset_view_year(request)
    request._portal_view_year = current_active_year(request)


def view_is_past(request):
    return current_view_year(request).pk != current_active_year(request).pk


def year_context(request):
    cached = getattr(request, "_portal_year_context", None)
    if cached is not None:
        return cached
    active = current_active_year(request)
    view = current_view_year(request)
    admin = is_admin_user(getattr(request, "user", None))
    context = {
        "active": active,
        "view": view,
        "years": list(AcademicYear.objects.order_by("-id")) if admin else [],
        "is_admin": admin,
        "read_only": view.pk != active.pk,
    }
    request._portal_year_context = context
    return context
