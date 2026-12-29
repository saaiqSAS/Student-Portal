"""Resolve an account's default temporary password (its ID number)."""
from .models import Profile, Student


def default_password_for_user(user):
    """Return the student's ID number or staff member's ID card number, if recorded."""
    if user is None:
        return ""
    profile = getattr(user, "portal_profile", None)
    if profile is None:
        return ""
    if profile.role in Profile.STAFF_ROLES:
        return (profile.id_card_no or "").strip()
    if profile.role != Profile.Role.STUDENT:
        return ""
    students = (
        Student.objects.filter(user=user)
        .exclude(id_no="")
        .order_by("-year__is_active", "-year_id")
    )
    for student in students:
        value = (student.id_no or "").strip()
        if value:
            return value
    return ""
