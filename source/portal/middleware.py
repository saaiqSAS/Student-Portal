from django.contrib.auth import logout
from django.shortcuts import redirect

from .models import Student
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
