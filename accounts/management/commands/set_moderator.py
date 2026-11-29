from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError

from accounts.permissions import MODERATORS_GROUP


class Command(BaseCommand):
    help = "Give or remove the moderator role. Usage: set_moderator <email> [--remove]"

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--remove", action="store_true", help="Remove the moderator role")

    def handle(self, email, remove, **options):
        User = get_user_model()
        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            raise CommandError(f"No user with email {email}")

        group, _ = Group.objects.get_or_create(name=MODERATORS_GROUP)
        if remove:
            user.groups.remove(group)
            self.stdout.write(self.style.SUCCESS(f"{user.email} is no longer a moderator."))
        else:
            user.groups.add(group)
            self.stdout.write(self.style.SUCCESS(f"{user.email} is now a moderator."))
