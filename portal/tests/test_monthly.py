import uuid
from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from challenges.models import Challenge, ChallengeEnrollment, ChallengeProgress, PointsLedger
from fitness.models import DailyActivity, FitnessAccount, FitnessSource
from portal.insights import available_months, month_bounds, monthly_winners, parse_month, staff_rankings

PW = "Portal-Passphrase!42"


class MonthlyRankingTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff@example.test", PW, role=Role.ADMIN, is_staff=True)
        self.ann = User.objects.create_user("ann@example.test", PW, role=Role.EMPLOYEE)
        self.bob = User.objects.create_user("bob@example.test", PW, role=Role.EMPLOYEE)
        self.idle = User.objects.create_user("idle@example.test", PW, role=Role.EMPLOYEE)
        self.this_month = timezone.localdate().replace(day=1)
        self.last_month = (self.this_month - date.resolution).replace(day=1)
        self.client.force_login(self.staff)

    def steps(self, user, day, steps, manual=None):
        account = FitnessAccount.objects.filter(user=user).first()
        if account is None:
            source = FitnessSource.objects.create(user=user, installation_id=uuid.uuid4())
            account = FitnessAccount.objects.create(user=user, active_source=source)
        DailyActivity.objects.create(user=user, source=account.active_source, local_date=day, time_zone="UTC",
                                     steps=steps, manual_steps=manual, observed_at=timezone.now())

    def finished(self, user, month, points, slug):
        _, end = month_bounds(month)
        challenge = Challenge.objects.get_or_create(slug=slug, defaults=dict(
            title=slug, start_date=month, end_date=end, target_steps=100, reward_points=points,
            is_published=True))[0]
        enrollment = ChallengeEnrollment.objects.create(challenge=challenge, user=user, joined_local_date=month)
        ChallengeProgress.objects.create(enrollment=enrollment, is_complete=True, revision=1)
        PointsLedger.objects.create(enrollment=enrollment, user=user, delta=points, revision=1, reason="award")

    def test_parse_month(self):
        self.assertEqual(parse_month("2026-11"), date(2026, 11, 1))
        for bad in ("", None, "2026-13", "nope", "2026-11-01"):
            self.assertIsNone(parse_month(bad))
        self.assertEqual(month_bounds(date(2024, 2, 1))[1], date(2024, 2, 29))

    def test_month_scopes_every_column_and_excludes_manual_steps(self):
        self.steps(self.ann, self.last_month, 9000, manual=4000)   # 5,000 counted
        self.steps(self.bob, self.last_month, 7000)
        self.steps(self.ann, self.this_month, 50000)               # other month: ignored
        self.finished(self.ann, self.last_month, 10, "old")
        self.finished(self.bob, self.this_month, 99, "new")        # other month: ignored
        rows = {r["user"].pk: r for r in staff_rankings("steps", month=self.last_month)}
        self.assertEqual(rows[self.ann.pk]["steps"], 5000)
        self.assertEqual(rows[self.bob.pk]["steps"], 7000)
        self.assertEqual(rows[self.bob.pk]["rank"], 1)
        self.assertEqual((rows[self.ann.pk]["points"], rows[self.bob.pk]["points"]), (10, 0))
        self.assertEqual((rows[self.ann.pk]["completed"], rows[self.bob.pk]["completed"]), (1, 0))
        self.assertIn(self.last_month, available_months())

    def test_winners_skip_people_with_nothing_and_cap_at_ten(self):
        self.steps(self.ann, self.last_month, 100)
        winners = monthly_winners(self.last_month)
        self.assertEqual([r["user"] for r in winners["steps"]], [self.ann])
        self.assertEqual(winners["points"], [])
        for i in range(12):
            user = User.objects.create_user("p{}@example.test".format(i), PW, role=Role.EMPLOYEE)
            self.steps(user, self.last_month, 1000 + i)
        top = monthly_winners(self.last_month)["steps"]
        self.assertEqual(len(top), 10)
        self.assertEqual(top[0]["steps"], 1011)
        self.assertEqual([r["rank"] for r in top], list(range(1, 11)))

    def test_pages(self):
        self.steps(self.ann, self.last_month, 4321)
        self.finished(self.bob, self.last_month, 25, "walk")
        key = self.last_month.strftime("%Y-%m")
        response = self.client.get(reverse("portal:points"), {"sort": "points", "month": key})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["month"], self.last_month)
        self.assertEqual(response.context["rows"][0]["user"], self.bob)
        self.assertContains(response, self.last_month.strftime("%B %Y"))
        # Invalid month falls back to the normal period view.
        response = self.client.get(reverse("portal:points"), {"month": "1999-01", "period": "today"})
        self.assertIsNone(response.context["month"])
        self.assertEqual(response.context["period"], "today")
        response = self.client.get(reverse("portal:winners"), {"month": key})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Monthly winners")
        self.assertContains(response, self.ann.full_name)
        self.assertContains(response, self.bob.full_name)
        self.assertFalse(response.context["in_progress"])
        self.assertTrue(self.client.get(reverse("portal:winners")).context["in_progress"])
        self.client.force_login(self.ann)
        self.assertEqual(self.client.get(reverse("portal:winners")).status_code, 403)
