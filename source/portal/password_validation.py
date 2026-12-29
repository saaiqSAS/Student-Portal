"""Password rules for the portal."""
from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible


PASSWORD_MIN_LENGTH = 7
PASSWORD_HELP_TEXT = (
    "Use at least 7 characters, including a capital letter and a number. "
    "Special characters are recommended but not required."
)


@deconstructible
class PortalPasswordValidator:
    """Minimum 7 characters, with at least one capital letter and one number."""

    def validate(self, password, user=None):
        password = password or ""
        errors = []
        if len(password) < PASSWORD_MIN_LENGTH:
            errors.append(
                f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
            )
        if not any(character.isupper() for character in password):
            errors.append("Password must include at least one capital letter.")
        if not any(character.isdigit() for character in password):
            errors.append("Password must include at least one number.")
        if errors:
            raise ValidationError(errors)

    def get_help_text(self):
        return PASSWORD_HELP_TEXT
