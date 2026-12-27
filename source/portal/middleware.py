from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.deprecation import MiddlewareMixin

from .models import Profile, Student
from .years import get_active_year


class PasswordChangeRequiredMiddleware:
    """Force accounts provisioned with temporary passwords to replace them."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated:
            profile = getattr(user, "portal_profile", None)
            if profile and profile.must_change_password:
                if request.path not in ("/password/change/", "/logout/") and not request.path.startswith("/static/"):
                    return redirect("password_change")
            if profile and profile.role == "student":
                student = Student.objects.filter(user=user, year=get_active_year()).first()
                if student and student.status == Student.Status.LEFT:
                    logout(request)
                    return redirect("login")
        return self.get_response(request)


class HumanResourcesAccessMiddleware(MiddlewareMixin):
    """Limit HR accounts to their dashboard and staff-maintenance pages."""

    allowed_views = {
        "dashboard", "teacher_directory", "teacher_add", "teacher_sample_csv",
        "staff_roles", "password_change", "logout", "brand_image",
    }

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if (
            user.is_authenticated
            and getattr(getattr(user, "portal_profile", None), "role", None)
            == Profile.Role.HUMAN_RESOURCES
            and getattr(request.resolver_match, "url_name", None) not in self.allowed_views
        ):
            raise PermissionDenied("Human Resources accounts can only access staff lists.")
