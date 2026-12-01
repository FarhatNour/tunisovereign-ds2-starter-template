"""python manage.py seed_demo  - creates demo users, co-ops and the simulator's 5 nodes (idempotent)."""
from django.core.management.base import BaseCommand

from tunisovereign_core.models import StakeholderUser, CooperativeUnit, ResourceNodePlot
from simulator.tunisian_simulator import GOVERNORATE_NODES

Role = StakeholderUser.Role
USERS = [
    ("demo_farmer", Role.COOP_MEMBER, "Kasserine"),
    ("demo_auditor", Role.REGIONAL_AUDITOR, "Kasserine"),
    ("demo_admin", Role.NATIONAL_ADMIN, "Tunis"),
    ("demo_agent", Role.AGENT_SERVICE, "Tunis"),
]


class Command(BaseCommand):
    help = "Seed demo users, cooperatives and nodes (matches simulator/tunisian_simulator.py)."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="Demo-Passw0rd-2026!")

    def handle(self, *args, **opts):
        users = {}
        for name, role, gov in USERS:
            user, created = StakeholderUser.objects.get_or_create(
                username=name, defaults={"role": role, "governorate": gov})
            if created:
                user.set_password(opts["password"])
                user.save()
            users[name] = user
        owner = users["demo_farmer"]
        for n in GOVERNORATE_NODES:
            coop, _ = CooperativeUnit.objects.get_or_create(
                name=f"GDA {n['governorate']}", governorate=n["governorate"],
                defaults={"daily_quota_limit": 4000.0})
            ResourceNodePlot.objects.get_or_create(
                node_code=n["node_code"],
                defaults={"coop": coop, "owner": owner, "crop_or_sector_type": "olive"})
        self.stdout.write(self.style.SUCCESS(
            f"Seeded {len(USERS)} users, {CooperativeUnit.objects.count()} co-ops, "
            f"{ResourceNodePlot.objects.count()} nodes. Demo password: {opts['password']}"))
