from getpass import getpass
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password
from portal.models import Profile


class Command(BaseCommand):
    help = "Create the first local portal administrator account."

    def handle(self, *args, **options):
        User = get_user_model()
        email = input("Administrator email / login: ").strip().lower()
        if not email:
            raise CommandError("An email/login is required.")
        if User.objects.filter(username__iexact=email).exists():
            raise CommandError("An account with that login already exists.")
        first_name = input("First name: ").strip()
        last_name = input("Last name (optional): ").strip()
        password = getpass("Password: ")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError("Password did not meet requirements: " + "; ".join(exc.messages))
        user = User.objects.create_superuser(username=email, email=email, first_name=first_name,
                                             last_name=last_name, password=password)
        user.portal_profile.role = Profile.Role.ADMIN
        user.portal_profile.must_change_password = False
        user.portal_profile.save()
        self.stdout.write(self.style.SUCCESS("Portal administrator created."))
