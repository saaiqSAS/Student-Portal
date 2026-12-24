from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from portal.models import (
    AcademicYear, EnrollmentHistory, Grade, GradeSubject, Profile, SchoolClass, Student, Subject,
    TeachingAssignment,
)
from portal.views import CsvImportError, import_students_csv, import_teachers_csv
from django.contrib.auth import get_user_model


User = get_user_model()


class SchoolClassTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Classes 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.other_grade = Grade.objects.create(name="Grade 7", sort_order=7)

    def test_student_class_assignment_updates_grade_and_class_name(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        student = Student.objects.create(year=self.year, full_name="Amina", classroom=classroom)

        self.assertEqual(student.grade, self.grade)
        self.assertEqual(student.class_name, "5B")

        moved_class = SchoolClass.objects.create(year=self.year, grade=self.other_grade, name="7B")
        student.classroom = moved_class
        student.save()
        student.refresh_from_db()
        self.assertEqual(student.grade, self.other_grade)
        self.assertEqual(student.class_name, "7B")

    def test_student_cannot_be_assigned_to_a_class_from_another_year(self):
        other_year = AcademicYear.objects.create(name="Test Classes 2025")
        old_class = SchoolClass.objects.create(year=other_year, grade=self.grade, name="5A")
        student = Student(year=self.year, full_name="Amina", classroom=old_class)

        with self.assertRaisesMessage(ValidationError, "same academic year"):
            student.save()

    def test_student_csv_updates_and_adds_year_scoped_records(self):
        Student.objects.create(year=self.year, index="S1", full_name="Old Name")
        csv_data = (
            "index,id_no_birth_cert_no,name,grade,class_name,status\n"
            "S1,ID1,Updated Name,Grade 5,5B,Active\n"
            "S2,ID2,New Student,Grade 5,5B,Active\n"
        ).encode("utf-8")
        upload = SimpleUploadedFile("students.csv", csv_data, content_type="text/csv")

        count = import_students_csv(upload, self.year, actor=None)

        self.assertEqual(count, 2)
        self.assertEqual(Student.objects.filter(year=self.year).count(), 2)
        updated = Student.objects.get(year=self.year, index="S1")
        self.assertEqual(updated.full_name, "Updated Name")
        self.assertEqual(updated.class_name, "5B")
        self.assertTrue(SchoolClass.objects.filter(year=self.year, grade=self.grade, name="5B").exists())

    def test_invalid_student_csv_rolls_back_all_rows(self):
        csv_data = (
            "index,name,grade,class_name,date_of_birth\n"
            "S1,Valid Student,Grade 5,5B,2015-01-02\n"
            "S2,Invalid Student,Grade 5,5B,not-a-date\n"
        ).encode("utf-8")
        upload = SimpleUploadedFile("students.csv", csv_data, content_type="text/csv")

        with self.assertRaises(CsvImportError):
            import_students_csv(upload, self.year, actor=None)

        self.assertFalse(Student.objects.filter(year=self.year).exists())
        self.assertFalse(SchoolClass.objects.filter(year=self.year).exists())

    def test_student_csv_rejects_class_without_grade(self):
        upload = SimpleUploadedFile(
            "students.csv",
            b"index,name,grade,class_name\nS1,Student,,5B\n",
            content_type="text/csv",
        )

        with self.assertRaisesMessage(CsvImportError, "select a grade"):
            import_students_csv(upload, self.year, actor=None)

        self.assertFalse(Student.objects.filter(year=self.year).exists())
        self.assertFalse(SchoolClass.objects.filter(year=self.year).exists())


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class CurriculumListTests(TestCase):
    def setUp(self):
        self.math = Subject.objects.create(name="Mathematics", code="MATH")
        self.science = Subject.objects.create(name="Science", code="SCI")
        self.admin = User.objects.create_superuser(
            username="curriculum-admin@example.com", email="curriculum-admin@example.com",
            password="safe-admin-password",
        )
        self.client.force_login(self.admin)

    def test_grade_and_subject_tables_link_subjects_and_confirm_removal(self):
        response = self.client.post(reverse("curriculum"), {
            "action": "grade",
            "name": "Grade 8",
            "key_stage": "Key Stage 3",
            "sort_order": 8,
            "subjects": [self.math.pk, self.science.pk],
        })
        self.assertEqual(response.status_code, 302)
        grade = Grade.objects.get(name="Grade 8")
        self.assertEqual(
            set(grade.curriculum.filter(active=True).values_list("subject_id", flat=True)),
            {self.math.pk, self.science.pk},
        )

        grade_list = self.client.get(reverse("curriculum"))
        self.assertContains(grade_list, reverse("grade_detail", args=[grade.pk]))
        self.assertContains(grade_list, "Remove this grade from the active curriculum?")
        grade_page = self.client.get(reverse("grade_detail", args=[grade.pk]))
        self.assertContains(grade_page, "Mathematics")
        self.assertContains(grade_page, "Science")
        self.assertContains(grade_page, "confirm('Remove this subject from the grade?")

        response = self.client.post(reverse("grade_detail", args=[grade.pk]), {
            "action": "remove_subject",
            "subject": self.math.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(GradeSubject.objects.get(grade=grade, subject=self.math).active)

    def test_subject_table_supports_add_and_remove(self):
        response = self.client.post(reverse("curriculum"), {
            "action": "subject",
            "name": "Visual Arts",
            "code": "ART",
        })
        self.assertEqual(response.status_code, 302)
        subject = Subject.objects.get(code="ART")
        subject_list = self.client.get(reverse("curriculum"))
        self.assertContains(subject_list, "Visual Arts")
        response = self.client.post(reverse("curriculum"), {
            "action": "deactivate_subject",
            "id": subject.pk,
        })
        self.assertEqual(response.status_code, 302)
        subject.refresh_from_db()
        self.assertFalse(subject.active)


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class TeacherManagementTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Teachers 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.math = Subject.objects.create(name="Mathematics", code="MATH")
        self.science = Subject.objects.create(name="Science", code="SCI")
        GradeSubject.objects.create(grade=self.grade, subject=self.math)
        GradeSubject.objects.create(grade=self.grade, subject=self.science)

    def test_teacher_csv_creates_account_and_replaces_year_assignments(self):
        first_csv = SimpleUploadedFile(
            "teachers.csv",
            b"email,full_name,id_card_no,grade,class_name,subjects\n"
            b"teacher@example.com,Teacher One,ID-1,Grade 5,5B,Mathematics\n",
            content_type="text/csv",
        )
        count = import_teachers_csv(first_csv, self.year, actor=None, temporary_password="X7!Zp2#qR9$w")

        self.assertEqual(count, 1)
        teacher = User.objects.get(email="teacher@example.com")
        self.assertEqual(teacher.portal_profile.role, Profile.Role.TEACHER)
        self.assertEqual(teacher.portal_profile.id_card_no, "ID-1")
        self.assertTrue(TeachingAssignment.objects.filter(
            year=self.year, teacher=teacher, subject=self.math, class_name="5B", active=True,
        ).exists())

        update_csv = SimpleUploadedFile(
            "teachers.csv",
            b"email,full_name,id_card_no,grade,class_name,subjects\n"
            b"teacher@example.com,Teacher One,ID-2,Grade 5,5C,Science\n",
            content_type="text/csv",
        )
        import_teachers_csv(update_csv, self.year, actor=None)
        teacher.refresh_from_db()

        self.assertEqual(teacher.portal_profile.id_card_no, "ID-2")
        self.assertFalse(TeachingAssignment.objects.get(
            year=self.year, teacher=teacher, subject=self.math, class_name="5B",
        ).active)
        self.assertTrue(TeachingAssignment.objects.get(
            year=self.year, teacher=teacher, subject=self.science, class_name="5C",
        ).active)

    def test_admin_can_create_teacher_from_teacher_tab(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        admin = User.objects.create_superuser(
            username="school-admin@example.com", email="school-admin@example.com",
            password="safe-admin-password",
        )
        self.client.force_login(admin)
        response = self.client.get(reverse("teacher_directory"))
        self.assertEqual(response.status_code, 200)

        response = self.client.post(reverse("teacher_directory"), {
            "action": "add_teacher",
            "full_name": "New Teacher",
            "id_card_no": "ID-NEW",
            "email": "new-teacher@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "classroom": classroom.pk,
            "subjects": [self.math.pk],
        })

        self.assertEqual(response.status_code, 302)
        teacher = User.objects.get(email="new-teacher@example.com")
        self.assertEqual(teacher.portal_profile.id_card_no, "ID-NEW")
        self.assertTrue(TeachingAssignment.objects.filter(
            year=self.year, teacher=teacher, grade=self.grade, subject=self.math,
            class_name="5B", active=True,
        ).exists())

    def test_administrative_office_staff_is_added_to_student_affairs_without_assignments(self):
        admin = User.objects.create_superuser(
            username="school-admin@example.com", email="school-admin@example.com",
            password="safe-admin-password",
        )
        self.client.force_login(admin)

        response = self.client.post(reverse("teacher_directory"), {
            "action": "add_teacher",
            "full_name": "Office Staff",
            "id_card_no": "ID-OFFICE",
            "email": "office@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "administrative_office_staff": "on",
        })

        self.assertEqual(response.status_code, 302)
        office_staff = User.objects.get(email="office@example.com")
        self.assertEqual(office_staff.portal_profile.role, Profile.Role.STUDENT_AFFAIRS)
        self.assertTrue(office_staff.portal_profile.administrative_office_staff)
        self.assertFalse(TeachingAssignment.objects.filter(teacher=office_staff).exists())
        self.assertContains(self.client.get(reverse("staff_roles")), "Office Staff")
        office_staff.portal_profile.must_change_password = False
        office_staff.portal_profile.save(update_fields=["must_change_password"])
        self.client.force_login(office_staff)
        self.assertContains(self.client.get(reverse("dashboard")), "Student Affairs panel")

    def test_class_page_manages_teacher_assignments_and_teacher_table_shows_them(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        teacher = User.objects.create_user(
            username="assignment-teacher@example.com",
            email="assignment-teacher@example.com",
            first_name="Assignment Teacher",
            password="safe-test-password",
        )
        teacher.portal_profile.role = Profile.Role.TEACHER
        teacher.portal_profile.save()
        admin = User.objects.create_superuser(
            username="school-admin@example.com", email="school-admin@example.com",
            password="safe-admin-password",
        )
        self.client.force_login(admin)

        response = self.client.post(reverse("class_detail", args=[classroom.pk]), {
            "action": "add_teacher_assignment",
            "teacher": teacher.pk,
            "subject": self.math.pk,
        })
        self.assertEqual(response.status_code, 302)
        assignment = TeachingAssignment.objects.get(
            year=self.year, teacher=teacher, grade=self.grade, class_name="5B",
            subject=self.math,
        )
        self.assertTrue(assignment.active)
        self.assertContains(
            self.client.get(reverse("class_detail", args=[classroom.pk])),
            "Assignment Teacher",
        )
        self.assertContains(
            self.client.get(reverse("teacher_directory")),
            "Mathematics",
        )

        response = self.client.post(reverse("class_detail", args=[classroom.pk]), {
            "action": "remove_teacher_assignment",
            "assignment": assignment.pk,
        })
        self.assertEqual(response.status_code, 302)
        assignment.refresh_from_db()
        self.assertFalse(assignment.active)


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class StaffRoleListTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Staff Roles 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.math = Subject.objects.create(name="Mathematics", code="MATH")
        GradeSubject.objects.create(grade=self.grade, subject=self.math)
        self.teacher = User.objects.create_user(
            username="teacher@example.com", email="teacher@example.com",
            first_name="Teacher", password="safe-test-password",
        )
        self.teacher.portal_profile.role = Profile.Role.TEACHER
        self.teacher.portal_profile.save()
        self.admin = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com", password="safe-admin-password",
        )

    def test_administrator_can_manage_all_staff_role_lists(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("staff_roles"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Senior Management Team list")
        self.assertContains(page, "Student Affairs list")
        self.assertContains(page, "Human Resources list")

        response = self.client.post(reverse("staff_roles"), {
            "action": "assign_smt",
            "profile": self.teacher.portal_profile.pk,
            "smt_position": Profile.SmtPosition.PRINCIPAL,
        })
        self.assertEqual(response.status_code, 302)
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.SMT)
        self.assertEqual(self.teacher.portal_profile.smt_position, Profile.SmtPosition.PRINCIPAL)
        self.assertIn(self.grade, self.teacher.portal_profile.grades.all())

        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(reverse("dashboard")), "Senior Management Team panel")

        self.client.force_login(self.admin)
        response = self.client.post(reverse("staff_roles"), {
            "action": "assign_student_affairs",
            "profile": self.teacher.portal_profile.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.STUDENT_AFFAIRS)
        self.assertEqual(self.teacher.portal_profile.smt_position, "")
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(reverse("dashboard")), "Student Affairs panel")

    def test_human_resources_is_limited_to_teacher_and_smt_lists(self):
        human_resources = User.objects.create_user(
            username="hr@example.com", email="hr@example.com", password="safe-test-password",
        )
        human_resources.portal_profile.role = Profile.Role.HUMAN_RESOURCES
        human_resources.portal_profile.save()
        self.client.force_login(human_resources)
        self.client.raise_request_exception = False

        self.assertContains(self.client.get(reverse("dashboard")), "Human Resources panel")
        self.assertEqual(self.client.get(reverse("teacher_directory")).status_code, 200)
        smt_page = self.client.get(reverse("staff_roles"))
        self.assertEqual(smt_page.status_code, 200)
        self.assertContains(smt_page, "Senior Management Team list")
        self.assertNotContains(smt_page, "Student Affairs list")
        self.assertNotContains(smt_page, "Human Resources list")

        response = self.client.post(reverse("staff_roles"), {
            "action": "assign_smt",
            "profile": self.teacher.portal_profile.pk,
            "smt_position": Profile.SmtPosition.LEADING_TEACHER,
        })
        self.assertEqual(response.status_code, 302)
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.SMT)
        self.assertEqual(self.teacher.portal_profile.smt_position, Profile.SmtPosition.LEADING_TEACHER)

        for name in (
            "students", "classes", "teachers", "programs", "progress", "access",
            "years", "preview_sidebar_role",
        ):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_administrator_sidebar_preview_does_not_change_access_role(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("preview_sidebar_role"), {"role": Profile.Role.TEACHER})
        self.assertRedirects(response, reverse("dashboard"))
        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "Previewing Teacher sidebar")
        self.assertContains(dashboard, "My classes")
        self.assertNotContains(dashboard, "Staff role lists")
        self.assertEqual(self.client.get(reverse("classes")).status_code, 200)

        response = self.client.post(reverse("preview_sidebar_role"), {"role": ""})
        self.assertRedirects(response, reverse("dashboard"))
        self.assertContains(self.client.get(reverse("dashboard")), "Staff role lists")


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class StudentAffairsAndRolloverTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Affairs 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self.student = Student.objects.create(
            year=self.year, classroom=self.classroom, index="S-1", full_name="Student One",
        )
        self.affairs_user = User.objects.create_user(
            username="affairs@example.com", email="affairs@example.com", password="safe-test-password",
        )
        self.affairs_user.portal_profile.role = Profile.Role.STUDENT_AFFAIRS
        self.affairs_user.portal_profile.save()
        self.client.force_login(self.affairs_user)

    def test_student_affairs_can_list_edit_and_manage_classes_but_not_admin_pages(self):
        self.client.raise_request_exception = False
        self.assertEqual(self.client.get(reverse("students")).status_code, 200)
        self.assertEqual(self.client.get(reverse("student_edit", args=[self.student.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("classes")).status_code, 200)
        self.assertEqual(self.client.get(reverse("teacher_directory")).status_code, 403)
        self.assertEqual(self.client.get(reverse("access")).status_code, 403)

    def test_class_assignment_updates_student_and_rollover_copies_class_for_new_year(self):
        second_class = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5C")
        response = self.client.post(reverse("class_detail", args=[second_class.pk]), {
            "action": "add_students",
            "students": [self.student.pk],
        })
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertEqual(self.student.class_name, "5C")
        self.assertEqual(self.student.grade, self.grade)

        admin = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com", password="safe-admin-password",
        )
        self.client.force_login(admin)
        response = self.client.post(reverse("year_rollover"), {
            "name": "Test Affairs 2027",
            "students": [self.student.pk],
        })
        self.assertEqual(response.status_code, 302)
        new_year = AcademicYear.objects.get(name="Test Affairs 2027")
        carried_student = Student.objects.get(year=new_year, index="S-1")
        self.assertEqual(carried_student.class_name, "5C")
        self.assertEqual(carried_student.classroom.year_id, new_year.pk)
        self.assertEqual(SchoolClass.objects.filter(year=new_year).count(), 2)

    def test_classes_use_grade_cards_and_class_page_can_remove_students(self):
        class_list = self.client.get(reverse("classes"))
        self.assertContains(class_list, "class-card")
        self.assertContains(class_list, reverse("class_detail", args=[self.classroom.pk]))

        detail = self.client.get(reverse("class_detail", args=[self.classroom.pk]))
        self.assertContains(detail, "Student One")
        self.assertContains(detail, "confirm('Remove this student from the class?")

        response = self.client.post(reverse("class_detail", args=[self.classroom.pk]), {
            "action": "remove_student",
            "student": self.student.pk,
        })
        self.assertEqual(response.status_code, 302)
        self.student.refresh_from_db()
        self.assertIsNone(self.student.classroom)
        self.assertEqual(self.student.grade, self.grade)
        self.assertEqual(self.student.class_name, "")
        self.assertTrue(EnrollmentHistory.objects.filter(student=self.student).exists())
