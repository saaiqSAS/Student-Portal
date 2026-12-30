import csv
import io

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
        original_password_hash = teacher.password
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

        self.assertEqual(teacher.password, original_password_hash)
        self.assertTrue(teacher.check_password("X7!Zp2#qR9$w"))
        self.assertEqual(teacher.portal_profile.id_card_no, "ID-2")
        self.assertFalse(TeachingAssignment.objects.get(
            year=self.year, teacher=teacher, subject=self.math, class_name="5B",
        ).active)
        self.assertTrue(TeachingAssignment.objects.get(
            year=self.year, teacher=teacher, subject=self.science, class_name="5C",
        ).active)

    def test_teacher_csv_defaults_new_account_password_to_id_card_number(self):
        csv_file = SimpleUploadedFile(
            "teachers.csv",
            b"email,full_name,id_card_no,grade,class_name,subjects\n"
            b"default-csv@example.com,CSV Default,TCSV1,Grade 5,5B,Mathematics\n",
            content_type="text/csv",
        )
        count = import_teachers_csv(csv_file, self.year, actor=None)
        self.assertEqual(count, 1)
        teacher = User.objects.get(email="default-csv@example.com")
        self.assertTrue(teacher.check_password("TCSV1"))
        self.assertTrue(teacher.portal_profile.must_change_password)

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
            "classes": [classroom.pk],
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
            "role": Profile.Role.STUDENT_AFFAIRS,
            "administrative_office_staff": "on",
        })

        self.assertEqual(response.status_code, 302)
        office_staff = User.objects.get(email="office@example.com")
        self.assertEqual(office_staff.portal_profile.role, Profile.Role.STUDENT_AFFAIRS)
        self.assertTrue(office_staff.portal_profile.administrative_office_staff)
        self.assertFalse(TeachingAssignment.objects.filter(teacher=office_staff).exists())
        staff_page = self.client.get(reverse("teacher_directory"))
        self.assertContains(staff_page, "Office Staff")
        self.assertContains(staff_page, "Student Affairs")
        self.assertContains(staff_page, "Administrative Office Staff")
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

    def test_teacher_view_combines_classes_and_assignments_as_grid_with_class_rosters(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        other_class = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5C")
        unassigned_class = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5D")
        amin = Student.objects.create(
            year=self.year, classroom=classroom, index="S-1", full_name="Amin Student",
        )
        Student.objects.create(
            year=self.year, classroom=classroom, index="S-2", full_name="Left Student",
            status=Student.Status.LEFT,
        )
        Student.objects.create(
            year=self.year, classroom=unassigned_class, index="S-3", full_name="Other Student",
        )
        teacher = self._staff_user("classes-teacher@example.com", "Class", "Teacher")
        TeachingAssignment.objects.create(
            year=self.year, teacher=teacher, grade=self.grade, class_name="5B", subject=self.math,
        )
        TeachingAssignment.objects.create(
            year=self.year, teacher=teacher, grade=self.grade, class_name="5B", subject=self.science,
        )
        TeachingAssignment.objects.create(
            year=self.year, teacher=teacher, grade=self.grade, class_name="5C", subject=self.science,
        )
        self.client.force_login(teacher)

        page = self.client.get(reverse("students"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "My Classes & Students")
        self.assertContains(page, 'class="class-card teacher-class-card"')
        self.assertContains(page, reverse("class_detail", args=[classroom.pk]))
        self.assertContains(page, reverse("class_detail", args=[other_class.pk]))
        self.assertNotContains(page, reverse("class_detail", args=[unassigned_class.pk]))
        self.assertContains(page, "1 student")
        self.assertContains(page, "Mathematics · Science")
        self.assertNotContains(page, "My teaching assignments")
        self.assertRedirects(self.client.get(reverse("teachers")), reverse("students"))

        detail = self.client.get(reverse("class_detail", args=[classroom.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Amin Student")
        self.assertContains(detail, "Your subjects: Mathematics, Science")
        self.assertNotContains(detail, "Left Student")
        self.assertNotContains(detail, "Add or move students")
        self.assertNotContains(detail, "Remove from class")
        self.assertNotContains(detail, "Add assignment")
        student_page = self.client.get(reverse("student_detail", args=[amin.pk]))
        self.assertContains(student_page, "Back to My Classes & Students")

        self.client.raise_request_exception = False
        self.assertEqual(
            self.client.get(reverse("class_detail", args=[unassigned_class.pk])).status_code, 403,
        )
        self.assertEqual(self.client.post(reverse("class_detail", args=[classroom.pk]), {
            "action": "remove_student", "student": amin.pk,
        }).status_code, 403)
        self.assertEqual(self.client.post(reverse("students"), {
            "action": "import_students",
        }).status_code, 403)

    def _staff_user(self, email, first_name, last_name, id_card_no="ID-1",
                    role=Profile.Role.TEACHER):
        user = User.objects.create_user(
            username=email, email=email, first_name=first_name, last_name=last_name,
            password="safe-test-password",
        )
        user.portal_profile.role = role
        user.portal_profile.id_card_no = id_card_no
        user.portal_profile.save()
        return user

    def _admin(self):
        admin = User.objects.create_superuser(
            username="school-admin@example.com", email="school-admin@example.com",
            password="safe-admin-password",
        )
        self.client.force_login(admin)
        return admin

    def test_teacher_list_like_students_supports_search_and_add_button(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        mariyam = self._staff_user("mariyam@example.com", "Mariyam", "Teacher", "ID-100")
        self._staff_user("ibrahim@example.com", "Ibrahim", "Office", "ID-200")
        TeachingAssignment.objects.create(
            year=self.year, teacher=mariyam, grade=self.grade, class_name=classroom.name,
            subject=self.math,
        )
        self._admin()

        page = self.client.get(reverse("teacher_directory"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Staffs")
        self.assertContains(page, 'name="q"')
        self.assertContains(page, reverse("teacher_add"))
        self.assertContains(page, "Add staff")
        self.assertContains(page, "Mathematics")
        self.assertContains(page, reverse("teacher_edit", args=[mariyam.portal_profile.pk]))
        self.assertNotContains(page, 'value="add_teacher"')

        by_subject = self.client.get(reverse("teacher_directory"), {"q": "mathematics"})
        self.assertContains(by_subject, "Mariyam Teacher")
        self.assertNotContains(by_subject, "Ibrahim Office")

        by_name = self.client.get(reverse("teacher_directory"), {"q": "Ibrahim Office"})
        self.assertContains(by_name, "Ibrahim Office")
        self.assertNotContains(by_name, "Mariyam Teacher")

        by_id = self.client.get(reverse("teacher_directory"), {"q": "ID-200"})
        self.assertContains(by_id, "Ibrahim Office")
        self.assertNotContains(by_id, "Mariyam Teacher")

    def test_teacher_add_page_contains_form_csv_import_and_sample_export(self):
        SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self._admin()
        page = self.client.get(reverse("teacher_add"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Add staff")
        self.assertContains(page, "Back to Staffs")
        self.assertContains(page, 'name="action" value="add_teacher"')
        for field in (
            "full_name", "id_card_no", "email", "role", "smt_position",
            "temporary_password", "classes", "subjects",
        ):
            self.assertContains(page, f'name="{field}"')
        for role in Profile.STAFF_ROLES:
            self.assertContains(page, f'value="{role}"')
        self.assertContains(page, 'name="administrative_office_staff"')
        self.assertContains(page, 'data-staff-role="teacher"')
        self.assertContains(page, 'data-staff-role="smt"')
        self.assertContains(page, 'data-staff-role="student_affairs"')
        self.assertNotContains(page, 'name="classroom"')
        self.assertNotContains(page, "Grade / class")
        self.assertContains(page, "Grade 5 5B")
        self.assertContains(page, 'class="check-grid-box"')
        self.assertNotContains(page, 'class="check-grid"')
        self.assertContains(page, 'name="action" value="import_teachers"')
        self.assertContains(page, 'enctype="multipart/form-data"')
        self.assertContains(page, 'type="file"')
        self.assertContains(page, reverse("teacher_sample_csv"))
        self.assertContains(page, "Export sample CSV")

    def test_teacher_sample_csv_has_all_import_headers(self):
        self._admin()
        response = self.client.get(reverse("teacher_sample_csv"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn('filename="teacher-import-sample.csv"', response["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8"))))
        self.assertEqual(rows, [[
            "email", "full_name", "id_card_no", "grade", "class_name", "subjects",
        ]])

    def test_teacher_add_page_creates_teacher_and_redirects_to_list(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self._admin()
        response = self.client.post(reverse("teacher_add"), {
            "action": "add_teacher",
            "full_name": "New Teacher",
            "id_card_no": "ID-NEW",
            "email": "new-teacher@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "role": Profile.Role.TEACHER,
            "classes": [classroom.pk],
            "subjects": [self.math.pk],
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        teacher = User.objects.get(email="new-teacher@example.com")
        self.assertEqual(teacher.portal_profile.role, Profile.Role.TEACHER)
        self.assertEqual(teacher.portal_profile.id_card_no, "ID-NEW")
        self.assertTrue(TeachingAssignment.objects.filter(
            year=self.year, teacher=teacher, grade=self.grade, subject=self.math,
            class_name="5B", active=True,
        ).exists())

    def test_teacher_add_defaults_blank_password_to_id_card_number_and_warns(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self._admin()
        page = self.client.get(reverse("teacher_add"))
        self.assertContains(page, "Staff password security")
        self.assertContains(page, "student results")
        self.assertContains(page, "legally linked")

        response = self.client.post(reverse("teacher_add"), {
            "action": "add_teacher",
            "full_name": "Default Pass Teacher",
            "id_card_no": "T-77",
            "email": "default-pass@example.com",
            "temporary_password": "",
            "classes": [classroom.pk],
            "subjects": [self.math.pk],
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        teacher = User.objects.get(email="default-pass@example.com")
        self.assertTrue(teacher.check_password("T-77"))
        self.assertTrue(teacher.portal_profile.must_change_password)

    def test_teacher_add_validates_custom_temporary_password(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self._admin()
        payload = {
            "action": "add_teacher",
            "full_name": "Policy Teacher",
            "id_card_no": "T-88",
            "email": "policy-teacher@example.com",
            "temporary_password": "weakpass1",
            "classes": [classroom.pk],
            "subjects": [self.math.pk],
        }
        rejected = self.client.post(reverse("teacher_add"), payload)
        self.assertEqual(rejected.status_code, 200)
        self.assertContains(rejected, "capital letter")
        self.assertFalse(User.objects.filter(email="policy-teacher@example.com").exists())

        payload["temporary_password"] = "Abcdef1"
        accepted = self.client.post(reverse("teacher_add"), payload)
        self.assertRedirects(accepted, reverse("teacher_directory"))
        teacher = User.objects.get(email="policy-teacher@example.com")
        self.assertTrue(teacher.check_password("Abcdef1"))

    def test_teacher_add_page_lists_all_classes_and_assigns_multiple_across_grades(self):
        other_grade = Grade.objects.create(name="Grade 7", sort_order=7)
        GradeSubject.objects.create(grade=other_grade, subject=self.math)
        GradeSubject.objects.create(grade=other_grade, subject=self.science)
        class_5b = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        class_5c = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5C")
        class_7a = SchoolClass.objects.create(year=self.year, grade=other_grade, name="7A")
        old_year = AcademicYear.objects.create(name="Test Teachers 2025")
        SchoolClass.objects.create(year=old_year, grade=self.grade, name="Old Class")
        self._admin()

        page = self.client.get(reverse("teacher_add"))
        self.assertContains(page, "5B")
        self.assertContains(page, "5C")
        self.assertContains(page, "7A")
        self.assertNotContains(page, "Old Class")
        self.assertContains(page, "Classes")

        response = self.client.post(reverse("teacher_add"), {
            "action": "add_teacher",
            "full_name": "Multi Class Teacher",
            "id_card_no": "ID-MULTI",
            "email": "multi-teacher@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "classes": [class_5b.pk, class_5c.pk, class_7a.pk],
            "subjects": [self.math.pk, self.science.pk],
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        teacher = User.objects.get(email="multi-teacher@example.com")
        rows = set(TeachingAssignment.objects.filter(
            year=self.year, teacher=teacher, active=True,
        ).values_list("grade_id", "class_name", "subject_id"))
        expected = {
            (self.grade.pk, "5B", self.math.pk), (self.grade.pk, "5B", self.science.pk),
            (self.grade.pk, "5C", self.math.pk), (self.grade.pk, "5C", self.science.pk),
            (other_grade.pk, "7A", self.math.pk), (other_grade.pk, "7A", self.science.pk),
        }
        self.assertEqual(rows, expected)

    def test_teacher_add_rejects_class_without_subject_enabled_for_its_grade(self):
        other_grade = Grade.objects.create(name="Grade 7", sort_order=7)
        GradeSubject.objects.create(grade=other_grade, subject=self.math)
        class_5b = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        class_7a = SchoolClass.objects.create(year=self.year, grade=other_grade, name="7A")
        self._admin()

        response = self.client.post(reverse("teacher_add"), {
            "action": "add_teacher",
            "full_name": "Blocked Teacher",
            "id_card_no": "ID-BLOCK",
            "email": "blocked-teacher@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "classes": [class_5b.pk, class_7a.pk],
            "subjects": [self.math.pk, self.science.pk],
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Science is not enabled for Grade 7.")
        self.assertFalse(User.objects.filter(email="blocked-teacher@example.com").exists())
        self.assertFalse(TeachingAssignment.objects.exists())

    def test_teacher_add_requires_at_least_one_class_for_teacher(self):
        self._admin()
        response = self.client.post(reverse("teacher_add"), {
            "action": "add_teacher",
            "full_name": "No Class Teacher",
            "id_card_no": "ID-NOCLASS",
            "email": "no-class@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
            "subjects": [self.math.pk],
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose at least one class for a teacher.")
        self.assertFalse(User.objects.filter(email="no-class@example.com").exists())

    def test_teacher_add_page_imports_csv(self):
        self._admin()
        upload = SimpleUploadedFile(
            "teachers.csv",
            b"email,full_name,id_card_no,grade,class_name,subjects\n"
            b"csv-teacher@example.com,CSV Teacher,ID-CSV,Grade 5,5B,Mathematics|Science\n",
            content_type="text/csv",
        )
        response = self.client.post(reverse("teacher_add"), {
            "action": "import_teachers",
            "file": upload,
            "temporary_password": "X7!Zp2#qR9$w",
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        teacher = User.objects.get(email="csv-teacher@example.com")
        self.assertEqual(teacher.portal_profile.id_card_no, "ID-CSV")
        self.assertEqual(
            set(TeachingAssignment.objects.filter(
                year=self.year, teacher=teacher, active=True,
            ).values_list("subject__name", flat=True)),
            {"Mathematics", "Science"},
        )

    def test_human_resources_can_use_teacher_add_and_sample_csv(self):
        human_resources = self._staff_user(
            "hr@example.com", "Human", "Resources", "ID-HR", role=Profile.Role.HUMAN_RESOURCES,
        )
        self.client.force_login(human_resources)
        self.assertEqual(self.client.get(reverse("teacher_directory")).status_code, 200)
        self.assertEqual(self.client.get(reverse("teacher_add")).status_code, 200)
        self.assertEqual(self.client.get(reverse("teacher_sample_csv")).status_code, 200)

    def test_archived_year_teacher_list_is_read_only(self):
        past = AcademicYear.objects.create(name="Test Teachers 2025")
        self._admin()
        page = self.client.get(reverse("teacher_directory"), {"year": past.pk})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Add staff")
        self.client.raise_request_exception = False
        response = self.client.post(reverse("teacher_directory"), {
            "action": "add_teacher",
            "full_name": "Archived Teacher",
            "id_card_no": "ID-PAST",
            "email": "archived@example.com",
            "temporary_password": "L#8mQ2!vR6pZ9",
        })
        self.assertEqual(response.status_code, 403)


@override_settings(STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class StaffManagementTests(TestCase):
    def setUp(self):
        self.year = AcademicYear.objects.create(name="Test Staff Roles 2026", is_active=True)
        self.grade = Grade.objects.create(name="Grade 5", sort_order=5)
        self.math = Subject.objects.create(name="Mathematics", code="MATH")
        self.science = Subject.objects.create(name="Science", code="SCI")
        GradeSubject.objects.create(grade=self.grade, subject=self.math)
        GradeSubject.objects.create(grade=self.grade, subject=self.science)
        self.teacher = User.objects.create_user(
            username="teacher@example.com", email="teacher@example.com",
            first_name="Teacher", password="safe-test-password",
        )
        self.teacher.portal_profile.role = Profile.Role.TEACHER
        self.teacher.portal_profile.save()
        self.admin = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com", password="safe-admin-password",
        )

    def _staff_payload(self, email, full_name, id_card_no, role, **extra):
        payload = {
            "action": "add_teacher",
            "full_name": full_name,
            "id_card_no": id_card_no,
            "email": email,
            "temporary_password": "L#8mQ2!vR6pZ9",
            "role": role,
        }
        payload.update(extra)
        return payload

    def test_staff_role_list_page_is_retired_and_roles_show_in_staff_list(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("staff_roles"))
        self.assertRedirects(response, reverse("teacher_directory"))

        page = self.client.get(reverse("teacher_directory"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Staffs")
        self.assertContains(page, "Add staff")
        self.assertContains(page, "Teacher")
        self.assertContains(page, reverse("teacher_add"))
        self.assertNotContains(page, "Staff role lists")
        self.assertNotContains(page, "Senior Management Team list")

    def test_administrator_can_add_staff_with_all_staff_roles(self):
        self.client.force_login(self.admin)
        smt_response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "new-smt@example.com", "Sara SMT", "ID-SMT", Profile.Role.SMT,
            smt_position=Profile.SmtPosition.PRINCIPAL,
            administrative_office_staff="on",
        ))
        self.assertRedirects(smt_response, reverse("teacher_directory"))
        smt = User.objects.get(email="new-smt@example.com")
        self.assertEqual(smt.portal_profile.role, Profile.Role.SMT)
        self.assertEqual(smt.portal_profile.smt_position, Profile.SmtPosition.PRINCIPAL)
        self.assertFalse(smt.portal_profile.administrative_office_staff)
        self.assertIn(self.grade, smt.portal_profile.grades.all())
        self.assertIn(self.math, smt.portal_profile.subjects.all())
        self.assertFalse(TeachingAssignment.objects.filter(teacher=smt).exists())
        smt.portal_profile.must_change_password = False
        smt.portal_profile.save(update_fields=["must_change_password"])
        self.client.force_login(smt)
        self.assertContains(self.client.get(reverse("dashboard")), "Senior Management Team panel")

        self.client.force_login(self.admin)
        affairs_response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "affairs@example.com", "Amin Affairs", "ID-AFF", Profile.Role.STUDENT_AFFAIRS,
            administrative_office_staff="on", smt_position=Profile.SmtPosition.PRINCIPAL,
        ))
        self.assertRedirects(affairs_response, reverse("teacher_directory"))
        affairs = User.objects.get(email="affairs@example.com")
        self.assertEqual(affairs.portal_profile.role, Profile.Role.STUDENT_AFFAIRS)
        self.assertTrue(affairs.portal_profile.administrative_office_staff)
        self.assertEqual(affairs.portal_profile.smt_position, "")
        self.assertFalse(affairs.portal_profile.grades.exists())
        self.assertFalse(affairs.portal_profile.subjects.exists())
        self.assertFalse(TeachingAssignment.objects.filter(teacher=affairs).exists())
        affairs.portal_profile.must_change_password = False
        affairs.portal_profile.save(update_fields=["must_change_password"])
        self.client.force_login(affairs)
        self.assertContains(self.client.get(reverse("dashboard")), "Student Affairs panel")

        self.client.force_login(self.admin)
        hr_response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "new-hr@example.com", "Hassan HR", "ID-HR", Profile.Role.HUMAN_RESOURCES,
        ))
        self.assertRedirects(hr_response, reverse("teacher_directory"))
        hr = User.objects.get(email="new-hr@example.com")
        self.assertEqual(hr.portal_profile.role, Profile.Role.HUMAN_RESOURCES)
        self.assertFalse(hr.portal_profile.administrative_office_staff)
        self.assertFalse(hr.portal_profile.grades.exists())
        self.assertFalse(TeachingAssignment.objects.filter(teacher=hr).exists())

        page = self.client.get(reverse("teacher_directory"))
        self.assertContains(page, "Senior Management Team")
        self.assertContains(page, "Student Affairs")
        self.assertContains(page, "Administrative Office Staff")
        self.assertContains(page, "Human Resources")

    def test_smt_role_requires_smt_position(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "no-position@example.com", "No Position", "ID-NOPOS", Profile.Role.SMT,
        ))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose an SMT position for a Senior Management Team member.")
        self.assertFalse(User.objects.filter(email="no-position@example.com").exists())

    def test_teacher_role_ignores_other_role_specific_fields(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        self.client.force_login(self.admin)
        response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "teacher-extra@example.com", "Extra Fields", "ID-EXTRA", Profile.Role.TEACHER,
            smt_position=Profile.SmtPosition.PRINCIPAL,
            administrative_office_staff="on",
            classes=[classroom.pk], subjects=[self.math.pk],
        ))
        self.assertRedirects(response, reverse("teacher_directory"))
        teacher = User.objects.get(email="teacher-extra@example.com")
        self.assertEqual(teacher.portal_profile.role, Profile.Role.TEACHER)
        self.assertEqual(teacher.portal_profile.smt_position, "")
        self.assertFalse(teacher.portal_profile.administrative_office_staff)
        self.assertTrue(TeachingAssignment.objects.filter(
            year=self.year, teacher=teacher, grade=self.grade, class_name="5B",
            subject=self.math, active=True,
        ).exists())

    def test_human_resources_can_add_limited_roles_but_cannot_edit(self):
        human_resources = User.objects.create_user(
            username="hr@example.com", email="hr@example.com", password="safe-test-password",
        )
        human_resources.portal_profile.role = Profile.Role.HUMAN_RESOURCES
        human_resources.portal_profile.save()
        self.client.force_login(human_resources)
        self.client.raise_request_exception = False

        self.assertContains(self.client.get(reverse("dashboard")), "Human Resources panel")
        page = self.client.get(reverse("teacher_directory"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Staffs")
        self.assertContains(page, reverse("teacher_add"))
        self.assertNotContains(page, reverse("teacher_edit", args=[self.teacher.portal_profile.pk]))
        self.assertNotContains(page, "Reset password")

        add_page = self.client.get(reverse("teacher_add"))
        self.assertEqual(add_page.status_code, 200)
        self.assertContains(add_page, f'value="{Profile.Role.TEACHER}"')
        self.assertContains(add_page, f'value="{Profile.Role.SMT}"')
        self.assertContains(add_page, f'value="{Profile.Role.STUDENT_AFFAIRS}"')
        self.assertNotContains(add_page, f'value="{Profile.Role.HUMAN_RESOURCES}"')

        forbidden = self.client.post(reverse("teacher_add"), self._staff_payload(
            "hr-created@example.com", "HR Created", "ID-HR-C", Profile.Role.HUMAN_RESOURCES,
        ))
        self.assertEqual(forbidden.status_code, 200)
        self.assertFalse(User.objects.filter(email="hr-created@example.com").exists())

        response = self.client.post(reverse("teacher_add"), self._staff_payload(
            "hr-smt@example.com", "HR SMT", "ID-HR-SMT", Profile.Role.SMT,
            smt_position=Profile.SmtPosition.LEADING_TEACHER,
            smt_grades=[self.grade.pk], smt_subjects=[self.math.pk],
        ))
        self.assertRedirects(response, reverse("teacher_directory"))
        created = User.objects.get(email="hr-smt@example.com")
        self.assertEqual(created.portal_profile.role, Profile.Role.SMT)
        self.assertEqual(created.portal_profile.smt_position, Profile.SmtPosition.LEADING_TEACHER)

        edit_url = reverse("teacher_edit", args=[created.portal_profile.pk])
        self.assertEqual(self.client.get(edit_url).status_code, 403)
        self.assertEqual(self.client.post(edit_url, {
            "full_name": "Changed Name",
            "id_card_no": "ID-HR-SMT",
            "email": "hr-smt@example.com",
            "role": Profile.Role.TEACHER,
        }).status_code, 403)
        created.refresh_from_db()
        self.assertEqual(created.get_full_name(), "HR SMT")

        self.assertRedirects(self.client.get(reverse("staff_roles")), reverse("teacher_directory"))
        for name in (
            "students", "classes", "teachers", "programs", "progress", "access",
            "years", "preview_sidebar_role",
        ):
            with self.subTest(view=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_administrator_can_edit_staff_record_and_switch_roles(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        assignment = TeachingAssignment.objects.create(
            year=self.year, teacher=self.teacher, grade=self.grade,
            class_name="5B", subject=self.math,
        )
        old_year = AcademicYear.objects.create(name="Test Staff Roles 2025")
        old_assignment = TeachingAssignment.objects.create(
            year=old_year, teacher=self.teacher, grade=self.grade,
            class_name="5B", subject=self.math,
        )
        self.client.force_login(self.admin)
        edit_url = reverse("teacher_edit", args=[self.teacher.portal_profile.pk])
        self.assertContains(self.client.get(reverse("teacher_directory")), edit_url)

        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Edit staff")
        self.assertContains(page, "Back to Staffs")
        self.assertNotContains(page, 'name="temporary_password"')
        self.assertNotContains(page, "Import teachers from CSV")
        form = page.context["staff_form"]
        self.assertEqual(form.initial["role"], Profile.Role.TEACHER)
        self.assertEqual(form.initial["classes"], [classroom.pk])
        self.assertEqual(form.initial["subjects"], [self.math.pk])
        self.assertEqual(form.initial["full_name"], "Teacher")
        self.assertEqual(form.initial["email"], "teacher@example.com")

        response = self.client.post(edit_url, {
            "full_name": "Renamed Teacher",
            "id_card_no": "ID-EDIT",
            "email": "renamed-teacher@example.com",
            "role": Profile.Role.SMT,
            "smt_position": Profile.SmtPosition.DEPUTY_PRINCIPAL,
            "classes": [classroom.pk],
            "subjects": [self.math.pk],
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        self.teacher.refresh_from_db()
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.username, "renamed-teacher@example.com")
        self.assertEqual(self.teacher.email, "renamed-teacher@example.com")
        self.assertEqual(self.teacher.get_full_name(), "Renamed Teacher")
        self.assertEqual(self.teacher.portal_profile.id_card_no, "ID-EDIT")
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.SMT)
        self.assertEqual(self.teacher.portal_profile.smt_position, Profile.SmtPosition.DEPUTY_PRINCIPAL)
        self.assertIn(self.grade, self.teacher.portal_profile.grades.all())
        self.assertIn(self.math, self.teacher.portal_profile.subjects.all())
        self.assertTrue(self.teacher.check_password("safe-test-password"))
        assignment.refresh_from_db()
        old_assignment.refresh_from_db()
        self.assertFalse(assignment.active)
        self.assertTrue(old_assignment.active)

        classroom_c = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5C")
        response = self.client.post(edit_url, {
            "full_name": "Renamed Teacher",
            "id_card_no": "ID-EDIT-2",
            "email": "renamed-teacher@example.com",
            "role": Profile.Role.TEACHER,
            "classes": [classroom.pk, classroom_c.pk],
            "subjects": [self.math.pk, self.science.pk],
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.TEACHER)
        self.assertEqual(self.teacher.portal_profile.smt_position, "")
        self.assertFalse(self.teacher.portal_profile.grades.exists())
        self.assertFalse(self.teacher.portal_profile.subjects.exists())
        self.assertTrue(self.teacher.check_password("safe-test-password"))
        self.assertEqual(
            set(TeachingAssignment.objects.filter(
                year=self.year, teacher=self.teacher, active=True,
            ).values_list("grade_id", "class_name", "subject_id")),
            {
                (self.grade.pk, "5B", self.math.pk),
                (self.grade.pk, "5B", self.science.pk),
                (self.grade.pk, "5C", self.math.pk),
                (self.grade.pk, "5C", self.science.pk),
            },
        )
        old_assignment.refresh_from_db()
        self.assertTrue(old_assignment.active)

        response = self.client.post(edit_url, {
            "full_name": "Renamed Teacher",
            "id_card_no": "ID-EDIT-3",
            "email": "renamed-teacher@example.com",
            "role": Profile.Role.STUDENT_AFFAIRS,
            "administrative_office_staff": "on",
        })
        self.assertRedirects(response, reverse("teacher_directory"))
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.STUDENT_AFFAIRS)
        self.assertTrue(self.teacher.portal_profile.administrative_office_staff)
        self.assertEqual(self.teacher.portal_profile.smt_position, "")
        self.assertFalse(TeachingAssignment.objects.filter(
            year=self.year, teacher=self.teacher, active=True,
        ).exists())
        old_assignment.refresh_from_db()
        self.assertTrue(old_assignment.active)
        self.assertTrue(self.teacher.check_password("safe-test-password"))

    def test_staff_edit_validates_role_fields_and_duplicate_email(self):
        classroom = SchoolClass.objects.create(year=self.year, grade=self.grade, name="5B")
        other = User.objects.create_user(
            username="other@example.com", email="other@example.com",
            first_name="Other", last_name="Staff", password="safe-test-password",
        )
        other.portal_profile.role = Profile.Role.TEACHER
        other.portal_profile.id_card_no = "ID-OTHER"
        other.portal_profile.save()
        self.client.force_login(self.admin)
        edit_url = reverse("teacher_edit", args=[self.teacher.portal_profile.pk])
        base = {
            "full_name": "Teacher",
            "id_card_no": "ID-1",
            "email": "teacher@example.com",
            "role": Profile.Role.TEACHER,
            "classes": [classroom.pk],
            "subjects": [self.math.pk],
        }

        duplicate = self.client.post(edit_url, {**base, "email": "other@example.com"})
        self.assertEqual(duplicate.status_code, 200)
        self.assertContains(duplicate, "An account with this email already exists.")

        no_classes = self.client.post(edit_url, {**base, "classes": []})
        self.assertEqual(no_classes.status_code, 200)
        self.assertContains(no_classes, "Choose at least one class for a teacher.")

        no_position = self.client.post(edit_url, {**base, "role": Profile.Role.SMT})
        self.assertEqual(no_position.status_code, 200)
        self.assertContains(
            no_position, "Choose an SMT position for a Senior Management Team member.",
        )

        self.teacher.refresh_from_db()
        self.teacher.portal_profile.refresh_from_db()
        self.assertEqual(self.teacher.email, "teacher@example.com")
        self.assertEqual(self.teacher.portal_profile.role, Profile.Role.TEACHER)
        self.assertFalse(TeachingAssignment.objects.filter(teacher=self.teacher).exists())

    def test_only_administrators_can_edit_staff_records(self):
        student = User.objects.create_user(
            username="student@example.com", email="student@example.com",
            password="safe-test-password",
        )
        student.portal_profile.role = Profile.Role.STUDENT
        student.portal_profile.save()
        smt = User.objects.create_user(
            username="smt@example.com", email="smt@example.com", password="safe-test-password",
        )
        smt.portal_profile.role = Profile.Role.SMT
        smt.portal_profile.save()
        affairs = User.objects.create_user(
            username="affairs-edit@example.com", email="affairs-edit@example.com",
            password="safe-test-password",
        )
        affairs.portal_profile.role = Profile.Role.STUDENT_AFFAIRS
        affairs.portal_profile.save()
        hr = User.objects.create_user(
            username="hr-edit@example.com", email="hr-edit@example.com",
            password="safe-test-password",
        )
        hr.portal_profile.role = Profile.Role.HUMAN_RESOURCES
        hr.portal_profile.save()
        edit_url = reverse("teacher_edit", args=[self.teacher.portal_profile.pk])
        self.client.raise_request_exception = False
        for actor in (student, smt, affairs, hr, self.teacher):
            with self.subTest(actor=actor.username):
                self.client.force_login(actor)
                self.assertEqual(self.client.get(edit_url).status_code, 403)
                self.assertEqual(self.client.post(edit_url, {
                    "full_name": "Forbidden Edit",
                    "id_card_no": "ID-X",
                    "email": "forbidden@example.com",
                    "role": Profile.Role.HUMAN_RESOURCES,
                }).status_code, 403)
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.get_full_name(), "Teacher")

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse(
            "teacher_edit", args=[student.portal_profile.pk],
        )).status_code, 404)
        self.assertEqual(self.client.get(reverse(
            "teacher_edit", args=[self.admin.portal_profile.pk],
        )).status_code, 404)

    def test_archived_staff_list_hides_add_and_edit_actions(self):
        past = AcademicYear.objects.create(name="Test Staff Roles 2025")
        self.client.force_login(self.admin)
        page = self.client.get(reverse("teacher_directory"), {"year": past.pk})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Add staff")
        self.assertNotContains(
            page, reverse("teacher_edit", args=[self.teacher.portal_profile.pk]),
        )

    def test_administrator_sidebar_preview_does_not_change_access_role(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("preview_sidebar_role"), {"role": Profile.Role.TEACHER})
        self.assertRedirects(response, reverse("dashboard"))
        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "Previewing Teacher sidebar")
        self.assertContains(dashboard, "My Classes & Students")
        self.assertNotContains(dashboard, "My teaching assignments")
        self.assertNotContains(dashboard, "Staff role lists")
        self.assertNotContains(dashboard, "Staffs")
        self.assertEqual(self.client.get(reverse("classes")).status_code, 200)

        response = self.client.post(reverse("preview_sidebar_role"), {"role": ""})
        self.assertRedirects(response, reverse("dashboard"))
        admin_dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(admin_dashboard, "Staffs")
        self.assertNotContains(admin_dashboard, "Staff role lists")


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
