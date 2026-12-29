from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from portal.forms import StudentForm
from portal.models import AcademicYear, AuditEvent, Profile, Student
from portal.views import CsvImportError, import_students_csv


User = get_user_model()
STRONG_PASSWORD = "NewTempPass!9"
OTHER_STRONG_PASSWORD = "OtherTempPass!9"
STUDENT_DEFAULT = "s-42"
TEACHER_DEFAULT = "t-9"


class PortalPasswordPolicyTests(SimpleTestCase):
    def test_policy_requires_seven_characters_capital_and_number_without_requiring_special(self):
        validate_password("Abcdef1")
        validate_password("Abcdefg1")

        with self.assertRaises(ValidationError) as short:
            validate_password("Abcde1")
        self.assertIn("at least 7", str(short.exception))

        with self.assertRaises(ValidationError) as no_capital:
            validate_password("abcdefg1")
        self.assertIn("capital letter", str(no_capital.exception))

        with self.assertRaises(ValidationError) as no_number:
            validate_password("Abcdefgh")
        self.assertIn("number", str(no_number.exception))


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class AccountPasswordResetTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Password Reset 2026", is_active=True)
        self.admin = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com",
            password="safe-admin-password",
        )
        self.teacher = User.objects.create_user(
            username="teacher@example.com", email="teacher@example.com",
            first_name="Tara", last_name="Teacher", password="OldTeacherPass!1",
        )
        self.teacher.portal_profile.role = Profile.Role.TEACHER
        self.teacher.portal_profile.id_card_no = TEACHER_DEFAULT
        self.teacher.portal_profile.save(update_fields=["role", "id_card_no"])
        self.student_user = User.objects.create_user(
            username="student@example.com", email="student@example.com",
            first_name="Sam", last_name="Student", password="OldStudentPass!1",
        )
        self.student_user.portal_profile.role = Profile.Role.STUDENT
        self.student_user.portal_profile.save(update_fields=["role"])
        self.student = Student.objects.create(
            year=self.year, user=self.student_user, full_name="Sam Student",
            index="P-1", id_no=STUDENT_DEFAULT,
        )
        self.unlinked = Student.objects.create(
            year=self.year, full_name="No Login Student", index="P-2",
        )

    def _staff_user(self, email, role):
        user = User.objects.create_user(
            username=email, email=email, first_name=email.split("@")[0],
            password="safe-test-password",
        )
        user.portal_profile.role = role
        user.portal_profile.save(update_fields=["role"])
        return user

    def _assert_staff_warning(self, page):
        self.assertContains(page, "Staff password security")
        for phrase in ("student results", "progress records", "legally linked", "responsibility"):
            self.assertContains(page, phrase)

    def test_admin_sees_password_reset_actions_for_linked_students_and_staff(self):
        self.client.force_login(self.admin)
        students_page = self.client.get(reverse("students"))
        self.assertContains(
            students_page, reverse("student_password_reset", args=[self.student.pk]),
        )
        self.assertContains(students_page, "Reset password")
        self.assertNotContains(
            students_page, reverse("student_password_reset", args=[self.unlinked.pk]),
        )

        detail = self.client.get(reverse("student_detail", args=[self.student.pk]))
        self.assertContains(detail, reverse("student_password_reset", args=[self.student.pk]))
        self.assertContains(detail, "Reset password")
        unlinked_detail = self.client.get(reverse("student_detail", args=[self.unlinked.pk]))
        self.assertNotContains(
            unlinked_detail, reverse("student_password_reset", args=[self.unlinked.pk]),
        )

        directory = self.client.get(reverse("teacher_directory"))
        self.assertContains(
            directory,
            reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk]),
        )
        self.assertContains(directory, "Reset password")

    def test_admin_resets_student_password_with_required_confirmation(self):
        self.client.force_login(self.admin)
        url = reverse("student_password_reset", args=[self.student.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Reset password")
        self.assertContains(page, "Sam Student")
        self.assertContains(page, "student@example.com")
        self.assertContains(page, 'name="temporary_password"')
        self.assertContains(page, 'name="confirm_password"')
        self.assertContains(page, "Default temporary password")
        self.assertContains(page, f'value="{STUDENT_DEFAULT}"')
        self.assertNotContains(page, "Staff password security")

        mismatch = self.client.post(url, {
            "temporary_password": STRONG_PASSWORD,
            "confirm_password": OTHER_STRONG_PASSWORD,
        })
        self.assertEqual(mismatch.status_code, 200)
        self.assertContains(mismatch, "Passwords do not match.")
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password("OldStudentPass!1"))

        too_short = self.client.post(url, {
            "temporary_password": "short",
            "confirm_password": "short",
        })
        self.assertEqual(too_short.status_code, 200)
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password("OldStudentPass!1"))

        response = self.client.post(url, {
            "temporary_password": STRONG_PASSWORD,
            "confirm_password": STRONG_PASSWORD,
        })
        self.assertRedirects(response, reverse("student_detail", args=[self.student.pk]))
        self.student_user.refresh_from_db()
        self.student_user.portal_profile.refresh_from_db()
        self.assertTrue(self.student_user.check_password(STRONG_PASSWORD))
        self.assertFalse(self.student_user.check_password("OldStudentPass!1"))
        self.assertTrue(self.student_user.portal_profile.must_change_password)
        self.assertTrue(AuditEvent.objects.filter(
            actor=self.admin, action="account.password_reset",
            entity="User", entity_id=str(self.student_user.pk),
        ).exists())

        self.client.logout()
        self.assertTrue(self.client.login(
            username=self.student_user.username, password=STRONG_PASSWORD,
        ))
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("password_change"))

    def test_admin_resets_student_to_default_id_number_bypassing_password_policy(self):
        self.client.force_login(self.admin)
        url = reverse("student_password_reset", args=[self.student.pk])
        response = self.client.post(url, {
            "temporary_password": "",
            "confirm_password": "",
        })
        self.assertRedirects(response, reverse("student_detail", args=[self.student.pk]))
        self.student_user.refresh_from_db()
        self.student_user.portal_profile.refresh_from_db()
        self.assertTrue(self.student_user.check_password(STUDENT_DEFAULT))
        self.assertTrue(self.student_user.portal_profile.must_change_password)
        audit = AuditEvent.objects.filter(
            actor=self.admin, action="account.password_reset",
            entity="User", entity_id=str(self.student_user.pk),
        ).latest("created_at")
        self.assertIn("default=yes", audit.details)

        self.client.logout()
        self.assertTrue(self.client.login(
            username=self.student_user.username, password=STUDENT_DEFAULT,
        ))
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("password_change"))

    def test_admin_reset_accepts_seven_character_password_with_capital_and_number(self):
        self.client.force_login(self.admin)
        url = reverse("student_password_reset", args=[self.student.pk])
        weak = self.client.post(url, {
            "temporary_password": "abcdefg1",
            "confirm_password": "abcdefg1",
        })
        self.assertEqual(weak.status_code, 200)
        self.assertContains(weak, "capital letter")
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password("OldStudentPass!1"))

        valid = self.client.post(url, {
            "temporary_password": "Abcdef1",
            "confirm_password": "Abcdef1",
        })
        self.assertRedirects(valid, reverse("student_detail", args=[self.student.pk]))
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password("Abcdef1"))

    def test_admin_resets_teacher_password_and_sees_staff_security_warning(self):
        self.client.force_login(self.admin)
        url = reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Tara Teacher")
        self.assertContains(page, "teacher@example.com")
        self.assertContains(page, "Teacher")
        self.assertContains(page, "Default temporary password")
        self.assertContains(page, f'value="{TEACHER_DEFAULT}"')
        self._assert_staff_warning(page)

        response = self.client.post(url, {
            "temporary_password": STRONG_PASSWORD,
            "confirm_password": STRONG_PASSWORD,
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        self.teacher.refresh_from_db()
        self.teacher.portal_profile.refresh_from_db()
        self.assertTrue(self.teacher.check_password(STRONG_PASSWORD))
        self.assertFalse(self.teacher.check_password("OldTeacherPass!1"))
        self.assertTrue(self.teacher.portal_profile.must_change_password)
        self.assertTrue(AuditEvent.objects.filter(
            actor=self.admin, action="account.password_reset",
            entity="User", entity_id=str(self.teacher.pk),
        ).exists())

        self.client.logout()
        self.assertTrue(self.client.login(
            username=self.teacher.username, password=STRONG_PASSWORD,
        ))
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("password_change"))

    def test_admin_resets_teacher_to_default_id_card_number(self):
        self.client.force_login(self.admin)
        url = reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk])
        response = self.client.post(url, {
            "temporary_password": TEACHER_DEFAULT,
            "confirm_password": TEACHER_DEFAULT,
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        self.teacher.refresh_from_db()
        self.teacher.portal_profile.refresh_from_db()
        self.assertTrue(self.teacher.check_password(TEACHER_DEFAULT))
        self.assertTrue(self.teacher.portal_profile.must_change_password)

    def test_reset_without_recorded_id_requires_policy_password(self):
        no_id = self._staff_user("no-id@example.com", Profile.Role.TEACHER)
        self.client.force_login(self.admin)
        url = reverse("teacher_password_reset", args=[no_id.portal_profile.pk])
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "No id card number is recorded")
        self.assertNotContains(page, "Default temporary password")
        self._assert_staff_warning(page)

        blank = self.client.post(url, {"temporary_password": "", "confirm_password": ""})
        self.assertEqual(blank.status_code, 200)
        no_id.refresh_from_db()
        self.assertTrue(no_id.check_password("safe-test-password"))

        weak = self.client.post(url, {
            "temporary_password": "Abcdefg", "confirm_password": "Abcdefg",
        })
        self.assertEqual(weak.status_code, 200)
        self.assertContains(weak, "number")
        no_id.refresh_from_db()
        self.assertTrue(no_id.check_password("safe-test-password"))

        valid = self.client.post(url, {
            "temporary_password": "Abcdef1", "confirm_password": "Abcdef1",
        })
        self.assertRedirects(valid, reverse("teacher_directory"))
        no_id.refresh_from_db()
        no_id.portal_profile.refresh_from_db()
        self.assertTrue(no_id.check_password("Abcdef1"))
        self.assertTrue(no_id.portal_profile.must_change_password)

    def test_student_reset_route_rejects_a_linked_staff_account(self):
        linked = Student.objects.create(
            year=self.year, user=self.teacher, full_name="Linked Staff Record",
            index="P-STAFF", id_no="s-linked",
        )
        self.client.force_login(self.admin)
        self.client.raise_request_exception = False
        url = reverse("student_password_reset", args=[linked.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {
            "temporary_password": "s-linked", "confirm_password": "s-linked",
        }).status_code, 403)
        self.assertNotContains(
            self.client.get(reverse("students")),
            reverse("student_password_reset", args=[linked.pk]),
        )
        self.assertNotContains(
            self.client.get(reverse("student_detail", args=[linked.pk])),
            reverse("student_password_reset", args=[linked.pk]),
        )
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.check_password("OldTeacherPass!1"))

    def test_unlinked_and_inactive_accounts_cannot_be_reset(self):
        self.client.force_login(self.admin)
        unlinked_url = reverse("student_password_reset", args=[self.unlinked.pk])
        self.assertRedirects(
            self.client.get(unlinked_url),
            reverse("student_detail", args=[self.unlinked.pk]),
        )
        self.assertContains(
            self.client.get(unlinked_url, follow=True),
            "does not have a linked portal login",
        )

        self.teacher.is_active = False
        self.teacher.save(update_fields=["is_active"])
        directory = self.client.get(reverse("teacher_directory"))
        self.assertNotContains(
            directory, reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk]),
        )
        teacher_url = reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk])
        self.assertRedirects(self.client.get(teacher_url), reverse("teacher_directory"))
        self.assertContains(self.client.get(teacher_url, follow=True), "inactive")
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.check_password("OldTeacherPass!1"))

    def test_only_administrators_can_reset_passwords(self):
        smt = self._staff_user("smt@example.com", Profile.Role.SMT)
        affairs = self._staff_user("affairs@example.com", Profile.Role.STUDENT_AFFAIRS)
        hr = self._staff_user("hr@example.com", Profile.Role.HUMAN_RESOURCES)
        student_url = reverse("student_password_reset", args=[self.student.pk])
        teacher_url = reverse("teacher_password_reset", args=[self.teacher.portal_profile.pk])

        self.client.raise_request_exception = False
        for actor in (smt, affairs, hr, self.teacher, self.student_user):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                self.assertEqual(self.client.get(student_url).status_code, 403)
                self.assertEqual(self.client.get(teacher_url).status_code, 403)
                self.assertEqual(self.client.post(student_url, {
                    "temporary_password": STRONG_PASSWORD,
                    "confirm_password": STRONG_PASSWORD,
                }).status_code, 403)

        self.client.force_login(affairs)
        students_page = self.client.get(reverse("students"))
        self.assertNotContains(students_page, student_url)
        self.assertNotContains(students_page, "Reset password")

        self.client.force_login(hr)
        directory = self.client.get(reverse("teacher_directory"))
        self.assertEqual(directory.status_code, 200)
        self.assertNotContains(directory, teacher_url)
        self.assertNotContains(directory, "Reset password")

        access_url = reverse("access")
        for actor in (smt, affairs, hr, self.teacher, self.student_user):
            with self.subTest(access_actor=actor.username):
                self.client.force_login(actor)
                response = self.client.post(access_url, {
                    "action": "password",
                    "user": self.teacher.pk,
                    "temporary_password": "",
                })
                self.assertEqual(response.status_code, 403)
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.check_password("OldTeacherPass!1"))

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse(
            "teacher_password_reset", args=[self.student_user.portal_profile.pk],
        )).status_code, 404)

    def test_access_page_reset_uses_default_id_when_password_left_blank(self):
        self.client.force_login(self.admin)
        url = reverse("access")
        response = self.client.post(url, {
            "action": "password", "user": self.student_user.pk, "temporary_password": "",
        })
        self.assertRedirects(response, url)
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password(STUDENT_DEFAULT))
        self.student_user.portal_profile.refresh_from_db()
        self.assertTrue(self.student_user.portal_profile.must_change_password)

        response = self.client.post(url, {
            "action": "password", "user": self.teacher.pk, "temporary_password": "",
        })
        self.assertRedirects(response, url)
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.check_password(TEACHER_DEFAULT))

    def test_password_change_warning_is_shown_for_staff_but_not_students(self):
        self.client.force_login(self.teacher)
        page = self.client.get(reverse("password_change"))
        self._assert_staff_warning(page)

        self.client.force_login(self.student_user)
        page = self.client.get(reverse("password_change"))
        self.assertNotContains(page, "Staff password security")
        self.assertNotContains(page, "legally linked")
        self.assertContains(page, "at least 7 characters")

    def test_student_form_uses_id_number_as_default_login_password(self):
        form = StudentForm({
            "full_name": "New Student",
            "id_no": "s-7",
            "account_email": "new-student@example.com",
            "account_password": "",
            "status": "active",
        }, year=self.year)
        self.assertTrue(form.is_valid(), form.errors)
        student = form.save()
        self.assertTrue(student.user.check_password("s-7"))
        self.assertTrue(student.user.portal_profile.must_change_password)

    def test_student_csv_import_uses_id_number_as_default_login_password(self):
        upload = SimpleUploadedFile(
            "students.csv",
            b"index,id_no,name,login_email\n"
            b"S-100,s-100,CSV Student,csv-student@example.com\n",
            content_type="text/csv",
        )
        count = import_students_csv(upload, self.year, actor=None)
        self.assertEqual(count, 1)
        student = Student.objects.get(index="S-100")
        self.assertTrue(student.user.check_password("s-100"))
        self.assertTrue(student.user.portal_profile.must_change_password)

    def test_student_csv_import_needs_id_or_password_for_a_new_login(self):
        upload = SimpleUploadedFile(
            "students.csv",
            b"index,name,login_email\n"
            b"S-200,No ID Student,no-id-student@example.com\n",
            content_type="text/csv",
        )
        with self.assertRaisesMessage(CsvImportError, "requires a temporary password or an ID number"):
            import_students_csv(upload, self.year, actor=None)
        self.assertFalse(User.objects.filter(email="no-id-student@example.com").exists())

    def test_student_csv_update_does_not_reset_existing_account_password(self):
        upload = SimpleUploadedFile(
            "students.csv",
            b"index,id_no,name,login_email\n"
            b"P-1,s-42,Updated Student,student@example.com\n",
            content_type="text/csv",
        )
        count = import_students_csv(upload, self.year, actor=None)
        self.assertEqual(count, 1)
        self.student_user.refresh_from_db()
        self.assertTrue(self.student_user.check_password("OldStudentPass!1"))
        self.assertFalse(self.student_user.portal_profile.must_change_password)
