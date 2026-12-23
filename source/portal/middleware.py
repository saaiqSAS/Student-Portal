from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse


class PasswordChangeRequiredMiddleware:
    """Force accounts provisioned with temporary passwords to replace them."""
    exempt_names = {"password_change", "logout", "admin:login", "admin:logout"}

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
                student = getattr(user, "student_record", None)
                if student and student.status == "left":
                    logout(request)
                    return redirect("login")
        return self.get_response(request)
